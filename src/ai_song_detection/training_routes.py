"""Desktop-only HTTP routes for local datasets, training runs, and model activation."""

from __future__ import annotations

import subprocess
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse

from .training_store import completed_artifact
from .training_worker import TrainingBusyError, TrainingWorker

router = APIRouter(include_in_schema=False)
STATIC_DIR = Path(__file__).parent / "static"
PREFIX = "/api/v1/training"
NO_CACHE = {"Cache-Control": "no-store"}
ARTIFACT_TYPES = {
    "comparison.json": "application/json",
    "comparison.csv": "text/csv; charset=utf-8",
    "model.onnx": "application/octet-stream",
    "model.json": "application/json",
}


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})


def _desktop_worker(request: Request) -> TrainingWorker:
    state = request.app.state
    worker = getattr(state, "training", None)
    port = getattr(state, "training_port", None)
    authority = "127.0.0.1" if port == 80 else f"127.0.0.1:{port}"
    if (
        worker is None
        or port is None
        or request.client is None
        or request.client.host != "127.0.0.1"
        or request.headers.getlist("host") != [authority]
    ):
        raise _error(404, "training_unavailable", "Local training is unavailable.")
    if request.method == "POST" and request.headers.getlist("origin") != [f"http://{authority}"]:
        raise _error(403, "origin_not_allowed", "Open the local detector page to manage training.")
    return worker


@router.get("/training")
async def training_page(request: Request):
    _desktop_worker(request)
    return FileResponse(STATIC_DIR / "training.html", headers=NO_CACHE)


@router.get(PREFIX)
async def training_status(request: Request):
    worker = _desktop_worker(request)
    refresh = getattr(request.app.state, "refresh_training_model", None)
    if refresh is not None:
        await refresh()
    model = request.app.state.detector.model
    return JSONResponse(
        {
            "workspace": str(worker.workspace),
            "dataset_path": str(worker.dataset_path),
            "jobs": await run_in_threadpool(worker.jobs),
            "active_model_id": model.get("id") or model.get("model_id") or "builtin",
            "warning": getattr(request.app.state, "training_model_warning", None),
        },
        headers=NO_CACHE,
    )


@router.get(PREFIX + "/dataset")
async def training_dataset(request: Request):
    worker = _desktop_worker(request)
    try:
        counts = await run_in_threadpool(worker.dataset_counts)
    except (OSError, ValueError) as exc:
        raise _error(
            422, "training_dataset_unavailable", "Could not inspect the local dataset folders."
        ) from exc
    return JSONResponse({"counts": counts}, headers=NO_CACHE)


@router.post(PREFIX + "/open-dataset")
async def open_dataset(request: Request):
    worker = _desktop_worker(request)
    try:
        await run_in_threadpool(worker.open_dataset)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise _error(
            422, "cannot_open_dataset", "The local dataset folder could not be opened."
        ) from exc
    return JSONResponse({"opened": True}, headers=NO_CACHE)


@router.post(PREFIX + "/jobs")
async def start_training(request: Request):
    worker = _desktop_worker(request)
    try:
        job = worker.start()
    except TrainingBusyError as exc:
        raise _error(409, "training_busy", str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise _error(
            422, "training_workspace_unavailable", "Check the local training workspace permissions."
        ) from exc
    return JSONResponse(job, status_code=202, headers=NO_CACHE)


@router.get(PREFIX + "/jobs/{identifier}")
async def training_job(identifier: str, request: Request):
    worker = _desktop_worker(request)
    try:
        return JSONResponse(worker.get(identifier), headers=NO_CACHE)
    except (ValueError, FileNotFoundError) as exc:
        raise _error(404, "training_job_not_found", "The training run was not found.") from exc


@router.post(PREFIX + "/jobs/{identifier}/cancel")
async def cancel_training(identifier: str, request: Request):
    worker = _desktop_worker(request)
    try:
        return JSONResponse(worker.cancel(identifier), headers=NO_CACHE)
    except (ValueError, FileNotFoundError) as exc:
        raise _error(404, "training_job_not_found", "The training run was not found.") from exc


@router.get(PREFIX + "/jobs/{identifier}/artifacts/{filename}")
async def training_artifact(identifier: str, filename: str, request: Request):
    worker = _desktop_worker(request)
    try:
        path = completed_artifact(worker.workspace, identifier, filename)
    except (ValueError, FileNotFoundError) as exc:
        raise _error(
            404, "training_artifact_not_found", "The training artifact was not found."
        ) from exc
    return FileResponse(
        path,
        media_type=ARTIFACT_TYPES[filename],
        filename=None if filename == "comparison.json" else filename,
        headers=NO_CACHE,
    )


@router.post(PREFIX + "/models/{identifier}/activate")
async def activate_training_model(identifier: str, request: Request):
    worker = _desktop_worker(request)
    activate = getattr(request.app.state, "activate_training_model", None)
    if not callable(activate):
        raise _error(404, "training_unavailable", "Local model selection is unavailable.")
    try:
        if identifier != "builtin":
            completed_artifact(worker.workspace, identifier, "model.onnx")
        result = await activate(None if identifier == "builtin" else identifier)
    except FileNotFoundError as exc:
        raise _error(404, "training_model_not_found", "The completed model was not found.") from exc
    except ValueError as exc:
        raise _error(422, "invalid_training_model", str(exc)) from exc
    return JSONResponse(result, headers=NO_CACHE)
