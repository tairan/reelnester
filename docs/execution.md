# 执行与恢复

`preview`、`dry-run` 和 `verify` 只写本地报告。本页的手动流程中，`apply`、`resume` 和 `rollback` 会改变媒体路径。下面的 `FINGERPRINT` 和 `RUN_ID` 分别代表预检返回的完整指纹和日志返回的批次编号。[自动收件](arrivals.md)有独立的配置、执行授权和恢复日志。

## 环境要求

- 准备一份可恢复的备份。执行期间暂停下载、字幕同步、媒体索引和其他写入。一次仅对一个媒体库和状态目录运行一条命令。
- 本地客户端需要 Python 3.11 以上版本。通过 SSH 执行时，使用同一账号、主机别名和绝对根路径。远端需有 Python 3.8 以上版本和 SQLite。程序通过标准输入发送执行器，元数据令牌保留在客户端。
- 使用支持硬链接、同卷改名、目录同步和文件锁的 POSIX 文件系统。媒体根目录的父目录必须在同一卷且允许新建私有子目录。账号还需能在源目录和目标目录中更名、创建链接。建议在 NAS 上经 SSH 执行。若库本身是挂载点，父目录往往在其他卷上。
- 保持同一份可信私有配置与本地 `state`。保留 `catalog.sqlite`、所有证据、导出和缓存。执行端的日志位于 `~/.local/state/reelnester/` 下按媒体根路径区分的目录，文件名为 `runs.sqlite`。主机和客户端可能是两台机器。

## 核对与执行

```sh
umask 077
mise run preview -- --config ./library.toml
mise run preflight -- --config ./library.toml
```

在 `review.html` 看待核对项和主副版，逐项检查 `changes.json`、`selections.json`、`verification.json`。预检会重放冻结的证据、比较当前人工校正、检查现场清单和目录权限。出现源变化、校正变化、证据缺失、路径冲突、未处理的上次执行或非零投影变更时先处理原因。预检不在媒体卷创建测试文件，实际链接权限在执行阶段验证。

当 `files` 与 `directories` 符合预期时，复制 `preflight.json` 中的 `fingerprint`。该值绑定完整清单、设备、根目录及操作，不是 `plan_id`。预检无移动时直接结束。

```sh
mise run apply -- --config ./library.toml --fingerprint FINGERPRINT
mise run status -- --config ./library.toml
```

执行器独占日志锁，再次核对全树。它先在同卷的 `.reelnester-批次编号` 私有目录为每个待移动文件建立保护链接，再按顺序建目录和移动文件。每步先记意图，隔离源文件并复核身份，排他创建目标链接。移动过程中旧路径可能暂时不可见。已有文件和目录不会被覆盖，已有空目录不会自动删除。硬链接会改变文件的 ctime。

执行器核实整棵树并记录终态后，清理本批次拥有的临时链接。客户端会独立复扫两次，核对路径、inode、大小、纳秒修改时间、NFO 摘要和目录身份。大视频不会逐字节哈希。确认 `execution.json` 中 `ok=true`、`state=applied`、`position=operations` 和 `cleanup_pending=false`，并检查实际主版、字幕和复核区。历史回执在 `execution/RUN_ID/receipt.json`。

## 断开、失败或撤销

先查询 `status`。以执行端日志为准，客户端 `execution.json` 可能停在 `pending`。原命令仍在运行时等待其结束，不要重复发起 `apply`。

| 日志状态 | 下一步 |
| --- | --- |
| `empty` | 没有已登记操作。确认配置、账号和现场后重新预检 |
| `ready`、`running`、`forward` | 检查异常原因，选择继续执行或按同一批次回滚 |
| `applied` | 需要补完清理或独立复扫时使用 `resume`。撤销最近一次应用时使用 `rollback` |
| `checking_reverse`、`undoing`、`reverse`、`returning` | 继续使用 `rollback` |
| `rolled_back` | 原路径已恢复。清理或复扫未完成时再运行同批次的 `rollback` |

继续正向执行或补做验收时运行

```sh
mise run resume -- --config ./library.toml --run-id RUN_ID
```

确认撤销最近批次或继续未完成的回滚时运行

```sh
mise run rollback -- --config ./library.toml --run-id RUN_ID
```

回滚仅处理最新批次。文件被替换、出现新路径、目录已被占用或日志与清单不一致时会停止。不要删除日志、暂存文件或未核实的目录。若中断发生在创建目录和登记 inode 之间，程序会拒绝认领该目录。先核实所有权和内容，将确认未登记的空目录完整移到受保护的库外位置，再重试同一方向。非空暂存区需保留，先检查日志和备份。

## 下一轮增量

保存通过验收的 `baseline_scan`，配置 `baseline_scan = "已验收的完整扫描编号"`。继续使用同一 `state`，移除旧式 `journal`、`archive` 设置，再执行 `preview`。回滚会停用对应基线。未改变的作品根目录会继承已验证的归属。原位待审项继续待审，新增文件按完整索引增量比较。

上轮已移动的文件会令旧 `corrections` 键失效。移除旧 `corrections` 项即可默认继承该基线下路径、指纹仍匹配的待审校正。也可将 `execution/RUN_ID/corrections.json` 复制为新的私有输入，编辑后显式指定。手工提供的文件会完整替换继承内容，空对象 `{}` 会解除所有继承校正。

## 在隔离存储上演练

以下命令在客户端生成合成样本，再通过回环 TCP 和真实 OpenSSH 传到一次性 Linux 容器中演练。需要本机 Docker 的 Unix 套接字、OpenSSH 客户端、ssh-keygen 和项目工具链。首次构建需要获取固定摘要的 Python 镜像与 Debian 的 OpenSSH 包。使用未占用的输出目录。

```sh
mise run doctor
mise exec -- python -B -m tests.nas_acceptance --out build/nas-check
```

脚本在专用匿名卷上创建媒体、同卷暂存区和日志，另挂载 tmpfs 验证跨卷拒绝。服务只发布到本机回环地址，临时账号没有特权。脚本使用临时密钥，固定本轮服务端公钥，不读取个人 SSH 配置或挂载宿主目录。FFmpeg 在客户端生成两版 40 分钟的合成剧集及两份字幕。探测读取与传输样本大小、时间和字节摘要一致的本地副本。服务端另保留主版的一个硬链接。识别只读预置的离线数据。容器、卷、临时密钥和测试镜像标签在结束时清理。

错误指纹、计划被改、同大小同时间换源、目标占位、跨卷暂存、源目录不可写都必须在公开路径变化前被拒绝。下表列出四个独立批次。故障注入只用于此测试进程。

| 批次 | 故障复现与恢复依据 |
| --- | --- |
| control | 正常应用作为对照。复扫、重跑、回滚均执行真实命令对应的函数。 |
| disconnect | 第一份文件提交后暂停，第二个 SSH 会话尝试恢复并命中排他锁。仅终止第一个 SSH 客户端，通过新连接查询同一批次，再放行仍存活的执行器并恢复。 |
| recovery | 隔离源后退出 81。确认源和目标均不可见。恢复时发布目标后、游标提交前退出 82，确认目标身份及日志位置，继续同一批次。 |
| rollback | 第一个逆向文件已恢复但游标尚未提交时退出 83。继续回滚，核对逆向操作位置依次递减至 0。 |

以退出码 0、四组核验成功和生成 `report.json` 为通过条件。检查每个相对路径、inode、文件内容摘要、大小、修改时间、硬链接数和目录身份。重跑必须没有额外移动或建目录，回滚必须撤销基线且不残留暂存。断连后切勿重发 `apply`。

`report.json` 记录脱敏平台、拒绝项、实际中断位置、按顺序读取的事件和 M3–M8 的分子与分母。M8 按两个带附件的逻辑版本计数，四次复跑不扩充样本量。原始 `runs.sqlite` 含完整执行清单，仅供本地核查，不要上传。中途失败可检查已保存的日志。没有报告时不得计为通过。

### 首次实测

macOS 客户端经回环 SSH 操作 Linux 容器中的 Btrfs 专卷。每批 4 次移动、8 个新目录、14 条复扫路径和 54 条日志事件。断线时为 `running/9`，两次恢复故障为 `forward/8`，回滚中断为 `reverse/12`，最终均为 `rolled_back/0`。6 个拒绝项全部通过。M3 为 0/20，M4 为 0/1，M5 为 0/4，M6 为 3/3，M7 为 4/4，M8 为 2/2。此演练独立于常规 CI，未覆盖多主机网络、实体 NAS、SMB、NFS、断电或介质故障。
