# 用片头、字幕和语音查找片名

在 `review.html` 里仍有认不出的作品时，先选几部可能的影片或剧集，再让 `clues` 在指定文件中找片名或别名。**结果只供人工核对。** 单一候选也不会写入校正、改变计划、触发移动或增加预检权限。

## 先用一份外挂字幕试试

1. 使用本机原件和[独立的状态目录](usage.md)。暂停下载和移动。已有可复核的预览时直接使用，否则先运行 `reelnester all --config library.toml`。基础预览默认离线，显式开启的[在线检索](usage.md#在线检索)与线索分析分开。
2. 在媒体根和状态目录之外新建私有的 `targets.json`。将下例改成预览中状态为 `review` 的完整普通视频、唯一匹配的 SRT 和经过核实的备选目录。路径从媒体根算起，保留大小写。以下数据为合成示例。

```json
{
  "catalog": [
    {"kind":"movie","id":902,"name":"Blue Observatory","year":2020,
     "aliases":["蓝色天文台"],"source":"演示电影目录第 3 页"},
    {"kind":"tv","id":901,"name":"Night Ferry","year":2019,
     "source":"演示剧集目录第 7 页"}
  ],
  "items": [
    {"path":"_Incoming/Unknown.mkv","subtitle":"_Incoming/Unknown.en.srt"}
  ]
}
```

3. 安装可直接调用的 ffprobe。执行下列命令，打开返回的 `page`，路径相对于配置中的 `state`。在源码仓库可用 `mise run clues -- --config library.toml --targets targets.json`。

```sh
umask 077
reelnester clues --config library.toml --targets targets.json
```

共享目录 `catalog` 放 1–500 部作品，同一类型的正整数编号唯一。年份填 1800–2199 的整数。名称、出处和每个别名各限 1–180 个可打印字符，去掉首尾空格，每部最多 20 个别名。加入可能同名的作品和翻拍版，避免目录过窄。编号和出处由人提供，程序不会向在线服务验证它们。

`items` 放 1–64 个不同的相对视频路径。每项至少启用一种来源。只选本机已完成的文件，不读取 SSH 清单、独立镜像、下载中的文件、样片、花絮或原盘。请求文件限 2 MiB、UTF-8、无重复字段。工具只按请求取样，不为其他待复核项目开启识别。

选取文件时先看原始目录和片名。任一目标有下载标记、位于明确的副片目录（如多层目录下的 `Extras.1080p.WEB-DL`、`样片`）或标为副片（如 `Film-featurette.1080p.mkv`），整批都会在探测前停止。去掉该项再重试。

单独的 `Bonus.1080p.mkv` 会保留复核。同名作品目录可以佐证片名，例如 `Bonus (2020)/Bonus.1080p.WEB-DL.AAC.2.0.mkv`。这类例外只去除可完整识别的发行标签。声道数需紧跟已知音频编码。年份冲突、额外副片标识、技术标签后残留未知发布组名时不予放行。候选目录不能用于解除限制。这些判断依赖命名和已有证据，仍需确认下载完成及所选内容确为正片。

## 按需增加来源

所有来源先用 ffprobe 确认唯一普通视频轨及其时长。缺少工具或无法确认时查看页面的“采样与模型”。使用受信任且已安装的工具和数据，确保 `PATH` 能直接找到它们。程序不会安装依赖，指向 mise 的延迟安装入口不能代替可执行文件。

| 选择 | 实际读取范围 | 额外准备 |
| --- | --- | --- |
| `"subtitle":"_Incoming/Unknown.en.srt"` | 唯一归属的整份外挂 SubRip，保留已有的字幕冲突和校验否决 | 无须模型。归属和时长通过也不能证明对白同步 |
| `"subtitle":2` | 只抽取全局流编号 2 的内封 SubRip。编号从 0 开始，可用 `ffprobe -show_streams` 查看 | FFmpeg。两类字幕每次二选一，最多 8 MiB、20,000 条，超出视频时长或时间轴无效时拒用 |
| `"ocr":true` | 距片首、片尾各 0.75 秒及各四分之一片长处，后者最多距端点 4 秒。去重、去除范围外的点，最多 4 张灰度图，最长宽高 1920×1080 | FFmpeg、Tesseract 及显式指定的每份语言数据。LSTM、PSM 6、150 DPI |
| `"speech":true` | 按视频时长请求第一音轨的前后各 12 秒，视频不超过 24 秒时请求整段。转为 16 kHz 单声道 PCM，按 30 毫秒帧检测语音 | FFmpeg、PocketSphinx 5.1.1 自带的美式英语模型。使用通用词典，命中时间标记请求起点。音轨较短时实际取样可能不足，页面另列取得的音频总时长 |

例如将上例的文件项改为 `{"path":"_Incoming/Unknown.mkv","ocr":true,"speech":true,"subtitle":2}`。若只需要其中一项，删掉其他键。使用 OCR 时同时传 `--ocr-data` 和 `--ocr-lang`，其余请求省略这两个参数。语言代码用 `+` 连接，最多 8 种。下面在已按 [README](../README.md) 准备好的源码仓库中，单独为识别建立 Python 环境。安装工具和模型可能需要网络，准备好后可断网运行。

```sh
mise exec -- uv venv --python "$(mise which python)" build/clues-venv
mise exec -- uv pip install --python build/clues-venv/bin/python --only-binary :all: pocketsphinx==5.1.1
mise install conda:tesseract@5.5.6
TESS="$(mise where conda:tesseract@5.5.6)"
export PATH="$TESS/.mise-bins:$(dirname "$(mise which ffmpeg)"):$PATH"
build/clues-venv/bin/python -m reelnester clues --config library.toml --targets targets.json \
  --ocr-data "$TESS/share/tessdata" --ocr-lang eng+chi_sim
```

也可使用已有 Tesseract 安装，将数据目录指向直接包含 `eng.traineddata` 和 `chi_sim.traineddata` 的目录。已安装 wheel 时，将语音依赖装在运行 ReelNester 的同一虚拟环境。缺少适用的二进制包时可单独选用字幕或画面。基础预览和执行不依赖 Tesseract 或 PocketSphinx。

## 阅读和复查

先核对原复核理由和原计划去向。每个来源独立匹配，按 Unicode NFKC 和大小写折叠后的完整词序列检索，合并连续汉字间的空格。仅数字、无字母或不足四个字符且不足两个汉字的片名不单独采用。保留每个来源每条命中短语第一次出现的位置。标题与别名同等处理，年份只供核实。未命中可能源于目录缺漏、片名过短、画面或语音识别错误、标题在抽样范围外。

- `unique` 只说明命中目录中的一部作品。按时间回看原片，核对演职员、年份及独立资料，逐集确认季集与剪辑。台词提及另一部作品、预告、错配字幕都会导致误认。
- `ambiguous` 展示同名、别名或跨来源冲突的全部候选。`none` 表示没有足够的命中。
- `unavailable` 表示至少一个指定来源未测或不支持。即使另一个来源命中，也保留此状态。检查轨道、语言包、工具版本和字幕归属。子进程超时、超限或写出错误诊断也会放弃该项。修正后可重试。

有独立证据时再按[人工复核](usage.md#人工复核)维护逐文件更正，重新生成、审核并预检新计划。存疑时保留复核。原件、请求、预览或已使用的模型在分析期间变化会阻止发布，先确认文件稳定和预览仍有效。

## 数据保留与重放

`clues` 不调用外部服务。帧、音频、原始识别文本和字幕正文在本机处理，不另存整段素材或完整对白。状态目录下的 `clues/报告编号/` 含以下私有文件。

- `observations.json` 保存目录、原计划及扫描标识、文件身份、来源、归一化命中短语、时间和模型配置。短语可能包含原对白。工具摘要对应实际入口文件，使用启动脚本时不能覆盖其全部动态依赖。
- `report.json` 和 `index.html` 包含相对路径、原复核依据、候选及采样统计。命令也会输出结果。采样字节数统计取回的帧、PCM 和字幕，不能用于估算磁盘实际读取量。

请保护请求、日志、配置和整个报告目录。可以只保留原版软件和完整私有报告，在仅含 `state` 的配置下执行 `reelnester clues --config library.toml --replay 报告编号`。使用返回的 64 位十六进制编号。重放从已保留的命中重算候选并核对两种报告，无须媒体、目录文件、数据库或模型。若要复查识别本身、调整候选目录或换模型，需要在原件上重新取样。报告缺失或变化时先恢复完整备份，不要手改其中的内容。

首轮评测提交 `d66a5e78` 生成的是预发布格式 `clues-v1`。当前格式为 `clues-v2`，增加了语音时长说明，重新取样会生成独立的编号。旧报告需用原版本重放。

[同批盲测与资源记录](clues-blind.md)区分自动归档指标和人工复核提示。开发回归在仓库根运行 `mise exec -- python -B -m unittest tests.test_clues tests.test_clue_engines tests.test_clue_report`。
