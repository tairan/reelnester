# 安装、发行物核验与升级

首次使用可以直接[离线安装](#从可信发行物离线试用)。升级已有库时，先保留旧程序，确认执行端没有未完成的批次，再在副本上演练。当前项目和本次演练使用的历史源码都声明版本 `0.2.0`。请同时记录源码提交和 wheel 的 SHA-256，两个同名包分目录存放、分环境安装。

## 从可信发行物离线试用

在可信的完整发行目录中操作。先用独立可信渠道取得的摘要核对两个包，再检查随包的 `SHA256SUMS`。同目录的清单能检测传输损坏，不能认证发布者。使用带 `venv`、`ensurepip` 和 SQLite 的 Python 3.11+。下面使用 macOS 的 `shasum`，Linux 也可用 `sha256sum --check SHA256SUMS`。

```sh
set -e
umask 077
shasum -a 256 -c SHA256SUMS
DIST=$PWD
TRY=$(mktemp -d)
python3 -I -m venv "$TRY/env"
"$TRY/env/bin/python" -I -m pip --isolated install --no-index --no-deps --disable-pip-version-check "$DIST"/reelnester-0.2.0-py3-none-any.whl
(
  cd "$TRY"
  env/bin/reelnester demo --state sample
  env/bin/reelnester verify --state sample --root sample/sample-media --live
)
```

在 `$TRY/sample/review.html` 查看两部已识别视频、一份关联字幕和一个待审视频。预期两个包均显示 `OK`，现场验证 `ok=true`、`replayed=true`、`projected_moves=0`。4 个源文件均留在示例库。缺少 `venv` 或 `ensurepip` 时先补齐对应解释器组件。试用无需账号、网络、真实媒体、FFmpeg 或 SOPS。正式使用请将新环境建在持久目录。

## 支持范围与实测

客户端支持 macOS、Linux 的 CPython 3.11 及以上版本。SSH 远端需要 Python 3.8+、SQLite 和可非交互登录的受信账户，运行客户端发送的执行器，无需在 NAS 安装 wheel。实际移动要求媒体根和父目录同卷、可建私有目录、文件锁、硬链接、目录同步及同卷更名。仅能读目录或挂载成功，仍不足以承诺可恢复执行。详见[执行环境与回滚](execution.md)。

| 环境 | 本轮组合 | 验证内容 |
| --- | --- | --- |
| macOS 真机 | 27.2.1 arm64，CPython 3.11.18、3.12.16、3.13.18、3.14.11 | 分别新建两套环境，安装同一对 wheel，演示、升级、受损副本恢复、应用和回滚 |
| Linux 容器 | arm64，以上四个解释器，非特权账户、断网、临时卷 | 重复同一组安装和升级。另用 3.13.18 从 macOS 导出源码重建，两个包的摘要分别与原包相同 |
| GitHub Actions | Ubuntu 的 Python 3.11–3.14 源码测试，另设工具链固定的发行作业 | 各作业实测状态和跳过数见 [#23](https://github.com/tairan/reelnester/issues/23) 的对应提交。完整发行作业核对归档、隔离安装和状态恢复 |
| SSH 隔离存储 | macOS 3.12.16、3.13.18 客户端，Linux arm64 Python 3.13.18 和 SQLite 3.46.1，Btrfs 专卷、tmpfs 异卷 | 从安装包运行合成库，验证锁、拒绝、断连恢复和四批回滚。每种组合单独计数 |

未测实体 NAS、真实账户、SMB/NFS 直接挂载、断电、并发写入与远端所有 Python 小版本。Windows 原生客户端不在本次支持范围。上述不同平台复跑同一批样本，不累计为更多独立对象。

## 从公开源码重建

在已检查的仓库根操作。先检查 `mise.toml`，安装工具链。首次安装工具和获取构建后端需要联网。准备好缓存后可给 `build` 追加 `--offline`。本次固定 Python 3.13.18、uv 0.14.0、setuptools 84.2.1。更新时同时测试两种文件权限掩码和两种归档，记录平台及压缩库版本。

```sh
set -e
mise trust ./mise.toml
mise install
mise run doctor
CASE=$(mktemp -d)
(umask 022 && mise run build -- --out-dir "$CASE/dist")
(umask 077 && mise run distribution-check -- --dist "$CASE/dist" --out "$CASE/check")
cat "$CASE/check/upgrade/report.md"
```

- `dist/source` 只含公开清单允许的代码、测试、配置、文档和资源。构建会检查源码包及 wheel 的项目名、版本、Python 要求、MIT 声明和 LICENSE，核对随附文件并拒绝已知隐私特征。wheel 内置的 TMDB 标识与致谢见 [README](../README.md#许可与致谢)。分享前仍要人工审查内容及文件名，禁止发布个人清单、私有路径、配置、日志和凭据。构建不会上传。
- 只分发通过上述检查的发行物。在工作目录直接运行 `uv build` 会跳过公开清单和内容检查。`distribution-check` 会在临时副本放入合成的个人配置，分别检查导出清单和原生源码包的排除规则。
- `distribution-check` 要求新的输出目录。它逐项比对公开源码，在另一目录以严格掩码离线重建，核对两包及校验清单，用两个独立环境在源码树外安装，并检查实际导入路径、包内容和离线演示。结果见 `check/results.json`，升级证据见 `check/upgrade/`。成功退出 0。摘要不同、旧版缺失、迁移或恢复失败时停止，不发布。不要复用上一次的成功报告。
- 默认从本地 Git 历史导出 `fff693ad85a82273f220458cf0befb6cf5319cd7`，用其自带工具在临时目录构建旧版。需要 Git、tar 和这次提交。只有公开导出或浅克隆时，可为 `distribution-check` 追加 `--legacy-dist 旧版完整发行目录`，使用自行核实的该提交构建物。报告标为 `supplied`，需另记来源。两种方式均会运行旧代码，只能使用可信材料。

复现范围限于相同源码和记录的工具链。平台或压缩库改变时要重新对比。旧构建工具可能因权限掩码生成不同的 wheel。新工具只固定 wheel 构建子进程的掩码，交付文件仍服从调用者的权限设置。遇到差异时保留原始包和摘要，逐项检查内容、权限、构建后端和压缩环境，先查清原因。

## 已有库的升级和回退

1. **停止写入。** 暂停下载、同步、自动收件和媒体服务器写入。用原程序及原配置查询 `status`。在途批次先按[恢复流程](execution.md)用原环境完成或撤销。先处理暂存和日志，不能直接替换执行器或状态。
2. **做完整备份。** 保留原程序、安装包与摘要、配置及相对位置、校正和规则文件、整个客户端状态目录（含 `catalog.sqlite`、证据、缓存、导出、回执）、执行主机上的独立日志和媒体备份。停止所有写入后，用文件系统快照或能保留文件关系的备份工具。检查文件数、内容摘要及可恢复性。私有副本应在库外，恢复演练使用另一份副本，勿直接改备份。
3. **在新环境检查副本。** 使用[快照升级步骤](interfaces.md#从已有版本升级)。保留同一个媒体根和文件身份，配置中的状态路径改为副本，不带入 `preflight.json` 执行授权。只读的 `snapshot` 封装原清单，`report` 读取旧记录。未知版本、摘要损坏或未完成日志应停止。不能手改版本号。保留原证据，用同一对扫描和证据标识执行 `dry-run`，再 `verify --live`。重新核对每项决定和附件。目标相同也可能产生新计划标识。
4. **切换前重新批准。** 原版演练、恢复验证和差异复核均成功后再切换程序和配置。若旧输入无法在新版重放，用原版核对，然后在新的独立状态为已有库[建立基线](usage.md#增量处理)，重新生成预览。任何移动都要重新预检，按新指纹单独授权。
5. **失败时按执行阶段恢复。** 只有预览时隔离失败副本，从备份另行恢复，切回原环境用原配置 `verify --live`。已经开始移动时先用发起该批次的程序和对应执行端日志查 `status`，按记录恢复或按同一批次号 `rollback`，逐项验收后再回退程序。不要用旧数据库覆盖活动日志，也不要在媒体已改变时强行恢复旧预检。若媒体从备份重建，文件身份可能变化，应重新扫描和审批。

### 复验指标

演练仅使用合成媒体，旧版预检后停写备份，测试不支持的目录库版本与受损快照，从备份另行恢复后由旧版现场核实。正常路径检查 7 条历史决定，重新生成预览并拒绝旧指纹，应用 4 个文件、创建 10 个目录。按已验收基线重跑并按批撤销。另一种复跑方式是在仓库根使用已安装上述两个 wheel 的解释器。

```sh
python3 -B -m tests.upgrade_acceptance --old-python "$OLD_PYTHON" --python "$NEW_PYTHON" --out "$NEW_REPORT"
```

`OLD_PYTHON` 和 `NEW_PYTHON` 分别指向两个虚拟环境的 Python 路径，`NEW_REPORT` 是尚不存在的目录。按 [#2](https://github.com/tairan/reelnester/issues/2) 口径，单组 M3 核查 4 个原始文件，M5 核查一次基线重跑的额外移动和建目录，M7 统计 1 次媒体回滚，M8 统计剧集及关联字幕、电影和待审视频共 3 个逻辑对象。预期依次为 0/4、0/1、1/1、3/3。软件和状态恢复另记为 `restored`，不计入媒体回滚。独立的[隔离 SSH 演练](execution.md#在隔离存储上演练)还需 Docker、OpenSSH 和 FFmpeg。
