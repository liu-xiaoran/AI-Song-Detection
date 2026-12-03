# AI Song Detection

楽曲に AI 生成の特徴があるか、お使いのコンピューターで調べられます。macOS と Windows では、ラベル付きの楽曲で内蔵モデルを調整し、学習に使っていない同じ楽曲で両モデルを比較したうえで、候補モデルを有効にするか選べます。

[検出と学習に使うデスクトップ版をインストール](#検出と学習に使うデスクトップ版をインストール) · [ソースコードから検出を試す](#ソースコードから検出を試す)

[English](README.md) | [简体中文](README.zh-CN.md) | [日本語](README.ja.md) | [Español](README.es.md)

Web 画面、HTTP API、コマンドラインから検出できます。検出とデスクトップ版の学習は、アプリを実行するコンピューターの CPU で処理され、インストール後はオフラインで動作します。

## AI 生成楽曲の検出デモ

**ローカルでの検出。** 内蔵の検出器は、Suno で生成された **COW BOP** の全編 32.7 秒を解析し、**Likely AI-generated** と判定しました。モデルのスコアは **0.999876** で、画面には丸めた値の **1.000** が表示されます。[COW BOP（Two Scuffed が Suno で生成）](https://commons.wikimedia.org/wiki/File:Two_Scuffed_-_COW_BOP_%28Suno_AI%29.oga)

**上流プロジェクトのベンチマーク。** 内蔵モデルの上流プロジェクトでは、学習に使っていない 17,866 サンプルで **二値分類の正解率 99.88%** を報告しています。内訳は AI が生成した音源 12,125 件、人が制作した音源 5,741 件です。[上流プロジェクトの評価](https://github.com/lofcz/ai-music-detector/tree/6ba389e94a179ac90f3eb134b741ef37baa30434#performance)

![COW BOP の Likely AI-generated 判定、モデルのスコア、全編の解析区間を表示するローカル検出ページ](docs/images/detection-result.png)

同じ楽曲を試すには、上記のサンプルページから元の Ogg ファイルをダウンロードし、`COW BOP.ogg` として保存してローカルの検出器に追加します。

## 検出と学習に使うデスクトップ版をインストール

[ソースコードの ZIP をダウンロード](https://github.com/liu-xiaoran/AI-Song-Detection/archive/refs/heads/main.zip)して展開し、お使いのコンピューターに対応するインストーラーをダブルクリックします。

| プラットフォーム | 初回インストール |
| --- | --- |
| macOS 13 以降、Apple Silicon または Intel | `Install.command` |
| Windows 10/11、x64 | `Install.cmd` |

初回インストールにはインターネット接続が必要です。インストーラーはアプリ専用の実行環境を用意し、ブラウザーでアプリを開きます。再度開くには、デスクトップの **AI Song Detection** を使います。

- **楽曲を検出する。** 音声ファイルを 1 つ以上追加し、**Start queue** を選びます。曲ごとの結果を確認したり、レポートを JSON または CSV で出力したりできます。
- **学習して比較する。** **Train a model** を選び、次に **Open dataset folder** を選びます。人が制作した楽曲と AI が生成した楽曲のラベル付きデータを、学習用とテスト用のフォルダーに分けて配置し、**Start training** を選びます。AI 生成曲の検出結果、人が制作した曲の誤検出、判定保留の事例、曲ごとの結果を確認してから、候補モデルを使うか決めます。学習が完了すると、ONNX モデルと JSON/CSV 形式の比較レポートが出力されます。同じページから内蔵モデルに戻せます。[ローカル学習ガイド](docs/training.md)

バックグラウンドサービスを停止するには、デスクトップの **Stop AI Song Detection** を使います。学習機能に対応した旧バージョンから初めて更新する場合は、最新のソースコードに同梱のインストーラーを使ってください。旧バージョンのサービスを停止したり、その更新機能を実行したりする前に、実行中の学習が終わるか、キャンセルが完了するまで待ってください。[インストール、更新、トラブルシューティング](docs/operations.md)

## ソースコードから検出を試す

プロジェクトのディレクトリで、Python 3.11～3.13 と [uv](https://docs.astral.sh/uv/getting-started/installation/) を使います。初回の同期にはインターネット接続が必要です。

```bash
uv sync --frozen
uv run --no-sync python -B scripts/demo_detection.py
```

デモは 12 秒の合成 WAV を生成し、内蔵の検出器を実行して、判定、スコア、モデルのチェックサムを表示します。検出処理が動作することを確認できます。ローカルで学習するには、デスクトップ版を使います。

## CLI、HTTP API、Docker を使う

### コマンドライン

上記の手順でソースコードの環境を同期したら、`song.wav` をローカルの音声ファイルに置き換えます。外部デコーダーを必要とする形式を扱うには、FFmpeg と ffprobe をインストールします。

```bash
uv run ai-song-detection detect song.wav --json
```

フォルダーのスキャン、レポートの出力、インストール済みのコマンドラッパーについては、[コマンドラインガイド](docs/operations.md#command-line-lifecycle-and-development)と[一括検出の例](docs/operations.md#batch-detection-and-reports)を参照してください。

### HTTP API

FFmpeg と ffprobe に PATH を通したうえで、ソースコードからサービスをフォアグラウンドで起動します。

```bash
uv run ai-song-detection serve --host 127.0.0.1 --port 8001
```

別のターミナルから、ローカルの音声ファイルを送信します。Windows PowerShell では `curl.exe` を使います。

```bash
curl -f -F 'file=@song.wav' http://127.0.0.1:8001/api/v1/detect
```

サービスが起動したら、[対話型 API ドキュメント](http://127.0.0.1:8001/docs)を開きます。停止するには、サーバーを起動したターミナルで Ctrl+C を押します。ポート 8001 が使用中の場合は空いているポートを選び、両方のコマンドとドキュメントの URL で同じポートを指定します。エンドポイント、制限、エラーについては [HTTP API 仕様](docs/operations.md#http-contract)を参照してください。

### Docker

```bash
docker compose up --build
```

[http://127.0.0.1:8000](http://127.0.0.1:8000) を開きます。イメージには実行環境、デコーダー、内蔵モデルが含まれます。ビルドにはインターネット接続が必要です。推論はオフラインで動作します。

## 結果と制限

検出器は 0～1 の未校正のモデルスコアを返し、次の 3 つのいずれかに判定します。

- `likely_ai_generated` はスコアが 0.6 を超える場合。
- `likely_human_created` はスコアが 0.4 未満の場合。
- `uncertain` はスコアが 0.4 以上 0.6 以下の場合。

既定では先頭 300 秒を解析します。開始位置と、10～300 秒の解析区間を指定できます。レポートには、解析した区間、スコア、判定、使用したモデルの情報が含まれます。HTTP では 1 回のアップロードにつき 100 MiB 以下のファイルを 1 つ受け付けます。音声は 10 秒以上で、サンプリングレートが 16～96 kHz のモノラルまたはステレオである必要があります。[対応形式とリソース制限](docs/operations.md#input-and-resource-limits)

内蔵モデルは **Suno ≤ 5 と Udio ≤ 1.5** に由来する特徴を対象としています。新しい生成モデルや、人の制作と AI 生成が混在する楽曲は、対象を代表するラベル付き音声を使って別途評価してください。結果はスクリーニングに使います。著作者、著作権の帰属、制作履歴の判断には、それぞれを裏付ける記録が必要です。[製品の対象範囲](docs/product-scope.md)

## モデルの参考情報と実行コスト

転置畳み込みによるアップサンプリングは、周波数スペクトルに繰り返しピークを残すことがあります。検出器はスペクトルの局所的な基準値を差し引き、1～8 kHz 帯域のピークを抽出して、3,585 個の値からなる *fakeprint* という指紋を作ります。ロジスティック回帰でこの指紋をスコア化します。ローカル学習では特徴抽出器を再利用し、内蔵分類器の重みとバイアスを調整します。[AI 生成楽曲のアーティファクトをフーリエ解析で説明する](https://arxiv.org/abs/2506.19108)

このアプリで使う 3 通りの判定ルールは上記のとおりです。データセットの設計、性能測定、CPU での実行コストについては[評価計画](docs/evaluation.md)を参照してください。

## 開発

上記の手順で用意したソースコードの環境を使用し、FFmpeg と ffprobe に PATH を通します。ブラウザーのロジックテストには Node.js 24 を使います。

```bash
uv run pytest
uv run ruff check .
node --test tests/browser/connection.test.cjs
```

プロジェクトの主言語は英語です。認証情報や非公開の音声を Git に含めないでください。出典を明記した同梱モデルは、モデル成果物をコミットしないという一般方針の例外です。

## ドキュメントとライセンス

- [ローカル学習](docs/training.md)
- [運用と API 仕様](docs/operations.md)
- [評価計画](docs/evaluation.md)
- [検証記録](docs/verification.md)
- [サードパーティーの通知](THIRD_PARTY_NOTICES.md)

このプロジェクト独自のコードには [Apache 2.0](LICENSE) ライセンスを適用しています。[lofcz/ai-music-detector](https://github.com/lofcz/ai-music-detector) 由来の同梱モデルと、それをもとに実装した推論方法については、[MIT ライセンスの通知](third_party/ai-music-detector/LICENSE)を保持しています。モデルの出典、固定した上流リビジョン、チェックサムはパッケージのアセットに含まれます。その他の依存コンポーネントには、それぞれのライセンスが適用されます。
