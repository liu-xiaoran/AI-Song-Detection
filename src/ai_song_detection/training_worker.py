"""Own local training runs and the lifetime of their worker process."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

from . import training_store as store

MAX_ERROR_WIRE_SIZE = 60_000
logger = logging.getLogger(__name__)


class TrainingBusyError(RuntimeError):
    """A desktop service may process one training run at a time."""


def _job_failure(code: str, message: str, issues: list[dict[str, str]]) -> dict:
    error = {"code": code, "message": message[:2047] + "…" if len(message) > 2048 else message}
    # The worker sends one ASCII JSON line. Leave room for the result envelope in the pipe.
    remaining = MAX_ERROR_WIRE_SIZE - len(json.dumps(error)) - 20
    details = []
    for issue in issues[: store.MAX_JOB_ISSUES]:
        path = issue["path"]
        if len(path) > 512:
            path = path[:127] + "…" + path[-384:]
        entry = {**issue, "path": path, "message": issue["message"][:240]}
        size = len(json.dumps(entry)) + 2
        if size > remaining:
            break
        details.append(entry)
        remaining -= size
    if details:
        error["issues"] = details
    return error


@contextmanager
def _training_lease(workspace: Path):
    path = workspace / ".worker.lock"
    if not store.is_unlinked_path(path) or (path.exists() and not path.is_file()):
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


class TrainingWorker:
    def __init__(self, workspace: Path):
        self.workspace = workspace.absolute()
        self.dataset_path = store.dataset_directory(self.workspace)
        self._active: dict | None = None
        self._task: asyncio.Task | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._cancel_timer: asyncio.TimerHandle | None = None
        self._closing = False
        self._recover_runs()

    def prepare_dataset(self) -> Path:
        return store.prepare_dataset(self.workspace)

    def dataset_counts(self) -> dict[str, dict[str, int]]:
        from .training import dataset_counts

        if not store.is_unlinked_path(self.dataset_path):
            raise ValueError("Dataset workspace cannot be a symbolic link.")
        return dataset_counts(self.dataset_path)

    def open_dataset(self) -> None:
        directory = self.prepare_dataset()
        if sys.platform == "win32":
            os.startfile(str(directory), "explore")
            return
        command = ["/usr/bin/open" if sys.platform == "darwin" else "xdg-open", str(directory)]
        subprocess.run(command, check=True, timeout=10, stdout=subprocess.DEVNULL)

    def _recover_runs(self) -> None:
        if not store.recover_interrupted_jobs(self.workspace):
            return
        try:
            with _training_lease(self.workspace):
                store.cleanup_failed_runs(self.workspace)
        except TrainingBusyError:
            # The orphaned child has observed EOF, but may still be unwinding.
            # The next child will clean up once it obtains the same lease.
            pass

    def jobs(self) -> list[dict]:
        jobs = {job["id"]: job for job in store.list_jobs(self.workspace)}
        active = self._active
        if active is not None:
            jobs[active["id"]] = dict(active)
        return sorted(jobs.values(), key=lambda job: job["created_at"], reverse=True)

    def get(self, identifier: str) -> dict:
        if self._active is not None and self._active["id"] == identifier:
            return dict(self._active)
        return store.read_job(self.workspace, identifier)

    def prepare_for_update(self) -> bool:
        """Close admission only if no training task is still active."""
        if self._task is not None and not self._task.done():
            return False
        self._closing = True
        return True

    def start(self) -> dict:
        if self._closing:
            raise TrainingBusyError("The detector is stopping. Reopen it to start training.")
        if self._task is not None and not self._task.done():
            raise TrainingBusyError("Wait for the current training run to finish.")
        self.prepare_dataset()
        job = store.create_queued_job(self.workspace)
        self._active = job
        self._task = asyncio.create_task(self._run(job))
        return dict(job)

    def cancel(self, identifier: str) -> dict:
        job = self.get(identifier)
        if job["status"] not in store.TERMINAL_STATUSES and self._active is not None:
            self._active.update(status="cancelling", updated_at=store.utc_now())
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
                job.update(status="running", updated_at=store.utc_now())
                store.write_job(self.workspace, job)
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
                        and message["phase"] in store.TRAINING_PHASES
                        and store.valid_progress_counts(
                            message.get("completed"), message.get("total")
                        )
                    ):
                        job.update(
                            phase=message["phase"],
                            completed=message["completed"],
                            total=message["total"],
                            updated_at=store.utc_now(),
                        )
                    elif (
                        message.get("type") == "result"
                        and message.get("status") in ("completed", "failed", "cancelled")
                        and store.valid_job_error(message.get("error"))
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
                    store.validate_artifacts(self.workspace, job["id"])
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
            job.update(result, updated_at=store.utc_now())
            try:
                store.write_job(self.workspace, job)
            except OSError:
                logger.exception("Could not save the result of local training")
                job.update(
                    status="failed",
                    error={"code": "save_failed", "message": "Could not save the training result."},
                )
            if job["status"] != "completed":
                try:
                    with _training_lease(self.workspace):
                        store.remove_unpublished_output(self.workspace, job["id"])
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
    output = store.artifacts_directory(args.workspace, args.identifier)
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
            store.cleanup_failed_runs(args.workspace)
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
        send(type="result", status="failed", error=_job_failure(exc.code, str(exc), exc.issues))
    else:
        send(type="result", status="completed")


if __name__ == "__main__":
    _main()
