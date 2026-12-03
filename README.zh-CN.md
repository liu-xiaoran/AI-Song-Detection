# AI Song Detection

在自己的电脑上筛查歌曲中的 AI 生成迹象。在 macOS 和 Windows 上，用标注歌曲调整内置检测器，再用同一批未参与训练的歌曲对比两套模型，决定是否启用候选模型。

[安装桌面版进行检测和训练](#安装桌面版进行检测和训练) · [从源码试用检测](#从源码试用检测)

[English](README.md) | [简体中文](README.zh-CN.md) | [日本語](README.ja.md) | [Español](README.es.md)

通过网页、HTTP API 或命令行进行检测。检测和桌面训练均在本机用 CPU 完成，安装后可离线使用。

## 截图与示例结果

下面的截图来自使用合成音频的本地演示。两套模型使用同一批未参与训练的 16 个音频片段进行评估，演示中为两种标签各分配了 8 个片段。

![检测页面展示自训练模型对合成片段给出的分数和分析区间](docs/images/detection-result.png)

| 合成测试集指标 | 内置模型 | 自训练模型 |
| --- | ---: | ---: |
| 标注为 AI 的片段被判为 AI | 0/8 (0%) | 6/8 (75%) |
| 标注为真人创作的片段被误判为 AI | 0/8 (0%) | 4/8 (50%) |
| 判定为不确定的片段 | 0/16 | 2/16 |
| 全部测试片段中判定正确 | 8/16 (50%) | 9/16 (56.3%) |

在这次演示中，自训练模型多检出了 6 个标注为 AI 的片段，也多误报了 4 个片段。这些数字只反映这组合成片段的结果。

![训练对比页面展示内置模型和自训练模型的指标，以及测试样本较少的提示](docs/images/model-comparison.png)

## 安装桌面版进行检测和训练

[下载项目源码 ZIP](https://github.com/liu-xiaoran/AI-Song-Detection/archive/refs/heads/main.zip)，解压后双击适用于当前电脑的安装程序。

| 平台 | 首次安装 |
| --- | --- |
| macOS 13 或更新版本，Apple Silicon 或 Intel | `Install.command` |
| Windows 10/11，x64 | `Install.cmd` |

首次安装需要联网。安装程序会准备应用专用的运行环境，并在浏览器中打开应用。之后可通过桌面的 **AI Song Detection** 入口重新打开。

- **检测歌曲。** 添加一个或多个音频文件，点击 **Start queue**。可逐首查看结果，或导出为 JSON 或 CSV。
- **训练并对比模型。** 点击 **Train a model**，再点击 **Open dataset folder**。将标注为真人创作或 AI 生成的歌曲分别放入指定的训练和测试目录，点击 **Start training**。查看 AI 检出情况、真人歌曲误报、不确定结果和逐首报告，再决定是否启用候选模型。训练完成后会导出 ONNX 模型和 JSON/CSV 对比报告。同一页面也可切回内置模型。[本地训练指南](docs/training.md)

通过桌面的 **Stop AI Song Detection** 入口停止后台服务。已支持训练的旧版首次升级到当前版本时，请运行当前源码中的安装程序。停止旧版服务或运行其更新程序前，请等待训练完成，或取消训练并等待取消完成。[安装、升级与故障排查](docs/operations.md)

## 从源码试用检测

准备 Python 3.11–3.13 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)，在项目目录中运行以下命令。首次同步需要联网。

```bash
uv sync --frozen
uv run --no-sync python -B scripts/demo_detection.py
```

示例会生成一段 12 秒的合成 WAV，通过内置检测器进行分析，并输出判定、分数和模型校验值，用于确认检测能正常运行。本地训练请使用桌面版。

## 使用命令行、HTTP API 或 Docker

### 命令行

完成上面的源码同步后，将 `song.wav` 替换为本地音频文件。安装 FFmpeg 和 ffprobe 可处理需要外部解码器的格式。

```bash
uv run ai-song-detection detect song.wav --json
```

扫描文件夹、导出报告或使用桌面版的命令入口，请参见[命令行指南](docs/operations.md#command-line-lifecycle-and-development)和[批量检测示例](docs/operations.md#batch-detection-and-reports)。

### HTTP API

将 FFmpeg 和 ffprobe 加入 PATH，运行以下命令在前台启动源码版服务。

```bash
uv run ai-song-detection serve --host 127.0.0.1 --port 8001
```

在另一个终端上传本地音频文件。在 Windows PowerShell 中使用 `curl.exe`。

```bash
curl -f -F 'file=@song.wav' http://127.0.0.1:8001/api/v1/detect
```

服务启动后，打开[交互式 API 文档](http://127.0.0.1:8001/docs)。在服务终端按 Ctrl+C 停止服务。如果 8001 端口已占用，请选用空闲端口，并在两条命令和文档地址中使用同一个端口。接口、限制和错误说明见 [HTTP 接口约定](docs/operations.md#http-contract)。

### Docker

```bash
docker compose up --build
```

打开 [http://127.0.0.1:8000](http://127.0.0.1:8000)。镜像包含运行环境、解码器和内置模型。构建镜像需要联网，推理可离线运行。

## 结果与限制

检测器输出 0 到 1 之间未经校准的模型分数，并给出以下三种判定之一。

- 分数高于 0.6 时，判为 `likely_ai_generated`。
- 分数低于 0.4 时，判为 `likely_human_created`。
- 分数介于 0.4 和 0.6 之间（含两端点）时，判为 `uncertain`。

默认分析音频的前 300 秒。也可以设置起始时间和 10–300 秒的分析时长。报告包含实际分析区间、分数、判定和所用模型信息。每次 HTTP 上传接收一个最大 100 MiB 的文件。音频须至少 10 秒，采用单声道或双声道，采样率为 16–96 kHz。[支持格式与资源限制](docs/operations.md#input-and-resource-limits)

内置模型针对 **Suno ≤ 5 和 Udio ≤ 1.5** 留下的频谱伪影。对于更新的生成器，以及混合真人创作和 AI 生成内容的歌曲，请分别用有代表性的标注音频进行评估。检测结果用于筛查。作者身份、版权归属和制作过程需要相应的佐证记录。[产品范围](docs/product-scope.md)

## 模型参考与运行成本

使用转置卷积进行上采样，可能在频谱中留下重复出现的峰。检测器减去局部频谱基线，提取 1–8 kHz 范围内的峰，得到 3,585 维频谱指纹（*fakeprint*），再用逻辑回归打分。本地训练沿用同一套特征提取方法，调整内置分类器的权重和偏置。[用傅里叶分析解释 AI 音乐的频谱伪影](https://arxiv.org/abs/2506.19108)

上游项目在自己留出的 17,866 个测试样本上测得 [99.88% 的二分类准确率](https://github.com/lofcz/ai-music-detector/tree/6ba389e94a179ac90f3eb134b741ef37baa30434#performance)。本应用采用上文所述的三档判定规则。数据集设计、性能测试和 CPU 运行成本见[评估计划](docs/evaluation.md)。

## 开发

使用上面准备好的源码环境，将 FFmpeg 和 ffprobe 加入 PATH。浏览器逻辑测试使用 Node.js 24。

```bash
uv run pytest
uv run ruff check .
node --test tests/browser/connection.test.cjs
```

英语是项目的主语言。请将凭据和私人音频保存在 Git 之外。注明来源的内置模型，是通常不提交模型产物这一规则的例外。

## 文档与许可证

- [本地训练](docs/training.md)
- [运行维护与 API 约定](docs/operations.md)
- [评估计划](docs/evaluation.md)
- [验证记录](docs/verification.md)
- [第三方声明](THIRD_PARTY_NOTICES.md)

本项目原创代码采用 [Apache 2.0](LICENSE) 许可证。来自 [lofcz/ai-music-detector](https://github.com/lofcz/ai-music-detector) 的内置模型和经改编的推理方法保留其 [MIT 许可声明](third_party/ai-music-detector/LICENSE)。软件包资源包含模型来源、固定的上游版本及校验和。其他依赖保留各自的许可证。
