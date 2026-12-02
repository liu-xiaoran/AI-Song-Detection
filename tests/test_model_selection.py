"""A broken candidate must leave the built-in model usable."""

import json
import shutil

import pytest

from ai_song_detection.detector import (
    ASSETS,
    FEATURE_COUNT,
    FEATURE_VERSION,
    MODEL_SHA256,
    UPSTREAM_COMMIT,
    Detector,
)
from ai_song_detection.model_selection import FALLBACK_MESSAGE, ModelSelection


def test_selection_persists_and_falls_back_when_model_changes(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_SONG_DETECTION_STATE_DIR", str(tmp_path / "state"))
    model_id = "a1" * 16
    workspace = tmp_path / "App Training"
    run = workspace / "runs" / model_id
    artifacts = run / "artifacts"
    artifacts.mkdir(parents=True)
    (run / "job.json").write_text(
        json.dumps(
            {
                "id": model_id,
                "status": "completed",
                "phase": "exporting",
                "completed": 1,
                "total": 1,
                "created_at": "2026-12-02T00:00:00Z",
                "updated_at": "2026-12-02T00:00:01Z",
                "error": None,
            }
        ),
        encoding="utf-8",
    )
    (artifacts / "model.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "model_id": model_id,
                "source": "custom",
                "feature_count": FEATURE_COUNT,
                "feature_version": FEATURE_VERSION,
                "sha256": MODEL_SHA256,
                "upstream_commit": UPSTREAM_COMMIT,
            }
        ),
        encoding="utf-8",
    )
    candidate_file = artifacts / "model.onnx"
    shutil.copyfile(ASSETS / "ai_music_detector.onnx", candidate_file)

    baseline = Detector()
    selection = ModelSelection(workspace, baseline)
    assert selection.detector is baseline
    assert selection.activate(model_id).model["model_id"] == model_id
    assert ModelSelection(workspace, baseline).detector.model["model_id"] == model_id

    candidate_file.write_bytes(b"corrupt model")
    with pytest.raises(ValueError, match="checksum verification"):
        selection.activate(model_id)
    assert selection.detector.model["model_id"] == model_id
    selection.verify_loaded()
    assert selection.detector is baseline
    assert selection.warning == FALLBACK_MESSAGE
    restarted = ModelSelection(workspace, baseline)
    assert restarted.detector is baseline
    assert restarted.warning == FALLBACK_MESSAGE
    assert restarted.activate(None) is baseline
    assert ModelSelection(workspace, baseline).warning is None
