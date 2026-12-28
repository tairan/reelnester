# 路线图验收

[GitHub 路线图 #1](https://github.com/tairan/reelnester/issues/1) 的 **23/23** 个子任务已完成，覆盖 8 个里程碑、72 项验收条件。**v1.0 未达标，未发行。** 受测包版本为 `0.2.0`。

## 为什么未放行

[首测报告](release-benchmark.md)沿用[量化基线](benchmark.md)的 M1–M9 口径。合成样本由两个 AI 角色分别独立标注，未经过人工标注或第三方认证。macOS 真机和 Linux 容器的 8 组运行共用同一批 615 个对象。

- **M1 自动归档准确率**为 477/477。95% Wilson 区间为 99.20%–100%，样本量与抽样方式不足以证明达到 99.99%。
- **M2 自动处理覆盖率**为 477/585（81.54%），未达 99%。138 个待复核对象中，108 个在支持范围内，30 个在测试前已标为范围外。
- **M8 离线复现**为 537/615（87.32%），未达 100%。615 个对象都能原样重放，但 [60 个不同剪辑版和 18 个缺少年份的对象](release-benchmark.md#差异定位)与预期去向不符。
- **M3–M7 文件安全**通过了[六个约定场景](release-benchmark.md#文件安全矩阵)，含本地中断恢复、回滚和目标占用。未测实体 NAS、SMB/NFS、多人写入或断电。**M9 决策可解释性**为 477/477，限本集自动决定。

支持范围内的 108 个待复核对象中，有 30 个因季号冲突必须复核。即使其余 78 个都能正确自动归档，满足 M8 的前提下，M2 也至多为 555/585（94.87%），离 99% 所需的 580 个还差 25 个。建议保留本集做公开回归和压力测试，另按实际来件比例预先冻结独立样本，单独评估日常覆盖率。

## 离线复跑

在 macOS 或 Linux 的公开源码根目录运行，需 Python 3.11+（含 SQLite）和支持硬链接、文件锁及目录同步的可写本地 POSIX 临时卷。wheel 不含测试程序。无需媒体、凭据、网络或 FFmpeg。每次选用新的输出目录。

```sh
PYTHONIOENCODING=utf-8 python -B -m tests.benchmark --out build/benchmark
python -B -m tests.release_benchmark --out build/release-check
python -B -m tests.release_benchmark --out build/target-check --require-targets
```

依次预期退出 **0、0、2**。首条命令指定 UTF-8，避免旧基准在 ASCII 环境中打印中文时报错。前两次退出 0 表示评测完整且安全检查通过。第三次同时检查全部目标，未达或证据不足时退出 2。评测不完整或安全检查失败时退出 1，盲测复用已有目录也会退出 1。查看各目录的 `results.md` 和 `results.json`，本轮盲测为 `release_ready=false`。

## 按里程碑查验

任务名链接到指南或报告。Issue 记录验收条件、复跑步骤和结果，PR 对应合并的改动。

### [v0.2](https://github.com/tairan/reelnester/milestone/1) 量化基线与执行恢复

- [量化基线](benchmark.md) · [Issue #2](https://github.com/tairan/reelnester/issues/2) · [PR #25](https://github.com/tairan/reelnester/pull/25)　首批 22 个合成对象单独统计，未与 v1.0 样本合并。
- [mise 工具链与诊断](../CONTRIBUTING.md#reproduce-the-toolchain) · [Issue #3](https://github.com/tairan/reelnester/issues/3) · [PR #26](https://github.com/tairan/reelnester/pull/26)　缺 ffprobe 时诊断失败，未安装可选的 SOPS 时只提示。
- [主版本选择](usage.md#主版本选择) · [Issue #4](https://github.com/tairan/reelnester/issues/4) · [PR #27](https://github.com/tairan/reelnester/pull/27)　启用选版后，同一剪辑选一个主版，其余副本和附件保留。
- [防覆盖、恢复与回滚](execution.md#在隔离存储上演练) · [Issue #5](https://github.com/tairan/reelnester/issues/5) · [PR #28](https://github.com/tairan/reelnester/pull/28)　通过真实回环 SSH 在隔离卷演练，未测实体 NAS。

### [v0.3](https://github.com/tairan/reelnester/milestone/2) 内容比对与原盘

- [相同文件、转码与剪辑](usage.md#比对文件与剪辑) · [Issue #6](https://github.com/tairan/reelnester/issues/6) · [PR #29](https://github.com/tairan/reelnester/pull/29)　音画抽样仅供复核，可能漏掉采样窗口之间的差异。
- [蓝光、DVD、ISO 和花絮](usage.md#原盘与随盘资源) · [Issue #7](https://github.com/tairan/reelnester/issues/7) · [PR #30](https://github.com/tairan/reelnester/pull/30)　按组核对目录和随盘文件，未测商业盘播放。

### [v0.4](https://github.com/tairan/reelnester/milestone/3) 归属核验与补全

- [多源核验与发行顺序](benchmark.md#发行顺序留出集) · [Issue #8](https://github.com/tairan/reelnester/issues/8) · [PR #31](https://github.com/tairan/reelnester/pull/31)　首次盲测误配 1 项，修复后公开回归将缺少 DVD 发行表的分集留审。
- [错片、缺集与损坏审计](audit.md) · [Issue #9](https://github.com/tairan/reelnester/issues/9) · [PR #32](https://github.com/tairan/reelnester/pull/32)　仅对指定文件深度解码，修复建议不改库。
- [字幕归属与时间轴](subtitles.md#复跑) · [Issue #10](https://github.com/tairan/reelnester/issues/10) · [PR #33](https://github.com/tairan/reelnester/pull/33)　校正另存副本，未测图形字幕 OCR 或音频对嘴。
- [NFO 与海报补全](metadata.md#用合成样例跑一遍) · [Issue #11](https://github.com/tairan/reelnester/issues/11) · [PR #34](https://github.com/tairan/reelnester/pull/34)　使用模拟服务，独立导出，保留原库手工编辑。

### [v0.5](https://github.com/tairan/reelnester/milestone/4) 索引、收件与播放器

- [增量索引与重建](index.md#复跑测量) · [Issue #12](https://github.com/tairan/reelnester/issues/12) · [PR #35](https://github.com/tairan/reelnester/pull/35)　百万节点实测限本地单卷索引，未测全套归档性能。
- [自动收件与跨卷传输](arrivals.md) · [Issue #13](https://github.com/tairan/reelnester/issues/13) · [PR #36](https://github.com/tairan/reelnester/pull/36)　需完成清单、启用策略和 `--run`。中断后只按原日志向前恢复。
- [播放器命名与刷新](players.md#复跑与覆盖边界) · [Issue #14](https://github.com/tairan/reelnester/issues/14) · [PR #37](https://github.com/tairan/reelnester/pull/37)　Jellyfin、Kodi 实测扫描，Plex、Emby 仅测命名模拟与回环协议。

### [v0.6](https://github.com/tairan/reelnester/milestone/5) 复核、偏好与健康趋势

- [版本对比与批量复核](batch-review.md#用合成库复跑) · [Issue #15](https://github.com/tairan/reelnester/issues/15) · [PR #38](https://github.com/tairan/reelnester/pull/38)　导入决定只更新预览。Chrome 模拟触控，未测实体手机。
- [选版偏好与命名回测](policy.md#离线演练) · [Issue #16](https://github.com/tairan/reelnester/issues/16) · [PR #39](https://github.com/tairan/reelnester/pull/39)　回测五种偏好，原盘仅验结构。
- [健康趋势与升级清单](health.md#复跑合成验收) · [Issue #17](https://github.com/tairan/reelnester/issues/17) · [PR #40](https://github.com/tairan/reelnester/pull/40)　只读报告估算可节省空间，检查本身释放 0 字节。

### [v0.7](https://github.com/tairan/reelnester/milestone/6) 画质与轨道合并

- [画质与设备兼容性](picture-blind.md) · [Issue #18](https://github.com/tairan/reelnester/issues/18) · [PR #41](https://github.com/tairan/reelnester/pull/41)　首轮选对 4/15，11 组未决。建议仅供复核，不改动计划。
- [无重编码合并音轨与字幕](remux.md#可复跑验收) · [Issue #19](https://github.com/tairan/reelnester/issues/19) · [PR #42](https://github.com/tairan/reelnester/pull/42)　核对两份同剪辑 MKV 的轨道和时序，未测口型或实机播放。

### [v0.8](https://github.com/tairan/reelnester/milestone/7) 本地线索与人工反馈

- [OCR、语音与画面线索](clues-blind.md) · [Issue #20](https://github.com/tairan/reelnester/issues/20) · [PR #43](https://github.com/tairan/reelnester/pull/43)　线索仅供参考，27 个唯一候选中有 2 个误报。
- [剧集别名规则回测](feedback.md#用公开样本复跑) · [Issue #21](https://github.com/tairan/reelnester/issues/21) · [PR #44](https://github.com/tairan/reelnester/pull/44)　训练样本与留出集分开，逐项确认不计入自动覆盖率。

### [v1.0](https://github.com/tairan/reelnester/milestone/8) 接口、升级与验收报告

- [CLI、报告与插件](interfaces.md#复跑验收) · [Issue #22](https://github.com/tairan/reelnester/issues/22) · [PR #45](https://github.com/tairan/reelnester/pull/45)　离线核验三类插件接口，未验证外部程序安全。
- [安装、重建与升级回退](distribution.md#支持范围与实测) · [Issue #23](https://github.com/tairan/reelnester/issues/23) · [PR #46](https://github.com/tairan/reelnester/pull/46)　macOS 与 Linux 完成安装演练，SSH 使用隔离卷，未测实体 NAS 或跨版本续跑在途任务。
- [盲测与文件安全](release-benchmark.md) · [Issue #24](https://github.com/tairan/reelnester/issues/24) · [PR #47](https://github.com/tairan/reelnester/pull/47)　本项完成结果披露，发行目标仍未满足。
