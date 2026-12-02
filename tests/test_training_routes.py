"""Desktop training lifecycle checks, using local subprocesses without fitting a model."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from ai_song_detection.training_routes import router
from ai_song_detection.training_worker import (
    ARTIFACT_NAMES,
    TrainingWorker,
    completed_artifact,
    training_workspace,
)

BASE = "http://127.0.0.1:8765"
API = "/api/v1/training"
ORIGIN = {"Origin": BASE}


def desktop_app(workspace: Path) -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    app.state.detector = SimpleNamespace(model={})
    app.state.training_port = 8765
    app.state.training = TrainingWorker(workspace.resolve())
    return app


def browser(app: FastAPI, address="127.0.0.1") -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=(address, 1234))
    return httpx.AsyncClient(transport=transport, base_url=BASE)


def test_training_workspace_is_a_sibling_of_installation(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "Installed AI Song Detection"
    monkeypatch.setenv("AI_SONG_DETECTION_INSTALL_DIR", str(root))
    assert training_workspace() == root.with_name(root.name + " Training")


def test_training_routes_require_local_authority_and_exact_post_origin(tmp_path):
    async def scenario():
        app = desktop_app(tmp_path)
        async with browser(app) as client:
            assert (await client.get(API)).status_code == 200
            assert (await client.get(API, headers={"Host": "wrong.test"})).status_code == 404
            assert (await client.post(API + "/jobs")).status_code == 403
            headers = {"Origin": BASE + "/"}
            assert (await client.post(API + "/jobs", headers=headers)).status_code == 403
            assert not app.state.training.dataset_path.exists()
        async with browser(app, "192.0.2.1") as client:
            assert (await client.get(API)).status_code == 404
            assert (await client.post(API + "/jobs", headers=ORIGIN)).status_code == 404
        app.state.training = None
        async with browser(app) as client:
            assert (await client.get(API)).status_code == 404

    asyncio.run(scenario())


def test_training_routes_start_publish_and_activate(tmp_path, monkeypatch):
    async def scenario():
        app = desktop_app(tmp_path)
        worker = app.state.training
        activated = []

        async def activate(model_id):
            activated.append(model_id)
            return {"model": {"model_id": model_id}, "warning": None}

        app.state.activate_training_model = activate

        async def spawn(identifier):
            output = worker.workspace / "runs" / identifier / "artifacts"
            output.mkdir()
            for name in ARTIFACT_NAMES:
                (output / name).write_text("{}", encoding="utf-8")
            return await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                'print("a diagnostic line"); print(\'{"type":"result","status":"completed"}\')',
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
            )

        monkeypatch.setattr(worker, "_spawn", spawn)
        async with browser(app) as client:
            response = await client.post(API + "/jobs", headers=ORIGIN)
            assert response.status_code == 202
            identifier = response.json()["id"]
            assert response.json()["status"] == "queued"
            assert (worker.dataset_path / "train" / "human").is_dir()
            assert (worker.dataset_path / "test" / "ai").is_dir()
            await asyncio.wait_for(worker._task, timeout=8)
            status = (await client.get(f"{API}/jobs/{identifier}")).json()
            assert status["status"] == "completed"
            url = f"{API}/jobs/{identifier}/artifacts"
            comparison = await client.get(url + "/comparison.json")
            assert comparison.json() == {}
            assert comparison.headers["cache-control"] == "no-store"
            assert "content-disposition" not in comparison.headers
            csv = await client.get(url + "/comparison.csv")
            assert csv.headers["content-disposition"] == 'attachment; filename="comparison.csv"'
            assert (await client.get(url + "/job.json")).status_code == 404
            for model_id in (identifier, "builtin"):
                response = await client.post(f"{API}/models/{model_id}/activate", headers=ORIGIN)
                assert response.status_code == 200
            assert activated == [identifier, None]
            assert (await client.get(API)).json()["jobs"][0]["id"] == identifier
        await worker.close()
        assert TrainingWorker(worker.workspace).jobs()[0]["status"] == "completed"

    asyncio.run(scenario())


def test_training_runner_serializes_and_signals_cancel(tmp_path, monkeypatch):
    async def scenario():
        app = desktop_app(tmp_path)
        worker = app.state.training

        async def spawn(_identifier):
            script = (
                'import os; print(\'{"type":"progress","phase":"scanning","completed":0,'
                '"total":1}\', flush=True); os.read(0, 1); '
                'print(\'{"type":"result","status":"cancelled"}\', flush=True)'
            )
            return await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                script,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
            )

        monkeypatch.setattr(worker, "_spawn", spawn)
        async with browser(app) as client:
            response = await client.post(API + "/jobs", headers=ORIGIN)
            identifier = response.json()["id"]
            assert (await client.post(API + "/jobs", headers=ORIGIN)).status_code == 409
            for _ in range(100):
                if worker.get(identifier)["total"] == 1:
                    break
                await asyncio.sleep(0.02)
            assert worker.get(identifier)["total"] == 1
            url = f"{API}/jobs/{identifier}"
            assert (await client.post(url + "/cancel", headers=ORIGIN)).json()[
                "status"
            ] == "cancelling"
            await asyncio.wait_for(worker._task, timeout=8)
            assert (await client.get(url)).json()["status"] == "cancelled"
            assert (await client.get(url + "/artifacts/model.onnx")).status_code == 404
            await worker.close()

    asyncio.run(scenario())


def test_interrupted_artifacts_remain_unavailable(tmp_path):
    workspace = tmp_path.resolve()
    identifier = "2a" * 16
    path = workspace / "runs" / identifier / "artifacts"
    path.mkdir(parents=True)
    (path / "model.onnx").write_bytes(b"unpublished")
    staging = path.parent / ".training-interrupted"
    staging.mkdir()
    (staging / "incomplete.json").write_text("{}", encoding="utf-8")
    (path.parent / "job.json").write_text(
        json.dumps(
            {
                "id": identifier,
                "status": "running",
                "phase": "exporting",
                "completed": 0,
                "total": 1,
                "created_at": "2026-12-02",
                "updated_at": "2026-12-02",
                "error": None,
            }
        ),
        encoding="utf-8",
    )
    recovered = TrainingWorker(workspace)
    assert recovered.get(identifier)["status"] == "interrupted"
    with pytest.raises(FileNotFoundError):
        completed_artifact(workspace, identifier, "model.onnx")
    with pytest.raises(ValueError):
        completed_artifact(workspace, "../traversal", "model.onnx")
    assert not path.exists()
    assert not staging.exists()


def test_training_commit_wins_when_cancel_arrives_after_publication(tmp_path, monkeypatch):
    async def scenario():
        worker = TrainingWorker(tmp_path.resolve())

        async def spawn(identifier):
            output = worker.workspace / "runs" / identifier / "artifacts"
            output.mkdir()
            for name in ARTIFACT_NAMES:
                (output / name).write_text("{}", encoding="utf-8")
            script = (
                'import os; print(\'{"type":"progress","phase":"exporting","completed":1,'
                '"total":1}\', flush=True); os.read(0, 1); '
                'print(\'{"type":"result","status":"completed"}\', flush=True)'
            )
            return await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                script,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
            )

        monkeypatch.setattr(worker, "_spawn", spawn)
        identifier = worker.start()["id"]
        for _ in range(100):
            if worker.get(identifier)["completed"] == 1:
                break
            await asyncio.sleep(0.02)
        assert worker.get(identifier)["completed"] == 1
        worker.cancel(identifier)
        await asyncio.wait_for(worker._task, timeout=8)
        assert worker.get(identifier)["status"] == "completed"
        assert completed_artifact(worker.workspace, identifier, "model.onnx").is_file()

        target = tmp_path / "outside.onnx"
        target.write_bytes(b"user data outside artifact dir")
        path = completed_artifact(worker.workspace, identifier, "model.onnx")
        path.unlink()
        try:
            path.symlink_to(target)
        except OSError:
            pytest.skip("File symlinks are not available on this runner.")
        with pytest.raises(FileNotFoundError):
            completed_artifact(worker.workspace, identifier, "model.onnx")

    asyncio.run(scenario())
