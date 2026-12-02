"""Load and persist the opted-in detector for one desktop installation."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

import numpy as np

from .detector import FEATURE_COUNT, FEATURE_VERSION, Detector
from .launcher import state_directory
from .training_worker import completed_artifact

FALLBACK_MESSAGE = "The selected custom model is unavailable. Using the built-in model."


class ModelSelection:
    """Publish a verified selection only after its durable pointer has been saved."""

    def __init__(self, workspace: Path, builtin: Detector) -> None:
        self.workspace = workspace
        self.pointer = state_directory() / "active-model.json"
        self.builtin = builtin
        self.detector = builtin
        self.warning: str | None = None
        self._restore()

    def _metadata(self, model_id: str) -> dict:
        manifest = completed_artifact(self.workspace, model_id, "model.json")
        metadata = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(metadata, dict):
            raise ValueError("The custom model manifest is invalid.")
        digest = metadata.get("sha256")
        if (
            metadata.get("schema_version") != 1
            or metadata.get("model_id") != model_id
            or metadata.get("source") != "custom"
            or metadata.get("feature_count") != FEATURE_COUNT
            or metadata.get("feature_version") != FEATURE_VERSION
            or not isinstance(digest, str)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or not isinstance(metadata.get("upstream_commit"), str)
        ):
            raise ValueError("The custom model is incompatible or its manifest is invalid.")
        return metadata

    def _load(self, model_id: str) -> Detector:
        metadata = self._metadata(model_id)
        model_file = completed_artifact(self.workspace, model_id, "model.onnx")
        detector = Detector(
            model_path=model_file,
            model_info={
                "name": "Self-trained fakeprint model",
                "version": model_id,
                "sha256": metadata["sha256"],
                "upstream_commit": metadata["upstream_commit"],
                "source": "custom",
                "model_id": model_id,
            },
        )
        detector.score(np.zeros(FEATURE_COUNT, dtype=np.float32))
        return detector

    def verify_loaded(self) -> None:
        """Fall back for new requests if the selected on-disk candidate becomes invalid."""
        if self.detector is self.builtin:
            return
        model_id = self.detector.model["model_id"]
        try:
            metadata = self._metadata(model_id)
            model_file = completed_artifact(self.workspace, model_id, "model.onnx")
            with model_file.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            if digest == metadata["sha256"] == self.detector.model["sha256"]:
                return
        except (OSError, ValueError, RuntimeError):
            pass
        self.detector = self.builtin
        self.warning = FALLBACK_MESSAGE

    def _restore(self) -> None:
        try:
            content = self.pointer.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except (OSError, UnicodeError):
            self.warning = FALLBACK_MESSAGE
            return
        try:
            selection = json.loads(content)
            model_id = selection["model_id"]
            if model_id is not None:
                if not isinstance(model_id, str):
                    raise ValueError("Invalid selected model ID.")
                self.detector = self._load(model_id)
        except (KeyError, TypeError, OSError, ValueError, RuntimeError):
            self.warning = FALLBACK_MESSAGE

    def _save(self, model_id: str | None) -> None:
        self.pointer.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temporary = tempfile.mkstemp(prefix=".active-model-", dir=self.pointer.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                json.dump({"model_id": model_id}, output)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.pointer)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def activate(self, model_id: str | None) -> Detector:
        try:
            candidate = self.builtin if model_id is None else self._load(model_id)
        except RuntimeError as exc:
            raise ValueError(str(exc)) from exc
        try:
            self._save(model_id)
        except OSError as exc:
            raise ValueError(
                "The model selection could not be saved. Check storage and retry."
            ) from exc
        self.detector = candidate
        self.warning = None
        return candidate
