import csv
import hashlib
import json
from threading import Event

import numpy as np
import pytest
import soundfile as sf

from ai_song_detection import training
from ai_song_detection.detector import MODEL_SHA256, AnalysisCancelled, Detector
from ai_song_detection.training import TrainingError, run_training


def write_track(path, seed, *, ai=False, seconds=10):
    signal = np.random.default_rng(seed).normal(0, 0.035, 16000 * seconds)
    if ai:
        signal += 0.12 * np.sin(2 * np.pi * 4500 * np.arange(len(signal)) / 16000)
    sf.write(path, signal, 16000)


@pytest.fixture
def workspace(tmp_path):
    for split in ("train", "test"):
        generator = "ai/new/example-v2" if split == "test" else "ai/example-v2"
        for label in ("human", generator):
            (tmp_path / "datasets" / split / label).mkdir(parents=True)
    return tmp_path


def populate(workspace):
    for split_index, split in enumerate(("train", "test")):
        write_track(workspace / "datasets" / split / "human" / "human.wav", split_index)
        generator = "ai/new/example-v2" if split == "test" else "ai/example-v2"
        write_track(
            workspace / "datasets" / split / generator / "ai.wav",
            10 + split_index,
            ai=True,
        )


def test_trains_and_compares_the_exported_model_without_using_test_labels(workspace, monkeypatch):
    monkeypatch.setattr(training, "FIT_BATCH_SIZE", 1)
    populate(workspace)
    test = workspace / "datasets" / "test"
    human = test / "human" / "human.wav"
    (human.parent / "repeat.wav").write_bytes(human.read_bytes())
    write_track(test / "human" / "too-short.wav", 2, seconds=1)
    stages = []
    output = workspace / "first"
    report = run_training(
        workspace, output, model_id="training-example", progress=lambda *args: stages.append(args)
    )

    assert {path.name for path in output.iterdir()} == {
        "model.onnx",
        "model.json",
        "comparison.json",
        "comparison.csv",
    }
    model = json.loads((output / "model.json").read_text(encoding="utf-8"))
    assert model["model_id"] == "training-example"
    assert model["baseline_sha256"] == MODEL_SHA256
    assert model["sha256"] == hashlib.sha256((output / "model.onnx").read_bytes()).hexdigest()
    assert model["sha256"] != MODEL_SHA256
    assert json.loads((output / "comparison.json").read_text(encoding="utf-8")) == report
    assert report["dataset"]["test"]["human"] == {
        "found": 3,
        "usable": 1,
        "failed": 1,
        "duplicates": 1,
    }
    assert report["warnings"]
    assert any("no usable songs" in warning for warning in report["warnings"])
    assert report["baseline"]["total"] == report["candidate"]["total"] == 3
    assert report["candidate"]["completed"] == 2
    assert report["paired_outcomes"]["comparable"] == 2
    assert sum(report["paired_outcomes"].values()) == 4
    assert report["by_generator"]["example-v2"]["baseline"]["total"] == 1
    assert report["by_cohort"]["new"] == report["by_generator"]["example-v2"]
    assert report["delta"]["correct_decisions_of_all_inputs"] == pytest.approx(
        report["candidate"]["metrics"]["correct_decisions_of_all_inputs"]
        - report["baseline"]["metrics"]["correct_decisions_of_all_inputs"]
    )
    assert stages[0] == ("scanning", 0, 0)
    assert stages[-1] == ("exporting", 1, 1)
    assert {stage[0] for stage in stages} == {
        "scanning",
        "extracting_train",
        "training",
        "extracting_test",
        "evaluating",
        "exporting",
    }

    baseline_row = next(row for row in report["records"] if row["path"] == "test/human/human.wav")
    assert baseline_row["baseline"]["score"] == pytest.approx(Detector().analyze(human)["ai_score"])
    promoted = Detector(model_path=output / "model.onnx", model_info=model)
    assert baseline_row["candidate"]["score"] == pytest.approx(promoted.analyze(human)["ai_score"])
    assert baseline_row["analyzed_start_seconds"] == 0
    assert baseline_row["analyzed_end_seconds"] == 10
    short_row = next(row for row in report["records"] if row["path"].endswith("too-short.wav"))
    assert short_row["baseline"] == short_row["candidate"]
    assert short_row["candidate"]["code"] == "audio_too_short"
    with (output / "comparison.csv").open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 4
    assert {row["candidate_code"] for row in rows} == {"", "audio_too_short", "duplicate"}

    ai = test / "ai" / "new" / "example-v2" / "ai.wav"
    (ai.parent / "new.wav").write_bytes(human.read_bytes())
    human.unlink()
    (human.parent / "repeat.wav").unlink()
    ai.rename(human)
    changed = run_training(workspace, workspace / "second")
    assert changed["dataset"]["manifest_sha256"] != report["dataset"]["manifest_sha256"]
    assert changed["candidate_model"]["sha256"] == model["sha256"]


@pytest.mark.parametrize("destination", ["test/human", "train/ai/example-v2"])
def test_rejects_exact_cross_split_and_cross_label_overlap(workspace, destination):
    populate(workspace)
    dataset = workspace / "datasets"
    content = (dataset / "train" / "human" / "human.wav").read_bytes()
    (dataset / destination / "copied.wav").write_bytes(content)
    output = workspace / "result"
    with pytest.raises(TrainingError) as failure:
        run_training(workspace, output)
    assert failure.value.code == "dataset_overlap"
    assert not output.exists()


def test_rejects_a_class_with_no_usable_songs(workspace):
    populate(workspace)
    write_track(workspace / "datasets" / "train" / "human" / "human.wav", 6, seconds=1)
    output = workspace / "result"
    with pytest.raises(TrainingError, match="one usable human and one usable AI") as failure:
        run_training(workspace, output)
    assert failure.value.code == "insufficient_data"
    assert not output.exists()


def test_cancel_or_input_changes_do_not_publish_model(workspace):
    populate(workspace)
    output = workspace / "result"
    event = Event()

    def cancel_at_fit(stage, _completed, _total):
        if stage == "training":
            event.set()

    with pytest.raises(AnalysisCancelled):
        run_training(workspace, output, cancel_event=event, progress=cancel_at_fit)
    assert not output.exists()

    def change_before_commit(stage, completed, _total):
        if stage == "exporting" and completed == 0:
            write_track(workspace / "datasets" / "test" / "human" / "unexpected.wav", 90)

    with pytest.raises(TrainingError) as failure:
        run_training(workspace, output, progress=change_before_commit)
    assert failure.value.code == "dataset_changed"
    assert not output.exists()
    assert not list(workspace.glob(".training-*"))


def test_ignores_linked_files_and_directories_under_class_folders(workspace):
    populate(workspace)
    outside = workspace / "outside"
    outside.mkdir()
    write_track(outside / "outside.wav", 60)
    destination = workspace / "datasets" / "test" / "human"
    try:
        (destination / "linked.wav").symlink_to(outside / "outside.wav")
        (destination / "linked-folder").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("This platform cannot create symbolic links in the test workspace.")
    report = run_training(workspace, workspace / "result")
    assert report["dataset"]["test"]["human"]["found"] == 1
