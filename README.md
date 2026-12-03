# AI Song Detection

Screen songs for signs of AI generation on your own machine. On macOS and Windows, use labeled songs to adapt the built-in detector, compare both models on the same held-out songs, then choose whether to activate the candidate.

[Install the desktop app for detection and training](#install-the-desktop-app-for-detection-and-training) · [Try detection from source](#try-detection-from-source)

[English](README.md) | [简体中文](README.zh-CN.md) | [日本語](README.ja.md) | [Español](README.es.md)

Detect with the web interface, HTTP API, or command line. Detection and desktop training run on the host CPU and work offline after installation.

## Screenshots and example results

The screens below show a local demo with synthetic audio. Both models were evaluated on the same 16 held-out clips, with 8 clips assigned each label for the demo.

![Detection page showing the trained model's score and analyzed interval for a synthetic clip](docs/images/detection-result.png)

| On the synthetic test set | Built-in model | Locally trained model |
| --- | ---: | ---: |
| AI-labeled clips flagged | 0/8 (0%) | 6/8 (75%) |
| Human-labeled clips falsely flagged | 0/8 (0%) | 4/8 (50%) |
| Uncertain decisions | 0/16 | 2/16 |
| Correct decisions across all test clips | 8/16 (50%) | 9/16 (56.3%) |

In this demo, the trained model flagged six more AI-labeled clips and produced four more false positives. The figures describe these synthetic clips only.

![Training comparison page with built-in and trained metrics and a small-test-set warning](docs/images/model-comparison.png)

## Install the desktop app for detection and training

[Download the source ZIP](https://github.com/liu-xiaoran/AI-Song-Detection/archive/refs/heads/main.zip), extract it, and double-click the installer for your computer.

| Platform | First installation |
| --- | --- |
| macOS 13 or newer, Apple Silicon or Intel | `Install.command` |
| Windows 10/11, x64 | `Install.cmd` |

The first installation requires internet access. The installer sets up a private runtime and opens the app in your browser. Use the desktop **AI Song Detection** entry to reopen it.

- **Detect songs.** Add one or more audio files and select **Start queue**. View each result or export the reports as JSON or CSV.
- **Train and compare.** Select **Train a model**, then **Open dataset folder**. Put labeled human and AI songs in separate training and test folders, then select **Start training**. Review AI detection, human false positives, uncertain cases, and per-song results before choosing whether to use the candidate. A completed run exports an ONNX model and JSON/CSV comparison reports. You can restore the built-in model from the same page. [Local training guide](docs/training.md)

Use the desktop **Stop AI Song Detection** entry to stop the background service. For the first upgrade from an older version that supports training, use the current source installer. Let any active training finish or cancel it and wait for cancellation to complete before stopping the older service or running its updater. [Installation, upgrades, and troubleshooting](docs/operations.md)

## Try detection from source

In the project directory, use Python 3.11–3.13 and [uv](https://docs.astral.sh/uv/getting-started/installation/). The first sync needs internet access.

```bash
uv sync --frozen
uv run --no-sync python -B scripts/demo_detection.py
```

The demo generates a 12-second synthetic WAV, runs the built-in detector, and prints the assessment, score, and model checksum. It verifies that detection runs. For local training, use the desktop app.

## Use the CLI, HTTP API, or Docker

### Command line

After the source sync above, replace `song.wav` with a local audio file. Install FFmpeg and ffprobe to support formats that need the external decoder.

```bash
uv run ai-song-detection detect song.wav --json
```

For folder scans, report export, or the installed command wrapper, see the [command-line guide](docs/operations.md#command-line-lifecycle-and-development) and [batch detection examples](docs/operations.md#batch-detection-and-reports).

### HTTP API

With FFmpeg and ffprobe on PATH, run the source service in the foreground.

```bash
uv run ai-song-detection serve --host 127.0.0.1 --port 8001
```

In another terminal, send a local audio file. In Windows PowerShell, use `curl.exe`.

```bash
curl -f -F 'file=@song.wav' http://127.0.0.1:8001/api/v1/detect
```

Open [interactive API documentation](http://127.0.0.1:8001/docs) on the running service. Press Ctrl+C in the server terminal to stop it. If port 8001 is occupied, choose a free port and use it in both commands and the docs URL. See the [HTTP contract](docs/operations.md#http-contract) for endpoints, limits, and errors.

### Docker

```bash
docker compose up --build
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The image includes the runtime, decoder, and built-in model. Building requires internet access. Inference runs offline.

## Results and limits

The detector returns an uncalibrated model score from 0 to 1 and assigns one of three assessments.

- `likely_ai_generated` for scores above 0.6.
- `likely_human_created` for scores below 0.4.
- `uncertain` for scores from 0.4 through 0.6 inclusive.

Analysis defaults to the first 300 seconds. You can choose a start offset and a 10–300-second window. Reports include the analyzed interval, score, assessment, and model identity. Each HTTP upload accepts one file up to 100 MiB. Audio must be at least 10 seconds long, mono or stereo, and sampled at 16–96 kHz. [Supported formats and resource limits](docs/operations.md#input-and-resource-limits)

The built-in model targets artifacts from **Suno ≤ 5 and Udio ≤ 1.5**. Evaluate newer generators and mixed-production tracks separately with representative labeled audio. Use the result for screening. Authorship, copyright ownership, and production history require supporting records. [Product scope](docs/product-scope.md)

## Model reference and runtime cost

Upsampling with transposed convolutions can leave repeating peaks in the frequency spectrum. The detector subtracts the local spectral baseline to isolate those peaks in the 1–8 kHz band and produce a 3,585-value fingerprint called a *fakeprint*. Logistic regression scores that fingerprint. Local training reuses the feature extractor and adjusts the weights and bias of the built-in classifier. [A Fourier Explanation of AI-music Artifacts](https://arxiv.org/abs/2506.19108)

The upstream project's [99.88% binary classification accuracy](https://github.com/lofcz/ai-music-detector/tree/6ba389e94a179ac90f3eb134b741ef37baa30434#performance) was measured on its own 17,866 held-out samples. The app's three-way decision policy is documented above. See the [evaluation plan](docs/evaluation.md) for dataset design, performance measurement, and CPU runtime cost.

## Development

Use the source environment above, FFmpeg and ffprobe on PATH, and Node.js 24 for browser logic tests.

```bash
uv run pytest
uv run ruff check .
node --test tests/browser/connection.test.cjs
```

English is the primary project language. Keep credentials and private audio out of Git. The bundled, attributed model is the intentional exception to the general rule against committing model artifacts.

## Documentation and license

- [Local training](docs/training.md)
- [Operations and API contract](docs/operations.md)
- [Evaluation plan](docs/evaluation.md)
- [Verification record](docs/verification.md)
- [Third-party notices](THIRD_PARTY_NOTICES.md)

Original project code is licensed under [Apache 2.0](LICENSE). The bundled model and adapted inference method from [lofcz/ai-music-detector](https://github.com/lofcz/ai-music-detector) retain their [MIT notice](third_party/ai-music-detector/LICENSE). Model provenance, pinned upstream revision, and checksum are included in the package assets. Other dependencies retain their respective licenses.
