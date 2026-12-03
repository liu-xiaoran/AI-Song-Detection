"""Single-worker local HTTP service with bounded uploads and temporary storage."""

import asyncio
import logging
import os
import secrets
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import APP_ID, __version__
from .detector import AudioError, Detector
from .jobs import JobStore
from .launcher import TRAINING_UPDATE_MESSAGE, UPDATE_STOP_PATH
from .model_selection import ModelSelection
from .schemas import DetectionJob, DetectionResult
from .training_routes import router as training_router
from .training_store import training_workspace
from .training_worker import TrainingWorker

MAX_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_REQUEST_BYTES = MAX_UPLOAD_BYTES + 1024 * 1024
UPLOAD_TIMEOUT_SECONDS = 120
STATIC_DIR = Path(__file__).parent / "static"
EXTENSIONS = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".aiff", ".aif", ".wma"}
logger = logging.getLogger(__name__)


class BodyLimitMiddleware:
    """Count actual streamed body bytes, including requests without Content-Length."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        try:
            declared = int(headers.get(b"content-length", b"0"))
        except ValueError:
            response = JSONResponse(
                {"detail": {"code": "invalid_length", "message": "Invalid Content-Length header."}},
                status_code=400,
            )
            return await response(scope, receive, send)
        if declared > MAX_REQUEST_BYTES:
            response = JSONResponse(
                {
                    "detail": {
                        "code": "file_too_large",
                        "message": "The upload exceeds the 100 MB file limit.",
                    }
                },
                status_code=413,
            )
            return await response(scope, receive, send)
        received = 0

        async def bounded_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > MAX_REQUEST_BYTES:
                    raise HTTPException(
                        413,
                        detail={
                            "code": "file_too_large",
                            "message": "The upload exceeds the 100 MB file limit.",
                        },
                    )
            return message

        await self.app(scope, bounded_receive, send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    builtin = Detector()
    app.state.detector = builtin
    app.state.training = None
    app.state.training_model_warning = None
    app.state.refresh_training_model = None
    if getattr(app.state, "training_port", None) is not None:
        workspace = training_workspace()
        selection = ModelSelection(workspace, builtin)
        app.state.detector = selection.detector
        app.state.training_model_warning = selection.warning
        selection_lock = asyncio.Lock()

        async def activate_training_model(model_id: str | None):
            async with selection_lock:
                detector = await run_in_threadpool(selection.activate, model_id)
                app.state.detector = detector
                app.state.training_model_warning = None
                return {"model": dict(detector.model), "warning": None}

        async def refresh_training_model():
            if selection.detector is selection.builtin:
                return
            async with selection_lock:
                await run_in_threadpool(selection.verify_loaded)
                app.state.detector = selection.detector
                app.state.training_model_warning = selection.warning

        app.state.activate_training_model = activate_training_model
        app.state.refresh_training_model = refresh_training_model
        try:
            app.state.training = TrainingWorker(workspace)
        except (OSError, ValueError):
            logger.exception("Local training workspace is unavailable.")
    app.state.active_request = False
    app.state.instance_id = os.environ.get("AI_SONG_DETECTION_INSTANCE_ID") or secrets.token_hex(24)
    app.state.control_token = os.environ.get("AI_SONG_DETECTION_CONTROL_TOKEN", "")
    app.state.analysis_lock = asyncio.Lock()
    app.state.jobs = JobStore(app.state.detector, app.state.analysis_lock)
    try:
        yield
    finally:
        if app.state.training is not None:
            await asyncio.gather(app.state.training.close(), app.state.jobs.close())
        else:
            await app.state.jobs.close()


app = FastAPI(
    title="AI Song Detection",
    version=__version__,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)
app.add_middleware(BodyLimitMiddleware)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.include_router(training_router)


@app.middleware("http")
async def restrict_browser_origin(request: Request, call_next):
    # The local service has no authentication. Block cross-origin browser submissions.
    origin = request.headers.get("origin")
    if (
        request.method == "POST"
        and origin
        and origin.rstrip("/") != str(request.base_url).rstrip("/")
    ):
        return JSONResponse(
            {
                "detail": {
                    "code": "origin_not_allowed",
                    "message": "Submit audio from this application's own page.",
                }
            },
            status_code=403,
        )
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; "
        "form-action 'self'"
    )
    return response


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/docs", include_in_schema=False)
async def api_docs():
    return FileResponse(STATIC_DIR / "api-docs.html")


@app.get("/health")
async def health(request: Request):
    refresh = getattr(request.app.state, "refresh_training_model", None)
    if refresh is not None:
        await refresh()
    detector = getattr(request.app.state, "detector", None)
    loaded = detector is not None
    ffmpeg = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
    return JSONResponse(
        {
            "app_id": APP_ID,
            "instance_id": getattr(request.app.state, "instance_id", ""),
            "pid": os.getpid(),
            "status": "ok" if loaded and ffmpeg else "degraded",
            "version": __version__,
            "model_loaded": loaded,
            "ffmpeg_available": ffmpeg,
            "training_available": getattr(request.app.state, "training", None) is not None,
            "update_stop_supported": True,
            "model": getattr(detector, "model", None),
            "model_warning": getattr(request.app.state, "training_model_warning", None),
        },
        status_code=200 if loaded and ffmpeg else 503,
        headers={"Cache-Control": "no-store"},
    )


@app.post("/_control/stop", include_in_schema=False)
async def stop_managed_service(request: Request):
    """Private launcher control; never accept browser-originated shutdown requests."""
    return _managed_shutdown(request, protect_training=False)


@app.post(UPDATE_STOP_PATH, include_in_schema=False)
async def stop_managed_service_for_update(request: Request):
    """Stop for a release switch without cancelling an accepted training run."""
    return _managed_shutdown(request, protect_training=True)


def _managed_shutdown(request: Request, *, protect_training: bool):
    token = getattr(request.app.state, "control_token", "")
    shutdown = getattr(request.app.state, "request_shutdown", None)
    if not token or not callable(shutdown):
        raise HTTPException(404, detail="Not found")
    provided = request.headers.get("X-AI-Song-Control", "")
    if (
        not request.client
        or request.client.host not in {"127.0.0.1", "::1"}
        or "origin" in request.headers
        or not secrets.compare_digest(provided.encode("utf-8"), token.encode("utf-8"))
    ):
        raise HTTPException(403, detail="Control request denied")
    training = getattr(request.app.state, "training", None)
    if protect_training and training is not None and not training.prepare_for_update():
        raise fail(409, "training_busy", TRAINING_UPDATE_MESSAGE)
    return JSONResponse(
        {"status": "stopping"},
        status_code=202,
        headers={"Cache-Control": "no-store"},
        background=BackgroundTask(shutdown),
    )


def fail(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})


UPLOAD_SCHEMA = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {"file": {"type": "string", "format": "binary"}},
                }
            }
        },
    }
}


async def save_upload(request):
    directory = None
    form = None
    try:
        async with asyncio.timeout(UPLOAD_TIMEOUT_SECONDS):
            try:
                form = await request.form(max_files=1, max_fields=0, max_part_size=MAX_UPLOAD_BYTES)
            except StarletteHTTPException as exc:
                if isinstance(exc.detail, dict):
                    raise
                raise fail(
                    400, "invalid_upload", "Submit one audio file in the 'file' field."
                ) from exc
            upload = form.get("file")
            if len(form.multi_items()) != 1 or not isinstance(upload, UploadFile):
                raise fail(422, "missing_file", "Submit one audio file in the 'file' field.")
            filename = (upload.filename or "audio").replace("\\", "/").rsplit("/", 1)[-1][:255]
            suffix = Path(filename).suffix.lower()
            if suffix not in EXTENSIONS:
                raise fail(415, "unsupported_format", "Choose a supported audio file format.")
            if upload.size is not None and upload.size > MAX_UPLOAD_BYTES:
                raise fail(413, "file_too_large", "Choose an audio file of 100 MB or less.")
            directory = tempfile.TemporaryDirectory(prefix="ai-song-")
            path = Path(directory.name) / ("upload" + suffix)
            size = 0
            with path.open("wb") as target:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_UPLOAD_BYTES:
                        raise fail(413, "file_too_large", "Choose an audio file of 100 MB or less.")
                    target.write(chunk)
            if not size:
                raise fail(422, "empty_file", "The uploaded file is empty.")
        return directory, path, filename
    except TimeoutError as exc:
        if directory:
            directory.cleanup()
        raise fail(408, "upload_timeout", "The request took too long. Please try again.") from exc
    except BaseException:
        if directory:
            directory.cleanup()
        raise
    finally:
        if form:
            await form.close()


@app.post(
    "/api/v1/detect",
    response_model=DetectionResult,
    response_model_exclude_unset=True,
    openapi_extra=UPLOAD_SCHEMA,
    responses={
        429: {"description": "Another analysis or upload is in progress; use jobs for queueing"}
    },
)
async def detect(
    request: Request,
    start_seconds: float = Query(0, ge=0, allow_inf_nan=False),
    duration_seconds: float = Query(300, ge=10, le=300, allow_inf_nan=False),
):
    """Legacy synchronous analysis. Use /jobs for queueing, stages and cancellation."""
    if request.app.state.active_request or request.app.state.jobs.pending:
        raise fail(
            429, "busy", "Another song is being analyzed. Use the jobs endpoint to queue work."
        )
    request.app.state.active_request = True
    directory = None
    try:
        if request.app.state.refresh_training_model is not None:
            await request.app.state.refresh_training_model()
        detector = request.app.state.detector
        directory, path, filename = await save_upload(request)
        async with request.app.state.analysis_lock:
            try:
                return await run_in_threadpool(
                    detector.analyze,
                    path,
                    filename=filename,
                    start_seconds=start_seconds,
                    duration_seconds=duration_seconds,
                )
            except AudioError as exc:
                raise fail(422, exc.code, str(exc)) from exc
            except Exception:
                logger.exception("Audio analysis failed")
                raise fail(
                    500, "analysis_failed", "Audio analysis failed. Please try another file."
                )
    finally:
        if directory:
            directory.cleanup()
        request.app.state.active_request = False


@app.post(
    "/api/v1/jobs",
    response_model=DetectionJob,
    status_code=202,
    openapi_extra=UPLOAD_SCHEMA,
    responses={429: {"description": "Queue full (one running and eight waiting/uploading)"}},
)
async def create_job(
    request: Request,
    start_seconds: float = Query(0, ge=0, allow_inf_nan=False),
    duration_seconds: float = Query(300, ge=10, le=300, allow_inf_nan=False),
):
    """Upload one file and enqueue it. Reports expire after one hour or 100 completed jobs."""
    jobs = request.app.state.jobs
    if not jobs.reserve():
        raise fail(429, "queue_full", "The queue is full. Wait for a job to finish and retry.")
    directory = None
    try:
        if request.app.state.refresh_training_model is not None:
            await request.app.state.refresh_training_model()
        detector = request.app.state.detector
        directory, path, filename = await save_upload(request)
        return JSONResponse(
            jobs.submit(
                directory, path, filename, start_seconds, duration_seconds, detector=detector
            ),
            status_code=202,
            headers={"Cache-Control": "no-store"},
        )
    except BaseException:
        if directory:
            directory.cleanup()
        jobs.pending -= 1
        raise


@app.get("/api/v1/jobs/{identifier}", response_model=DetectionJob)
async def get_job(identifier: str, request: Request):
    record = request.app.state.jobs.get(identifier)
    if record is None:
        raise fail(404, "job_not_found", "The job is unknown or its report has expired.")
    return JSONResponse(record, headers={"Cache-Control": "no-store"})


@app.post("/api/v1/jobs/{identifier}/cancel", response_model=DetectionJob)
async def cancel_job(identifier: str, request: Request):
    """Idempotent cooperative cancellation; cancelling is not yet a terminal state."""
    record = request.app.state.jobs.cancel(identifier)
    if record is None:
        raise fail(404, "job_not_found", "The job is unknown or its report has expired.")
    return JSONResponse(record, headers={"Cache-Control": "no-store"})
