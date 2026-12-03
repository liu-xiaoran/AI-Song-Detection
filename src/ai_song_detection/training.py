"""Train and compare a local fakeprint classifier on explicitly labeled songs."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import stat
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from typing import Any, BinaryIO

import numpy as np
import onnx
import onnxruntime as ort
from onnx import numpy_helper
from scipy.optimize import minimize
from scipy.special import expit

from . import __version__
from .detector import (
    ASSETS,
    DECISION_POLICY,
    FEATURE_COUNT,
    FEATURE_VERSION,
    MAX_DURATION,
    MODEL_SHA256,
    UPSTREAM_COMMIT,
    AudioError,
    Detector,
    check_cancelled,
    classify_score,
    extract_features,
)
from .evaluation import evaluation_summary
from .reporting import AUDIO_EXTENSIONS, safe_csv_cell

REGULARIZATION = 0.01
MAX_ITERATIONS = 500
FIT_BATCH_SIZE = 256
MAX_DATASET_ISSUES = 20
SPLITS = ("train", "test")
CLASSES = ("human", "ai")
WEIGHT_NAME = "classifier.linear.weight"
BIAS_NAME = "classifier.linear.bias"
Progress = Callable[[str, int, int], None]


class TrainingError(ValueError):
    """An actionable failure for a local training run."""

    def __init__(
        self,
        message: str,
        code: str = "training_error",
        *,
        issues: list[dict[str, str]] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.issues = issues or []


@dataclass(frozen=True)
class DatasetFile:
    path: Path
    relative_path: str
    split: str
    label: str
    generator: str | None
    cohort: str | None
    identity: tuple[int, int, int, int, int]


@dataclass
class Song:
    file: DatasetFile
    sha256: str | None = None
    audio_duration: float | None = None
    analyzed_duration: float | None = None
    error: str | None = None
    code: str | None = None
    excluded: bool = False

    def details(self) -> dict[str, Any]:
        return {
            "path": self.file.relative_path,
            "label": self.file.label,
            "generator": self.file.generator,
            "cohort": self.file.cohort,
            "sha256": self.sha256,
            "audio_duration_seconds": self.audio_duration,
            "analyzed_duration_seconds": self.analyzed_duration,
            "analyzed_start_seconds": 0 if self.analyzed_duration is not None else None,
            "analyzed_end_seconds": self.analyzed_duration,
        }

    def issue(self) -> dict[str, Any]:
        return {"error": self.error, "code": self.code}


def _linked(info: os.stat_result) -> bool:
    # Windows directory junctions are reparse points, even when is_symlink() is false.
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _snapshot(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _directory(path: Path, dataset: Path, *, allow_missing: bool) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        if allow_missing:
            return False
        info = None
    except OSError:
        info = None
    if info is None or _linked(info) or not stat.S_ISDIR(info.st_mode):
        relative = path.relative_to(dataset.parent).as_posix()
        raise TrainingError(
            f"Expected a regular dataset directory at {relative}.", "invalid_dataset"
        )
    return True


def _scan(
    dataset: Path, cancel_event: Event | None, *, allow_missing: bool = False
) -> Iterator[DatasetFile]:
    if not _directory(dataset, dataset, allow_missing=allow_missing):
        return

    def walk_error(error: OSError) -> None:
        if allow_missing and isinstance(error, FileNotFoundError):
            return
        raise TrainingError("A dataset directory could not be read.", "invalid_dataset")

    try:
        for split in SPLITS:
            if not _directory(dataset / split, dataset, allow_missing=allow_missing):
                continue
            for label in CLASSES:
                directory = dataset / split / label
                if not _directory(directory, dataset, allow_missing=allow_missing):
                    continue
                for base, directories, names in os.walk(directory, onerror=walk_error):
                    check_cancelled(cancel_event)
                    folders = Path(base)
                    directories[:] = sorted(
                        name for name in directories if not _linked((folders / name).lstat())
                    )
                    for name in sorted(names):
                        check_cancelled(cancel_event)
                        path = folders / name
                        if path.suffix.lower() not in AUDIO_EXTENSIONS:
                            continue
                        info = path.lstat()
                        relative = path.relative_to(dataset)
                        if _linked(info):
                            continue
                        if not stat.S_ISREG(info.st_mode):
                            raise TrainingError(
                                f"Expected a regular audio file at {relative.as_posix()}.",
                                "invalid_dataset",
                            )
                        groups = relative.parts[2:-1] if label == "ai" else ()
                        cohort = groups[0] if groups and groups[0] in {"new", "known"} else None
                        generator_folders = groups[1:] if cohort else groups
                        generator = generator_folders[0] if generator_folders else None
                        yield DatasetFile(
                            path,
                            relative.as_posix(),
                            split,
                            label,
                            generator,
                            cohort,
                            _snapshot(info),
                        )
    except OSError:
        raise TrainingError(
            "The dataset changed or could not be read.", "invalid_dataset"
        ) from None


def dataset_counts(dataset: Path) -> dict[str, dict[str, int]]:
    """Count audio candidates in the class folders without opening any audio files."""
    counts = {split: dict.fromkeys(CLASSES, 0) for split in SPLITS}
    for file in _scan(dataset, None, allow_missing=True):
        counts[file.split][file.label] += 1
    return counts


def _ensure_unchanged(file: DatasetFile) -> None:
    try:
        info = file.path.lstat()
    except OSError:
        info = None
    if info is None or _linked(info) or _snapshot(info) != file.identity:
        raise TrainingError(f"Dataset input changed: {file.relative_path}.", "dataset_changed")


def _identify(
    files: list[DatasetFile], cancel_event: Event | None, progress: Progress
) -> list[Song]:
    songs = []
    seen: dict[str, DatasetFile] = {}
    for index, file in enumerate(files, 1):
        check_cancelled(cancel_event)
        _ensure_unchanged(file)
        digest = hashlib.sha256()
        song = Song(file)
        try:
            with file.path.open("rb") as source:
                while chunk := source.read(1024 * 1024):
                    check_cancelled(cancel_event)
                    digest.update(chunk)
        except OSError:
            song.error = "The audio file could not be read."
            song.code = "file_error"
        else:
            song.sha256 = digest.hexdigest()
            previous = seen.setdefault(song.sha256, file)
            if previous != file:
                if (previous.split, previous.label) != (file.split, file.label):
                    raise TrainingError(
                        "Identical audio occurs in different splits or classes: "
                        f"{previous.relative_path} and {file.relative_path}.",
                        "dataset_overlap",
                    )
                song.error = f"Identical to {previous.relative_path}. The file was counted once."
                song.code = "duplicate"
                song.excluded = True
        _ensure_unchanged(file)
        songs.append(song)
        progress("scanning", index, len(files))
    return songs


def _extract(song: Song, cancel_event: Event | None) -> np.ndarray | None:
    check_cancelled(cancel_event)
    if song.error is not None:
        return None
    _ensure_unchanged(song.file)
    try:
        sample = extract_features(
            song.file.path,
            start_seconds=0,
            duration_seconds=MAX_DURATION,
            cancel_event=cancel_event,
        )
    except AudioError as error:
        if error.code == "input_changed":
            raise TrainingError(
                f"Dataset input changed: {song.file.relative_path}.", "dataset_changed"
            ) from None
        song.error = str(error)
        song.code = error.code
    except OSError:
        song.error = "The audio file could not be read."
        song.code = "file_error"
    _ensure_unchanged(song.file)
    if song.error is not None:
        return None
    if sample.sha256 != song.sha256:
        raise TrainingError(f"Dataset input changed: {song.file.relative_path}.", "dataset_changed")
    song.audio_duration = round(sample.audio_duration, 4)
    song.analyzed_duration = round(sample.analyzed_duration, 4)
    return sample.features


def _require_usable_classes(songs: list[Song], split: str) -> None:
    missing = set(CLASSES) - {song.file.label for song in songs if song.error is None}
    if not missing:
        return
    issues = []
    for song in songs:
        if song.file.label in missing and song.error is not None:
            issues.append(
                {
                    "path": song.file.relative_path,
                    "code": song.code or "file_error",
                    "message": song.error,
                }
            )
            if len(issues) == MAX_DATASET_ISSUES:
                break
    raise TrainingError(
        f"The {split} split needs at least one usable human and one usable AI track.",
        "insufficient_data",
        issues=issues,
    )


def _fit_dataset(
    songs: list[Song],
    directory: Path,
    original: np.ndarray,
    cancel_event: Event | None,
    progress: Progress,
) -> tuple[np.ndarray, int]:
    progress("extracting_train", 0, len(songs))
    labels = []
    try:
        with tempfile.TemporaryFile(dir=directory) as target:
            for index, song in enumerate(songs, 1):
                features = _extract(song, cancel_event)
                if features is not None:
                    target.write(features.tobytes())
                    labels.append(song.file.label == "ai")
                progress("extracting_train", index, len(songs))
            _require_usable_classes(songs, "train")
            target.flush()
            return _fit(target, labels, original, cancel_event, progress)
    except OSError as error:
        raise TrainingError(
            "Temporary training features could not be stored.", "workspace_io"
        ) from error


def _fit(
    source: BinaryIO,
    labels: list[bool],
    original: np.ndarray,
    cancel_event: Event | None,
    progress: Progress,
) -> tuple[np.ndarray, int]:
    label_indexes = np.asarray(labels, dtype=np.intp)
    y = label_indexes.astype(np.float64)
    class_counts = np.bincount(label_indexes, minlength=2)
    sample_weights = 0.5 / class_counts[label_indexes]

    def objective(parameters: np.ndarray) -> tuple[float, np.ndarray]:
        change = parameters - original
        loss = 0.5 * REGULARIZATION * np.dot(change, change)
        gradient = REGULARIZATION * change
        source.seek(0)
        for start in range(0, len(labels), FIT_BATCH_SIZE):
            check_cancelled(cancel_event)
            stop = min(start + FIT_BATCH_SIZE, len(labels))
            byte_count = (stop - start) * FEATURE_COUNT * np.dtype(np.float32).itemsize
            buffer = source.read(byte_count)
            if len(buffer) != byte_count:
                raise TrainingError("Temporary training features are incomplete.", "workspace_io")
            x = (
                np.frombuffer(buffer, dtype=np.float32)
                .reshape(-1, FEATURE_COUNT)
                .astype(np.float64)
            )
            batch_y = y[start:stop]
            weights = sample_weights[start:stop]
            logits = x @ parameters[:-1] + parameters[-1]
            loss += np.dot(weights, np.logaddexp(0.0, (1.0 - 2.0 * batch_y) * logits))
            errors = weights * (expit(logits) - batch_y)
            gradient[:-1] += x.T @ errors
            gradient[-1] += errors.sum()
        return float(loss), gradient

    iterations = 0

    def step(_parameters: np.ndarray) -> None:
        nonlocal iterations
        iterations += 1
        progress("training", iterations, MAX_ITERATIONS)

    progress("training", 0, MAX_ITERATIONS)
    result = minimize(
        objective,
        original,
        method="L-BFGS-B",
        jac=True,
        callback=step,
        options={"maxiter": MAX_ITERATIONS, "ftol": 1e-10, "gtol": 1e-6},
    )
    check_cancelled(cancel_event)
    if not result.success or not np.isfinite(result.x).all() or not np.isfinite(result.fun):
        raise TrainingError("Training failed to converge to finite parameters.", "fit_failed")
    progress("training", iterations, iterations)
    return result.x, iterations


def _baseline_parameters(template: onnx.ModelProto) -> np.ndarray:
    initializers = {initializer.name: initializer for initializer in template.graph.initializer}
    if not {WEIGHT_NAME, BIAS_NAME}.issubset(initializers):
        raise TrainingError("The bundled model uses a different classifier.", "incompatible_model")
    weight = numpy_helper.to_array(initializers[WEIGHT_NAME])
    bias = numpy_helper.to_array(initializers[BIAS_NAME])
    if weight.shape != (1, FEATURE_COUNT) or bias.shape != (1,):
        raise TrainingError("The bundled model uses a different classifier.", "incompatible_model")
    return np.concatenate((weight.ravel(), bias)).astype(np.float64)


def _export_candidate(
    template: onnx.ModelProto, parameters: np.ndarray
) -> tuple[bytes, ort.InferenceSession]:
    weight = parameters[:-1].astype(np.float32).reshape(1, FEATURE_COUNT)
    bias = parameters[-1:].astype(np.float32)
    for initializer in template.graph.initializer:
        array = {WEIGHT_NAME: weight, BIAS_NAME: bias}.get(initializer.name)
        if array is not None:
            initializer.CopyFrom(numpy_helper.from_array(array, initializer.name))
    template.producer_name = "ai-song-detection"
    template.producer_version = __version__
    probes = np.random.default_rng(0).uniform(-1, 1, (32, FEATURE_COUNT)).astype(np.float32)
    probes[0] = 0
    expected = expit(probes @ weight.T + bias)
    try:
        onnx.checker.check_model(template)
        content = template.SerializeToString()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        session = ort.InferenceSession(
            content, sess_options=options, providers=["CPUExecutionProvider"]
        )
        actual = session.run(["ai_probability"], {"fakeprint": probes})[0]
    except Exception as error:
        raise TrainingError(
            "The candidate ONNX model could not be loaded.", "export_failed"
        ) from error
    if (
        actual.shape != expected.shape
        or not np.isfinite(actual).all()
        or not np.allclose(actual, expected, rtol=1e-5, atol=2e-6)
    ):
        raise TrainingError("The exported model failed its numeric check.", "export_failed")
    return content, session


def _decision(score: float) -> dict[str, Any]:
    if not np.isfinite(score) or not 0 <= score <= 1:
        raise TrainingError("A model returned an invalid score.", "invalid_score")
    return {"score": score, "assessment": classify_score(score)}


def _compare(
    test_songs: list[Song],
    baseline: Detector,
    candidate: ort.InferenceSession,
    cancel_event: Event | None,
    progress: Progress,
) -> list[dict[str, Any]]:
    records = []
    progress("extracting_test", 0, len(test_songs))
    for index, song in enumerate(test_songs, 1):
        features = _extract(song, cancel_event)
        row = song.details()
        if features is None:
            failure = {"score": None, "assessment": None, **song.issue()}
            row.update(baseline=failure, candidate=dict(failure), excluded=song.excluded)
        else:
            old = baseline.score(features)
            new = float(
                candidate.run(["ai_probability"], {"fakeprint": features[None, :]})[0][0, 0]
            )
            row.update(baseline=_decision(old), candidate=_decision(new), excluded=False)
        records.append(row)
        progress("evaluating", index, len(test_songs))
    _require_usable_classes(test_songs, "test")
    return records


def _pair_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    summaries = {}
    for model in ("baseline", "candidate"):
        rows = [{"label": row["label"], **row[model]} for row in records if not row["excluded"]]
        summary = evaluation_summary(rows)
        comparable = {
            label: sum(row["label"] == label and "error" not in row for row in rows)
            for label in CLASSES
        }
        matrix = summary["confusion_matrix"]
        metrics = summary["metrics"]
        metrics.update(
            ai_detection_rate_of_comparable_ai=(
                matrix["ai_as_ai"] / comparable["ai"] if comparable["ai"] else None
            ),
            ai_detection_rate_of_comparable_ai_denominator=comparable["ai"],
            false_positive_rate_of_comparable_human=(
                matrix["human_as_ai"] / comparable["human"] if comparable["human"] else None
            ),
            false_positive_rate_of_comparable_human_denominator=comparable["human"],
        )
        summaries[model] = summary
    original = summaries["baseline"]["metrics"]
    candidate = summaries["candidate"]["metrics"]
    summaries["delta"] = {
        metric: None if old is None or candidate[metric] is None else candidate[metric] - old
        for metric, old in original.items()
        if not metric.endswith("_denominator")
    }
    outcomes = dict.fromkeys(
        ("correct_gains", "correct_losses", "correct_unchanged", "incorrect_unchanged"), 0
    )
    correctness = {
        (False, False): "incorrect_unchanged",
        (False, True): "correct_gains",
        (True, False): "correct_losses",
        (True, True): "correct_unchanged",
    }
    for row in records:
        if row["excluded"] or row["baseline"]["score"] is None or row["candidate"]["score"] is None:
            continue
        expected = "likely_ai_generated" if row["label"] == "ai" else "likely_human_created"
        before = row["baseline"]["assessment"] == expected
        after = row["candidate"]["assessment"] == expected
        outcomes[correctness[before, after]] += 1
    summaries["paired_outcomes"] = {"comparable": sum(outcomes.values()), **outcomes}
    return summaries


def _by_group(records: list[dict[str, Any]], key: str) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in records:
        if row[key] is not None:
            groups.setdefault(row[key], []).append(row)
    return {name: _pair_summary(rows) for name, rows in groups.items()}


def _dataset_details(songs: list[Song]) -> dict[str, Any]:
    details: dict[str, Any] = {}
    for split in SPLITS:
        details[split] = {}
        for label in CLASSES:
            rows = [song for song in songs if song.file.split == split and song.file.label == label]
            details[split][label] = {
                "found": len(rows),
                "usable": sum(song.error is None for song in rows),
                "failed": sum(song.error is not None and not song.excluded for song in rows),
                "duplicates": sum(song.excluded for song in rows),
            }
    manifest = json.dumps(
        [(song.file.relative_path, song.sha256) for song in songs],
        ensure_ascii=True,
        separators=(",", ":"),
    )
    details["manifest_sha256"] = hashlib.sha256(manifest.encode("utf-8")).hexdigest()
    details["train_issues"] = [
        {**song.details(), **song.issue(), "excluded": song.excluded}
        for song in songs
        if song.file.split == "train" and song.error is not None
    ]
    return details


def _write_artifacts(
    stage: Path, content: bytes, model: dict[str, Any], report: dict[str, Any]
) -> None:
    (stage / "model.onnx").write_bytes(content)
    for filename, value in (("model.json", model), ("comparison.json", report)):
        (stage / filename).write_text(
            json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
    fields = (
        "path",
        "label",
        "generator",
        "cohort",
        "sha256",
        "excluded",
        "audio_duration_seconds",
        "analyzed_duration_seconds",
        "analyzed_start_seconds",
        "analyzed_end_seconds",
    )
    comparison_fields = ("score", "assessment", "error", "code")
    names = [
        f"{model}_{field}" for model in ("baseline", "candidate") for field in comparison_fields
    ]
    with (stage / "comparison.csv").open("w", encoding="utf-8-sig", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=[*fields, *names])
        writer.writeheader()
        for row in report["records"]:
            values = {field: row[field] for field in fields}
            for side in ("baseline", "candidate"):
                for field in comparison_fields:
                    values[f"{side}_{field}"] = row[side].get(field)
            writer.writerow({name: safe_csv_cell(value) for name, value in values.items()})


def run_training(
    workspace: Path,
    output: Path,
    *,
    model_id: str | None = None,
    cancel_event: Event | None = None,
    progress: Progress | None = None,
) -> dict[str, Any]:
    """Adapt the bundled model and publish an independent run with a held-out comparison."""
    dataset = workspace.resolve() / "datasets"
    output = output.parent.resolve() / output.name
    if not output.parent.is_dir() or os.path.lexists(output) or output.is_relative_to(dataset):
        raise TrainingError(
            "Choose a new training result directory outside the dataset.", "invalid_output"
        )
    model_id = output.name if model_id is None else model_id

    def update(stage: str, completed: int, total: int) -> None:
        check_cancelled(cancel_event)
        if progress is not None:
            progress(stage, completed, total)

    update("scanning", 0, 0)
    files = list(_scan(dataset, cancel_event))
    songs = _identify(files, cancel_event, update)
    train = [song for song in songs if song.file.split == "train"]
    test = [song for song in songs if song.file.split == "test"]
    _require_usable_classes(train, "train")
    _require_usable_classes(test, "test")

    baseline = Detector()
    template_bytes = (ASSETS / "ai_music_detector.onnx").read_bytes()
    if hashlib.sha256(template_bytes).hexdigest() != MODEL_SHA256:
        raise TrainingError("The bundled model failed its checksum check.", "invalid_model")
    template = onnx.load_model_from_string(template_bytes)
    original = _baseline_parameters(template)
    parameters, iterations = _fit_dataset(train, output.parent, original, cancel_event, update)
    content, candidate = _export_candidate(template, parameters)
    records = _compare(test, baseline, candidate, cancel_event, update)
    dataset_details = _dataset_details(songs)
    created_at = datetime.now(timezone.utc).isoformat()
    model = {
        "schema_version": 1,
        "source": "custom",
        "name": "Self-trained fakeprint classifier",
        "model_id": model_id,
        "version": model_id,
        "sha256": hashlib.sha256(content).hexdigest(),
        "baseline_sha256": MODEL_SHA256,
        "upstream_commit": UPSTREAM_COMMIT,
        "feature_count": FEATURE_COUNT,
        "feature_version": FEATURE_VERSION,
        "created_at": created_at,
    }
    warnings = []
    if any(dataset_details["test"][label]["usable"] < 20 for label in CLASSES):
        warnings.append("The test split has fewer than 20 usable songs in at least one class.")
    if not any(song.file.cohort == "known" and song.error is None for song in test):
        warnings.append("The test split has no usable songs labeled as a known generator cohort.")
    report = {
        "schema_version": 1,
        "application_version": __version__,
        "created_at": created_at,
        "baseline_model": dict(baseline.model),
        "candidate_model": model,
        "feature_version": FEATURE_VERSION,
        "decision_policy": dict(DECISION_POLICY),
        "start_seconds": 0,
        "requested_duration_seconds": MAX_DURATION,
        "dataset": dataset_details,
        "training": {
            "method": "class-balanced logistic regression anchored to the bundled weights",
            "optimizer": "L-BFGS-B",
            "regularization": REGULARIZATION,
            "max_iterations": MAX_ITERATIONS,
            "iterations": iterations,
        },
        **_pair_summary(records),
        "by_cohort": _by_group(records, "cohort"),
        "by_generator": _by_group(records, "generator"),
        "records": records,
        "warnings": warnings,
        "limitations": [
            "Keep edits, clips, transcodes, and other versions of a source song in the same split.",
            "The comparison measures this test set, model pair, policy, and audio window only.",
            "Only the spectral evidence encoded by the fixed fakeprint features can be learned.",
        ],
    }

    update("exporting", 0, 1)
    try:
        with tempfile.TemporaryDirectory(prefix=".training-", dir=output.parent) as temporary:
            stage = Path(temporary) / "result"
            stage.mkdir()
            _write_artifacts(stage, content, model, report)
            if list(_scan(dataset, cancel_event)) != files:
                raise TrainingError("The dataset changed during training.", "dataset_changed")
            check_cancelled(cancel_event)
            if os.path.lexists(output):
                raise TrainingError("The training result already exists.", "invalid_output")
            stage.rename(output)
    except OSError as error:
        raise TrainingError("The training result could not be saved.", "export_failed") from error
    if progress is not None:
        progress("exporting", 1, 1)
    return report
