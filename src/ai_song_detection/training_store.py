"""Persist training workspaces, job records, and completed artifacts."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import stat
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .installer import install_directory

ARTIFACT_NAMES = {"model.onnx", "model.json", "comparison.json", "comparison.csv"}
TRAINING_PHASES = {
    "scanning",
    "extracting_train",
    "training",
    "extracting_test",
    "evaluating",
    "exporting",
}
TERMINAL_STATUSES = {"completed", "failed", "cancelled", "interrupted"}
ACTIVE_STATUSES = {"queued", "running", "cancelling"}
MAX_JOB_ISSUES = 20
logger = logging.getLogger(__name__)


def training_workspace() -> Path:
    root = install_directory().expanduser().resolve()
    if not root.name:
        raise ValueError("The installation directory must have a name.")
    return root.with_name(f"{root.name} Training")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _run_directory(workspace: Path, identifier: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", identifier):
        raise ValueError("Invalid training run ID.")
    return workspace / "runs" / identifier


def is_unlinked_path(path: Path) -> bool:
    for component in (path, *path.parents):
        try:
            details = component.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        if stat.S_ISLNK(details.st_mode) or (
            getattr(details, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            return False
    return True


def dataset_directory(workspace: Path) -> Path:
    return workspace / "datasets"


def artifacts_directory(workspace: Path, identifier: str) -> Path:
    return _run_directory(workspace, identifier) / "artifacts"


def valid_job_error(error) -> bool:
    if error is None:
        return True
    fields = {"code", "message"}
    if not (
        isinstance(error, dict)
        and fields <= error.keys() <= fields | {"issues"}
        and all(isinstance(error[field], str) for field in fields)
    ):
        return False
    issues = error.get("issues", [])
    return (
        isinstance(issues, list)
        and len(issues) <= MAX_JOB_ISSUES
        and all(
            isinstance(issue, dict)
            and issue.keys() == fields | {"path"}
            and all(isinstance(value, str) for value in issue.values())
            for issue in issues
        )
    )


def valid_progress_counts(completed, total) -> bool:
    return type(completed) is int and type(total) is int and 0 <= completed <= total


def read_job(workspace: Path, identifier: str) -> dict:
    path = _run_directory(workspace, identifier) / "job.json"
    if not is_unlinked_path(path) or not path.is_file():
        raise FileNotFoundError("Training run not found.")
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        job = {
            key: stored[key]
            for key in (
                "id",
                "status",
                "phase",
                "completed",
                "total",
                "created_at",
                "updated_at",
                "error",
            )
        }
        if not (
            job["id"] == identifier
            and job["status"] in ACTIVE_STATUSES | TERMINAL_STATUSES
            and job["phase"] in TRAINING_PHASES
            and valid_progress_counts(job["completed"], job["total"])
            and isinstance(job["created_at"], str)
            and isinstance(job["updated_at"], str)
            and valid_job_error(job["error"])
        ):
            raise ValueError("Invalid job metadata.")
        return job
    except (UnicodeError, ValueError, KeyError, TypeError) as exc:
        raise FileNotFoundError("Training run metadata could not be read.") from exc


def _find_artifact(workspace: Path, identifier: str, filename: str) -> Path:
    path = artifacts_directory(workspace, identifier) / filename
    if not is_unlinked_path(path) or not path.is_file():
        raise FileNotFoundError("Training artifact not found.")
    return path


def validate_artifacts(workspace: Path, identifier: str) -> None:
    for name in ARTIFACT_NAMES:
        _find_artifact(workspace, identifier, name)


def completed_artifact(workspace: Path, identifier: str, filename: str) -> Path:
    if filename not in ARTIFACT_NAMES:
        raise ValueError("Unknown training artifact.")
    if read_job(workspace, identifier).get("status") != "completed":
        raise FileNotFoundError("The training run has no completed artifacts.")
    return _find_artifact(workspace, identifier, filename)


def write_job(workspace: Path, job: dict) -> None:
    directory = _run_directory(workspace, job["id"])
    if not is_unlinked_path(directory) or not directory.is_dir():
        raise OSError("The training run directory is unavailable.")
    path = directory / "job.json"
    fd, temporary = tempfile.mkstemp(dir=directory, prefix=".job-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            json.dump(job, target, allow_nan=False)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _make_directory(path: Path) -> None:
    if not is_unlinked_path(path):
        raise ValueError(f"Training directories must be regular folders: {path.name}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)


def list_jobs(workspace: Path) -> list[dict]:
    directory = workspace / "runs"
    if not is_unlinked_path(directory) or not directory.is_dir():
        return []
    jobs = []
    for child in directory.iterdir():
        try:
            jobs.append(read_job(workspace, child.name))
        except (ValueError, FileNotFoundError):
            continue
    return jobs


def remove_unpublished_output(workspace: Path, identifier: str) -> None:
    """Call with the worker lease or after the child has stopped."""
    directory = _run_directory(workspace, identifier)
    if not is_unlinked_path(directory):
        return
    for path in directory.iterdir():
        if path.name == "artifacts" or path.name.startswith(".training-"):
            if is_unlinked_path(path) and path.is_dir():
                shutil.rmtree(path)


def cleanup_failed_runs(workspace: Path) -> None:
    for job in list_jobs(workspace):
        if job["status"] in TERMINAL_STATUSES - {"completed"}:
            try:
                remove_unpublished_output(workspace, job["id"])
            except OSError:
                logger.warning("Could not clean unpublished training output", exc_info=True)


def prepare_dataset(workspace: Path) -> Path:
    dataset = dataset_directory(workspace)
    _make_directory(workspace)
    _make_directory(dataset)
    for split in ("train", "test"):
        _make_directory(dataset / split)
        for label in ("human", "ai"):
            _make_directory(dataset / split / label)
    return dataset


def create_queued_job(workspace: Path) -> dict:
    _make_directory(workspace / "runs")
    identifier = uuid.uuid4().hex
    _run_directory(workspace, identifier).mkdir(mode=0o700)
    now = utc_now()
    job = {
        "id": identifier,
        "status": "queued",
        "phase": "scanning",
        "completed": 0,
        "total": 0,
        "created_at": now,
        "updated_at": now,
        "error": None,
    }
    write_job(workspace, job)
    return job


def recover_interrupted_jobs(workspace: Path) -> bool:
    """Mark abandoned jobs and indicate whether unpublished files may need cleanup."""
    jobs = list_jobs(workspace)
    for job in jobs:
        if job["status"] not in TERMINAL_STATUSES:
            job.update(
                status="interrupted",
                updated_at=utc_now(),
                error={"code": "service_restarted", "message": "The detector was stopped."},
            )
            write_job(workspace, job)
    return any(job["status"] in TERMINAL_STATUSES - {"completed"} for job in jobs)
