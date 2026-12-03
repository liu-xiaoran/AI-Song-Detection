# Local training

Open the installed desktop app and select **Train a model**. If the entry is missing on an older installation, follow the [upgrade instructions](operations.md#maintenance-and-offline-installation) and reopen the app. For the first upgrade from an older build with training, use the current source installer. Before stopping the older app for the upgrade or using its `update` command, wait for training to finish or cancel it and wait for cancellation to complete.

Use **Open dataset folder** to create and open the workspace for that installation. The app processes the songs and trains on your CPU. You can do this offline after installation.

## Prepare songs

Copy audio that you have permission to use into the four folders.

| Folder | Songs |
| --- | --- |
| `train/human/` | Labeled human recordings for training |
| `train/ai/` | Labeled AI-generated recordings for training |
| `test/human/` | Independent human recordings for comparison |
| `test/ai/` | Independent AI-generated recordings for comparison |

Use audio with at least 10 seconds, a sample rate of 16–96 kHz, and mono or stereo channels. The folder counts include files with supported audio extensions. Training checks which of those files can be decoded and used.

Add recordings from the new generator you want to detect, alongside representative human recordings. Include earlier generators in both splits if you want to measure whether the candidate retains that coverage. Optionally put AI songs under `ai/new/<generator-version>/` or `ai/known/<generator-version>/` for per-generator comparisons.

Each split needs at least one usable recording of each label. If a class has no usable recordings, the failed run lists examples of the affected files and their errors. Replace those files or add usable recordings before retrying. The app counts exact copies once within the same split and label. Exact copies across splits or conflicting labels stop the run. Keep each source song, its clips, stems and re-encodings in the same split because editing audio can change its hash. Use a fresh holdout after repeatedly choosing models from the same comparison results.

## Run and read the comparison

Select **Start training**. The trainer starts from the bundled classifier's weights and extracts the same features used in regular detection. It compares both models on the first 300 seconds of every eligible test song with the same decision thresholds.

The trainer updates the logistic regression weights and bias and penalizes large changes from the built-in parameters. The same 3,585-value *fakeprint* is used throughout. Whether training improves detection of a new generator depends on the spectral patterns captured in those features and the recordings you supply. [How the detector works](../README.md#model-reference-and-runtime-cost)

The comparison shows both models, sample counts, and trained-minus-built-in changes in percentage points.

| Measure | How it is counted |
| --- | --- |
| AI detection rate | Songs labeled AI that the model flags as AI, divided by all analyzable AI songs. |
| Human false-positive rate | Songs labeled human that the model flags as AI, divided by all analyzable human songs. |
| Decision coverage | Songs with a human or AI decision, divided by all analyzable test songs. |
| Correct decisions across all test songs | Correct human or AI decisions, divided by all test songs after exact-copy deduplication. Uncertain results and failures are included in the denominator. |

The page flags small test sets and missing known-generator groups. Review the paired gains and losses, the generator breakdown, and the per-song CSV before switching. Each completed run stores `model.onnx`, `model.json`, `comparison.json`, and `comparison.csv`. The JSON includes confusion counts, input failures, both model checksums, and the training settings.

Closing the training page leaves the run active. Open the page again to see progress or cancel. If the app stops before the run finishes, start a fresh run after relaunching.

## Use or restore a model

After reviewing the comparison, select **Use this model** to make the candidate active for new requests in the installed desktop app, its HTTP API, and the installed command wrapper. The app keeps this selection across restarts. Requests already accepted keep their selected model, and every result records the model used. Select **Restore built-in model** to switch back. If a selected candidate is missing, damaged, or incompatible, the app falls back to the built-in model and displays a warning.

The `<installation name> Training` workspace is next to the installation directory. It contains `datasets/` and `runs/`. Cleanup, update, and uninstall preserve the workspace. Back up that workspace separately from the platform-specific offline installer when you need to retain datasets or artifacts. A fresh installation starts with the built-in model selected.
