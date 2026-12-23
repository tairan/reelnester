# 执行与恢复

`preview`、`dry-run` 和 `verify` 只写本地报告。仅 `apply`、`resume` 和 `rollback` 会改变媒体路径。下面的 `FINGERPRINT` 和 `RUN_ID` 分别代表预检返回的完整指纹和日志返回的批次编号。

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
