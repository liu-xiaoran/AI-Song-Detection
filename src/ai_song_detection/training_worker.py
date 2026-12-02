"""Own local training runs and the lifetime of their worker process."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import uuid
from contextlib import contextmanager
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
logger = logging.getLogger(__name__)


class TrainingBusyError(RuntimeError):
    """A desktop service may process one training run at a time."""


def training_workspace() -> Path:
    root = install_directory().expanduser().resolve()
    if not root.name:
        raise ValueError("The installation directory must have a name.")
    return root.with_name(f"{root.name} Training")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _run_directory(workspace: Path, identifier: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", identifier):
        raise ValueError("Invalid training run ID.")
    return workspace / "runs" / identifier


def _regular_path(path: Path) -> bool:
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


def _job_error(error) -> bool:
    return error is None or (
        isinstance(error, dict)
        and set(error) == {"code", "message"}
        and isinstance(error.get("code"), str)
        and isinstance(error.get("message"), str)
    )


def _counts(completed, total) -> bool:
    return type(completed) is int and type(total) is int and 0 <= completed <= total


def _read_job(workspace: Path, identifier: str) -> dict:
    path = _run_directory(workspace, identifier) / "job.json"
    if not _regular_path(path) or not path.is_file():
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
            and _counts(job["completed"], job["total"])
            and isinstance(job["created_at"], str)
            and isinstance(job["updated_at"], str)
            and _job_error(job["error"])
        ):
            raise ValueError("Invalid job metadata.")
        return job
    except (UnicodeError, ValueError, KeyError, TypeError) as exc:
        raise FileNotFoundError("Training run metadata could not be read.") from exc


def completed_artifact(workspace: Path, identifier: str, filename: str) -> Path:
    if filename not in ARTIFACT_NAMES:
        raise ValueError("Unknown training artifact.")
    if _read_job(workspace, identifier).get("status") != "completed":
        raise FileNotFoundError("The training run has no completed artifacts.")
    path = _run_directory(workspace, identifier) / "artifacts" / filename
    if not _regular_path(path) or not path.is_file():
        raise FileNotFoundError("Training artifact not found.")
    return path


def _write_job(workspace: Path, job: dict) -> None:
    directory = _run_directory(workspace, job["id"])
    if not _regular_path(directory) or not directory.is_dir():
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
    if not _regular_path(path):
        raise ValueError(f"Training directories must be regular folders: {path.name}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)


@contextmanager
def _training_lease(workspace: Path):
    path = workspace / ".worker.lock"
    if not _regular_path(path) or (path.exists() and not path.is_file()):
        raise OSError("The training lock is not a regular file.")
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(descriptor, "r+b", buffering=0) as lock:
        try:
            if os.name == "nt":
                import msvcrt

                if os.fstat(lock.fileno()).st_size == 0:
                    lock.write(b"0")
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise TrainingBusyError(
                "A previous training run is still stopping. Try again shortly."
            ) from exc
        yield


def _disk_jobs(workspace: Path) -> list[dict]:
    directory = workspace / "runs"
    if not _regular_path(directory) or not directory.is_dir():
        return []
    jobs = []
    for child in directory.iterdir():
        try:
            jobs.append(_read_job(workspace, child.name))
        except (ValueError, FileNotFoundError):
            continue
    return jobs


def _remove_unpublished_output(workspace: Path, job: dict) -> None:
    """Call with the worker lease or after the child has stopped."""
    directory = _run_directory(workspace, job["id"])
    if not _regular_path(directory):
        return
    for path in directory.iterdir():
        if path.name == "artifacts" or path.name.startswith(".training-"):
            if _regular_path(path) and path.is_dir():
                shutil.rmtree(path)


def _cleanup_failed_runs(workspace: Path) -> None:
    for job in _disk_jobs(workspace):
        if job["status"] in TERMINAL_STATUSES - {"completed"}:
            try:
                _remove_unpublished_output(workspace, job)
            except OSError:
                logger.warning("Could not clean unpublished training output", exc_info=True)


class TrainingWorker:
    def __init__(self, workspace: Path):
        self.workspace = workspace.absolute()
        self.dataset_path = self.workspace / "datasets"
        self._active: dict | None = None
        self._task: asyncio.Task | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._cancel_timer: asyncio.TimerHandle | None = None
        self._closing = False
        self._recover_runs()

    def prepare_dataset(self) -> Path:
        _make_directory(self.workspace)
        _make_directory(self.dataset_path)
        for split in ("train", "test"):
            _make_directory(self.dataset_path / split)
            for label in ("human", "ai"):
                _make_directory(self.dataset_path / split / label)
        return self.dataset_path

    def open_dataset(self) -> None:
        directory = self.prepare_dataset()
        if sys.platform == "win32":
            os.startfile(str(directory), "explore")
            return
        command = ["/usr/bin/open" if sys.platform == "darwin" else "xdg-open", str(directory)]
        subprocess.run(command, check=True, timeout=10, stdout=subprocess.DEVNULL)

    def _recover_runs(self) -> None:
        jobs = _disk_jobs(self.workspace)
        for job in jobs:
            if job.get("status") not in TERMINAL_STATUSES:
                job.update(
                    status="interrupted",
                    updated_at=_utc_now(),
                    error={"code": "service_restarted", "message": "The detector was stopped."},
                )
                _write_job(self.workspace, job)
        if any(job["status"] in TERMINAL_STATUSES - {"completed"} for job in jobs):
            try:
                with _training_lease(self.workspace):
                    _cleanup_failed_runs(self.workspace)
            except TrainingBusyError:
                # The orphaned child has observed EOF, but may still be unwinding.
                # The next child will clean up once it obtains the same lease.
                pass

    def jobs(self) -> list[dict]:
        jobs = {job["id"]: job for job in _disk_jobs(self.workspace)}
        active = self._active
        if active is not None:
            jobs[active["id"]] = dict(active)
        return sorted(jobs.values(), key=lambda job: job["created_at"], reverse=True)

    def get(self, identifier: str) -> dict:
        if self._active is not None and self._active["id"] == identifier:
            return dict(self._active)
        return _read_job(self.workspace, identifier)

    def start(self) -> dict:
        if self._closing or (self._task is not None and not self._task.done()):
            raise TrainingBusyError("Wait for the current training run to finish.")
        self.prepare_dataset()
        _make_directory(self.workspace / "runs")
        identifier = uuid.uuid4().hex
        _run_directory(self.workspace, identifier).mkdir(mode=0o700)
        now = _utc_now()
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
        _write_job(self.workspace, job)
        self._active = job
        self._task = asyncio.create_task(self._run(job))
        return dict(job)

    def cancel(self, identifier: str) -> dict:
        job = self.get(identifier)
        if job["status"] not in TERMINAL_STATUSES and self._active is not None:
            self._active.update(status="cancelling", updated_at=_utc_now())
            self._signal_cancel()
            return dict(self._active)
        return job

    def _signal_cancel(self) -> None:
        process = self._process
        if process is not None and process.stdin is not None and self._cancel_timer is None:
            process.stdin.close()
            self._cancel_timer = asyncio.get_running_loop().call_later(
                65, self._kill_worker, process
            )

    @staticmethod
    def _kill_worker(process: asyncio.subprocess.Process) -> None:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass

    async def _spawn(self, identifier: str) -> asyncio.subprocess.Process:
        environment = os.environ.copy()
        for name in ("OPENBLAS", "OMP", "MKL", "VECLIB_MAXIMUM"):
            environment[f"{name}_NUM_THREADS"] = "1"
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            __name__,
            str(self.workspace),
            identifier,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            env=environment,
        )

    async def _run(self, job: dict) -> None:
        result = {"status": "cancelled", "error": None}
        process = None
        try:
            if job["status"] != "cancelling":
                job.update(status="running", updated_at=_utc_now())
                _write_job(self.workspace, job)
                process = self._process = await self._spawn(job["id"])
                assert process.stdin is not None and process.stdout is not None
                if job["status"] == "cancelling":
                    self._signal_cancel()
                completion = None
                async for line in process.stdout:
                    try:
                        message = json.loads(line)
                    except (UnicodeError, ValueError):
                        logger.warning("Ignoring malformed local training worker output")
                        continue
                    if not isinstance(message, dict):
                        continue
                    if (
                        message.get("type") == "progress"
                        and isinstance(message.get("phase"), str)
                        and message["phase"] in TRAINING_PHASES
                        and _counts(message.get("completed"), message.get("total"))
                    ):
                        job.update(
                            phase=message["phase"],
                            completed=message["completed"],
                            total=message["total"],
                            updated_at=_utc_now(),
                        )
                    elif (
                        message.get("type") == "result"
                        and message.get("status") in ("completed", "failed", "cancelled")
                        and _job_error(message.get("error"))
                    ):
                        completion = {"status": message["status"], "error": message.get("error")}
                returncode = await process.wait()
                if returncode != 0 and job["status"] == "cancelling":
                    return
                if (
                    returncode
                    or completion is None
                    or completion["status"] not in {"completed", "failed", "cancelled"}
                ):
                    raise RuntimeError("The training worker exited without a valid result.")
                result = completion
                if result["status"] == "completed":
                    for name in ARTIFACT_NAMES:
                        artifact = _run_directory(self.workspace, job["id"]) / "artifacts" / name
                        if not _regular_path(artifact) or not artifact.is_file():
                            raise RuntimeError("A completed run is missing an artifact.")
        except Exception:
            logger.exception("Local training run failed")
            result = {
                "status": "failed",
                "error": {
                    "code": "training_worker_failed",
                    "message": "Training could not finish. Check the service log and try again.",
                },
            }
        finally:
            if self._cancel_timer is not None:
                self._cancel_timer.cancel()
                self._cancel_timer = None
            if process is not None and process.stdin is not None:
                process.stdin.close()
                if process.returncode is None:
                    try:
                        await asyncio.wait_for(process.communicate(), timeout=65)
                    except TimeoutError:
                        self._kill_worker(process)
                        await process.communicate()
            self._process = None
            job.update(result, updated_at=_utc_now())
            try:
                _write_job(self.workspace, job)
            except OSError:
                logger.exception("Could not save the result of local training")
                job.update(
                    status="failed",
                    error={"code": "save_failed", "message": "Could not save the training result."},
                )
            if job["status"] != "completed":
                try:
                    with _training_lease(self.workspace):
                        _remove_unpublished_output(self.workspace, job)
                except (OSError, TrainingBusyError):
                    logger.warning("Could not clean unpublished training output", exc_info=True)

    async def close(self) -> None:
        self._closing = True
        if self._active is not None and self._task is not None and not self._task.done():
            self.cancel(self._active["id"])
            await self._task


def _main() -> None:
    """A closed stdin signals cancellation, including when the service disappears."""
    from .detector import AnalysisCancelled
    from .training import TrainingError, run_training

    parser = argparse.ArgumentParser()
    parser.add_argument("workspace", type=Path)
    parser.add_argument("identifier")
    args = parser.parse_args()
    output = _run_directory(args.workspace, args.identifier) / "artifacts"
    cancel = threading.Event()

    def watch_parent() -> None:
        try:
            os.read(sys.stdin.fileno(), 1)
        finally:
            cancel.set()

    def send(**message) -> None:
        try:
            print(json.dumps(message, allow_nan=False), flush=True)
        except BrokenPipeError:
            cancel.set()

    def progress(phase: str, completed: int, total: int) -> None:
        send(type="progress", phase=phase, completed=completed, total=total)

    threading.Thread(target=watch_parent, daemon=True).start()
    try:
        with _training_lease(args.workspace):
            _cleanup_failed_runs(args.workspace)
            run_training(
                args.workspace,
                output,
                model_id=args.identifier,
                cancel_event=cancel,
                progress=progress,
            )
    except AnalysisCancelled:
        send(type="result", status="cancelled")
    except TrainingBusyError as exc:
        send(type="result", status="failed", error={"code": "training_busy", "message": str(exc)})
    except TrainingError as exc:
        send(type="result", status="failed", error={"code": exc.code, "message": str(exc)})
    else:
        send(type="result", status="completed")


if __name__ == "__main__":
    _main()
