# ReelNester

把本地或 NAS 上的电影、剧集和附件整理到可复核的目录中。ReelNester 先记录整棵目录树，再核实作品和季集、比较同版本质量、分配路径。**预览不改动媒体。手动移动需要预检指纹，[自动收件](docs/arrivals.md)需要同时启用策略和指定 `--run`。**

[English quick start](docs/quickstart.md) · [使用指南](docs/usage.md) · [执行与恢复](docs/execution.md) · [路线图验收](docs/roadmap.md) · [模块设计](docs/architecture.md) · [贡献指南](CONTRIBUTING.md)

## 离线试用

macOS 或 Linux，Python 3.11 及以上。基础流程仅依赖 Python 标准库。[本地片名线索](docs/clues.md)可选装 OCR 和语音引擎。源码仓库用 [mise](https://mise.jdx.dev/) 固定 Python、uv、Ruff、FFmpeg（含 ffprobe）和可选 SOPS 的版本。检查 `mise.toml` 后运行以下命令。

```sh
mise trust ./mise.toml
mise install
mise run doctor
mise run demo
```

打开 `demo-state/review.html`。示例包含两部已识别视频、一份关联字幕和一个待确认视频。期待 `verification.ok=true` 和 `projected_moves=0`。4 个源文件仍在 `demo-state/sample-media`。再次试用可指定新目录 `mise run demo -- --state ./test-preview`。

已安装 Python 的用户可直接执行 `python3 -m reelnester demo --state ./demo-state`。使用 wheel 或升级已有库时，先看[安装、发行物核验与升级](docs/distribution.md)，将新旧环境分开。

## 整理自己的媒体库

复制 [本地示例](examples/local.toml) 或 [SSH 示例](examples/ssh.toml) 为私有的 `library.toml`。填写媒体根目录和独立的本地状态目录。已有整理成果时，先按[增量说明](docs/usage.md#增量处理)建立基线。

默认从本地缓存读取 TMDB 资料。首次整理或缓存不足时，可直接[用 TMDB 自动识别](#用-tmdb-自动识别)电影和剧集。

```sh
umask 077
mise run preview -- --config ./library.toml
mise run verify -- --config ./library.toml --live
```

### 用 TMDB 自动识别

将 [TMDB API 设置](https://www.themoviedb.org/settings/api)中的 **API Read Access Token** 设为环境变量 `TMDB_ACCESS_TOKEN`，或[配置 SOPS](docs/usage.md#在线检索)。仅使用加密文件时需执行 `mise install sops`。配置了 `sops_file` 后，解密失败会停止读取凭据，不会改用环境变量。

加上 `--online` 后，ReelNester 只在缺少缓存时向 TMDB 发送候选片名、年份或作品标识等信息，不上传视频。

```sh
umask 077
mise run preview -- --config ./library.toml --online
```

### 核对预览

1. 查看状态目录中的 `verification.json`。除 `ok=true` 外，还要确认 `unavailable` 和 `projected_unavailable` 均为 `0`。若有查询失败，可改用联网预览，或检查令牌和网络后重试。
2. 打开 `review.html` 查看去向和理由。启用 `best_version = true` 后，程序按作品、季集和剪辑版本分组，再用实测技术指标选主版。其余版本单独保存在 `_Review/Duplicates`。信息不足的文件进入 `_Review/NeedsIdentification`，[原盘](docs/usage.md#原盘与随盘资源)按组保留播放结构，无法确认时原位复核。
3. 需要并排比较或暂缓整组移动时，运行 `mise run batch-review -- --config library.toml`，打开[批量复核页](docs/batch-review.md)。导入决定只更新预览。
4. 确认 `changes.json` 和 `selections.json`。需要实际移动时，先备份、暂停媒体库写入，再按[执行与恢复](docs/execution.md)预检、应用和验收。预览通过只说明清单与证据一致，识别结果仍可能有误。

## 常用任务

| 目标 | 命令 |
| --- | --- |
| 列出任务与工具版本 | `mise tasks`、`mise run doctor` |
| 格式化、静态检查、测试 | `mise run format`、`mise run lint`、`mise run test` |
| 完整开发检查、独立执行演练 | `mise run check`、`mise run smoke` |
| [量化验收与故障演练](docs/benchmark.md) | `mise run benchmark` |
| [v1.0 盲测与安全结果](docs/release-benchmark.md) | `python -B -m tests.release_benchmark --out build/release-check`，使用新目录。本轮未达到发行目标 |
| [导出版本化报告、迁移快照或接入插件](docs/interfaces.md) | `mise run contract` 查看接口，`mise run report -- --state ./preview` 读取已保存的决定 |
| [大规模目录对账](docs/index.md) | `mise run index -- --config ./library.toml`，加 `--changes` 查看最近一批差异 |
| [预览已到齐的新文件](docs/arrivals.md) | `mise run arrivals -- --config ./intake.toml --policy ./arrivals.toml` |
| [选择播放器命名模板、验收后刷新](docs/players.md) | `mise run refresh -- --help`，默认只预览 |
| [按作品回测选版和命名规则](docs/policy.md) | `mise run policy -- --config library.toml --rules rules.toml`，打开返回的离线对比页 |
| [从人工校正回测剧集别名](docs/feedback.md) | `mise run feedback -- --config library.toml --example 已校正的相对路径 --truth truth.json` |
| [比较实际画质和设备限制](docs/picture.md) | 本地预览开启 `best_version` 和 `compare_content` 后，运行 `mise run picture -- --config library.toml` |
| [从另一版追加音轨和内封字幕](docs/remux.md) | `mise run remux -- --config library.toml --donor 相对路径.mkv` 列出轨道，确认指纹后生成独立 MKV |
| [从待复核视频提取片名线索](docs/clues.md) | `mise run clues -- --config library.toml --targets targets.json`，按需选取本地字幕、画面或英语语音 |
| 分步准备清单 | `mise run scan`、`mise run fetch`、`mise run dry-run`、`mise run verify` |
| [审计已有归档](docs/audit.md) | `mise run audit -- --config ./library.toml`，打开状态目录中的 `audit/review.txt` |
| [查看健康趋势和升级清单](docs/health.md) | `mise run health -- --config ./library.toml`，打开返回的离线页面。加 `--redact` 导出汇总统计 |
| [预览 NFO 和海报补全](docs/metadata.md) | `mise run metadata -- --config ./library.toml --targets ./targets.json`，按输出的路径查看离线预览 |
| [核对字幕、预览偏移](docs/subtitles.md) | `mise run preview -- --config ./library.toml --check-subtitles` |
| 一次完成预览 | `mise run preview`，对应 `reelnester all` |
| 手动执行及恢复 | `mise run preflight`、`mise run apply`、`mise run status`、`mise run resume`、`mise run rollback` |
| 源码、wheel 和校验和 | `mise run build` |
| [离线重建、安装、升级与回退演练](docs/distribution.md#从公开源码重建) | 构建后执行 `mise run distribution-check -- --out build/distribution-check`，每次使用新目录 |

在任务名后用 `--` 传递应用参数，例如 `mise run preflight -- --help`。示例、测试和构建任务均不会对配置中的真实媒体执行移动。请将私有状态、片单和密钥留在公开仓库之外，详见[安全说明](SECURITY.md)。

## 许可与致谢

代码采用 [MIT 许可证](LICENSE)。第三方标识、元数据和服务遵循相应权利人的使用条件。

<img src="reelnester/tmdb.svg" alt="TMDB" width="112">

This product uses the TMDB API but is not endorsed or certified by TMDB.

[TMDB API FAQ](https://developer.themoviedb.org/docs/faq) · [TMDB 标识](https://www.themoviedb.org/about/logos-attribution) · [TVmaze](https://www.tvmaze.com/api) · [Cinemeta](https://v3-cinemeta.strem.io/)
