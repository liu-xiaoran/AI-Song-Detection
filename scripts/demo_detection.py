"""Run the detection CLI on a generated WAV with the built-in model."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from desktop_smoke import synthetic_song


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="ai-song-detection-demo-") as directory:
        folder = Path(directory)
        song = folder / "synthetic.wav"
        report = folder / "report.json"
        synthetic_song(song)
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith("AI_SONG_DETECTION_")
        }
        completed = subprocess.run(
            [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                "-m",
                "ai_song_detection",
                "detect",
                str(song),
                "--json",
                "--output",
                str(report),
            ],
            cwd=folder,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        if completed.returncode:
            raise RuntimeError(completed.stderr.strip() or "The detection CLI returned an error.")

        (result,) = json.loads(report.read_text(encoding="utf-8"))
        if (
            result != json.loads(completed.stdout)
            or not 0 <= result["ai_score"] <= 1
            or result["analyzed_duration_seconds"] != 12
            or result["model"].get("source") == "custom"
        ):
            raise RuntimeError(
                "The detection CLI did not return the expected synthetic-audio report."
            )

    print("Detection demo passed on a synthetic 12-second WAV.")
    print(f"Assessment: {result['assessment']}")
    print(f"AI score: {result['ai_score']:.3f}")
    print(f"Built-in model SHA-256: {result['model']['sha256']}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as error:
        raise SystemExit(f"Detection demo failed: {error}") from None
