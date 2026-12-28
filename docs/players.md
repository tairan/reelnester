# 播放器命名与验收后刷新

已整理的库先备份并保留原基线。新归档从下表选一个预设，加到私有 `library.toml` 或[收件配置](arrivals.md)。省略 `naming` 保留原规则。命名和通知各自独立，选择预设不会联网。

```toml
naming = "jellyfin-v1"
best_version = true
```

先运行 `mise run preview -- --config ./library.toml`，检查 `review.html` 和 `changes.json`。模板写入证据与计划，离线重放沿用原值。改模板后须重新生成预览并预检，未完成的收件任务用原设置恢复。已确认的作品目录沿用原名，程序不会因为选择新模板而迁移存量媒体。

## 适配矩阵

下表用 `M` 表示包含年份和编号的完整电影目录名，`S` 表示同格式的剧名目录，编号均为虚构的 TMDB 示例。普通电影放在 `Movies/M/M.mkv`。剧集放在 `TV Shows/S/Season 01/Night Ferry (2019) - S01E01.mkv`，剧名目录包含剧的编号，分集文件不追加剧的编号。编号特别篇用 `Season 00` 和 `S00E01`。未能确认集序时留待复核。原有 `Anime & Variety` 分类可保留，请为其单独核对扫描类型。

| 预设 | M 与 S 的编号写法 | 电影剪辑与实测画质示例 | 剧集、字幕和限制 |
| --- | --- | --- | --- |
| `plex-v1` | `Blue Observatory (2020) {tmdb-902}` | `M {edition-Extended} [1080p].mkv` | [电影剪辑](https://support.plex.tv/articles/naming-and-organizing-your-movie-media-files/)需要 Plex Pass，剪辑名限 32 字符。[剧集](https://support.plex.tv/articles/naming-and-organizing-your-tv-show-files/)可带 `[1080p]`。多剪辑附专属花絮时应另行分目录 |
| `jellyfin-v1` | `Blue Observatory (2020) [tmdbid-902]` | `M - 1080p Extended.mkv` | [电影](https://jellyfin.org/docs/general/server/media/movies/)用完整目录名前缀。[剧集](https://jellyfin.org/docs/general/server/media/shows/)用标准季集号，版本后缀如 ` - 1080p`。[字幕标记](https://jellyfin.org/docs/general/server/media/external-files/)和实际路径见下方实测 |
| `emby-v1` | `Blue Observatory (2020) [tmdbid=902]` | `M - 1080p Extended.mkv` | [电影](https://emby.media/support/articles/Movie-Naming.html)同目录、相同前缀，最多列出 8 个版本。不同剪辑可能共享元数据。[剧集](https://emby.media/support/articles/TV-Naming.html)使用季集号和 ` - 1080p` 等标签 |
| `kodi-v1` | `Blue Observatory (2020) {tmdb=902}` | `M [1080p Extended].mkv` | [电影编号](https://kodi.wiki/view/Naming_video_files/Movies)依赖 v21 以上及匹配的刮削器。[版本管理](https://kodi.wiki/view/Video_versions)可能需要手工指定主版。[剧集](https://kodi.wiki/view/Naming_video_files/Episodes)的特别篇编号需与刮削器一致 |

无画质或剪辑标签时省略对应部分。启用 `best_version` 后同一剪辑只选一份主版，其余移到 `_Review/Duplicates`。不同剪辑分别保留。无法辨认既有剪辑、冲突或截断会失真时先复核。字幕跟随对应文件的完整主干，如 `M - Extended.fr.forced.srt`。多版本间没有唯一依据的字幕需人工确认。保留原语言与标记的拼写，各端不一定理解所有标记。

**升级前后**，片名、剧名或集名本身包含 `Uncut`、`Final Cut` 等词时请复查旧批次的 `selections.json`。新规则会排除已核实的完整标题，标题外的剪辑标记仍有效。旧预览若因这一修正无法重放，用原始证据重新运行 `dry-run` 并核对新结果，再预检。已执行批次按原日志恢复或回滚，不自动搬回既有副本。

| 对象 | Plex | Jellyfin | Emby | Kodi |
| --- | --- | --- | --- | --- |
| 合集 | 核对[库中的合集](https://support.plex.tv/articles/201273953-collections/) | 核对[本地 NFO](https://jellyfin.org/docs/general/server/metadata/nfo/)及服务端合集 | 依[合集设置](https://emby.media/support/articles/Collections.html)核对成员 | 依[电影集管理](https://kodi.wiki/view/Movie_sets)核对成员 |
| 原盘 | [不支持直接播放 ISO、BDMV、VIDEO_TS](https://support.plex.tv/articles/201426506-why-are-iso-video-ts-and-other-disk-image-formats-not-supported/) | 支持电影盘目录，ISO 不保证 | 可保留盘目录，客户端播放另验 | 保留盘结构，客户端与菜单能力另验 |
| 花絮 | [按类别分目录](https://support.plex.tv/articles/local-files-for-trailers-and-extras/)，如 `Trailers` | 可识别 `Extras` 等类别 | `Extras` 下避免嵌套 | [核对 Extras 的扫描设置](https://kodi.wiki/view/Video_extras)，防止当成正片 |

[元数据导出](metadata.md)生成独立的 `Collections/…/set.nfo`、成员编号及海报。四个预设都不自动创建服务端合集。[原盘](usage.md#原盘与随盘资源)按整组保留 `Movies/作品 (年份)/BDMV/…`、相邻 `Extras/…`、`Trailers/…` 等原相对路径。无归属的独立花絮留待复核。保留结构只证明资源未被拆散。

## 按收件任务刷新

1. 完成[本地收件](arrivals.md)。保持目标库的其他写入和实时扫描关闭。同一个库共用一份队列。副本默认权限为 `0600`，不同账号请在收件前[设置专用读取组](arrivals.md#不同账号读取副本)。不要在验收后直接改权限或内容，否则文件身份检查会阻止刷新。
2. 复制 [servers.toml](../examples/servers.toml) 到可信的私有目录，仅留下需要通知的服务。使用不含路径、参数和凭据的 HTTPS 地址，HTTP 仅允许回环 IP。只填写环境变量名，按需注入对应服务的令牌或密码。不要从收件人提供的文件加载配置。
3. 在服务端核对分区与根目录。只包含已验收的业务库，排除收件区、复核区和状态目录。Plex 指定 `section`，其他三端请求扫描全部视频源或媒体库。不要把整个目标父目录或尚有其他写入的库加入扫描。程序无法验证服务端挂载映射。
4. 从 `--status` 选择 `phase=done` 的完整任务号。先预览状态，再显式发送。省略 `--server` 会选中配置里的全部服务。

```sh
mise run arrivals -- --config ./intake.toml --policy ./arrivals.toml --status
# JOB_ID 为上述 64 位任务号，library 是示例中的 Jellyfin 名称
mise run refresh -- --config ./intake.toml --policy ./arrivals.toml --servers ./servers.toml --job-id "$JOB_ID" --server library
mise run refresh -- --config ./intake.toml --policy ./arrivals.toml --servers ./servers.toml --job-id "$JOB_ID" --server library --send
```

| 状态 | 下一步 |
| --- | --- |
| `pending` | 首次通知用 `--send` |
| `accepted` | 已收到预期响应，重跑跳过。在播放器核对扫描进度、作品、版本和字幕，扫描结束后才恢复写入 |
| `failed` | 查凭据和接口拒绝原因，修复后对该服务把 `--send` 改为 `--retry` |
| `unknown` | 超时、连接中断、响应异常或进程退出。先核对服务日志，确需再发时用 `--retry`，服务可能收到两次请求 |

预览不读取令牌或发出请求。持有收件排他锁时校验任务、根身份和同队列未完成任务。每次实际发送或重试前，整组比对 SHA-256、文件身份及时间，保留源也重读。连续通知多个服务时在下一次请求前重核身份、可读性和时间。扫描在服务端异步进行，命令退出时锁已释放。

`queue.sqlite` 内单独记录任务、目标摘要、状态和尝试次数，`attempted` 包含因缺凭据未发包的尝试。改标签或轮换凭据不会重复成功请求。换协议、地址或分区需重新预览和发送。退出 0 表示预览完成或选中服务均已受理，1 表示仍有未受理项，2 表示参数、文件、队列或锁检查失败。刷新不调用传输、应用、回滚或清库。手动 `apply`、原盘和独立元数据交付请在各自验收后从播放器发起扫描。

四端均只发送一次固定的 POST，不转发至代理或重定向目标。[Plex](https://developer.plex.tv/pms/) 请求 `/library/sections/{sectionId}/refresh`，[Jellyfin](https://github.com/jellyfin/jellyfin/blob/master/Jellyfin.Api/Controllers/LibraryController.cs) 请求 `/Library/Refresh`，[Emby](https://dev.emby.media/reference/RestAPI/LibraryService/postLibraryRefresh.html) 请求 `/emby/Library/Refresh`，[Kodi](https://kodi.wiki/view/JSON-RPC_API/v13.2000.0#VideoLibrary.Scan) 通过 `/jsonrpc` 请求 `VideoLibrary.Scan`。

Emby 接受空响应的 [200](https://dev.emby.media/reference/RestAPI/LibraryService/postLibraryRefresh.html) 或 [204](https://emby.media/community/topic/83613-swagger-address-issues-with-reverse-proxy/)。两种回执均会阻止重复扫描。若旧版留下 `unknown`，重试前先查看服务日志。

## 复跑与覆盖边界

源码或导出源码中安装 Python 3.11 以上、FFmpeg 和 ffprobe。在可加锁的本地临时卷运行，正常情况均退出 0。无需 TMDB 或服务端账号。

```sh
mise exec -- python -B -m unittest tests.test_naming tests.test_player_compatibility tests.test_refresh tests.test_server_protocol
mise exec -- python -B -m tests.player_acceptance
```

`player-1` 用 FFmpeg 合成色块和静音。四个预设分别执行预览、证据重放、预检、真实移动、核验、带基线重跑，用事先给定的路径和编号核对，不向媒体服务器发请求。每端相同的 4 个逻辑对象为电影的院线版和加长版、特别篇 S00E01、正片 S01E01，另有 5 份外部字幕，共 9 个文件。每端 M1、M2 均为 4/4（95% Wilson 区间 51.01%–100%），M5 为 0/1，M9 为 4/4。重复这批样本不能扩大独立片目数量。这些指标只衡量归档。

- **模拟识别与接口**。报告的 `simulated` 由独立读取器只看落盘后的文件名生成。按四端约定提取电影、版本、季集、语言与强制字幕归属，故意把法文字幕换到院线版会失败。四端通过回环 HTTP 校验方法、路由、认证头和响应。双服务一成一败，重试只多发一次，收件、目标文件与任务记录均未改。测试还覆盖拒绝重定向、中途断连、错根、未完成的另一组、校验失败及重试前文件变化。模拟结果无法证明服务端入库。
- **原盘、花絮与合集**。四个预设对同一 BDMV 合成清单、预告和花絮逐件检查了相对路径和投影。合集另按[元数据样例](metadata.md)验证导出。各端的合集创建、原盘播放、菜单及花絮展示均未实测。
- **Plex 与 Emby**。已测文件名、对应字幕和模拟刷新。真实服务识别、实际播放及客户端切换未测。

### Jellyfin 真实入库

另需通过本机 Unix 套接字连接的 Linux Docker 引擎。缺失时会匿名拉取按摘要固定的 [Jellyfin 官方镜像](https://jellyfin.org/docs/general/installation/container/)及 Python 镜像。临时容器无外网、无宿主机挂载、无对外端口，使用一次性账户。测试只复制上述合成样本，结束后移除容器。

```sh
mise exec -- python -B -m tests.jellyfin_acceptance
mise exec -- python -B -m tests.jellyfin_acceptance --with-nfo
```

在 Docker 的 Linux arm64 容器中使用 Jellyfin 12.4.0。等[初始化扫描](https://github.com/jellyfin/jellyfin/blob/v12.4/Emby.Server.Implementations/Library/LibraryManager.cs#L292-L302)完成后才注册电影、剧集库，关闭实时扫描和外部元数据获取。两次均从空库开始（`before_refresh=0`），生产适配器均收到 204，等新的扫描记录变为 `Completed` 后再读取入库结果，`ok=true`。

电影 TMDB 902 合并为 1 项、2 个版本，剧集 TMDB 901 有 2 季、各 1 集。4 份英文字幕各随对应视频，法文强制字幕只归加长版。纯文件名时电影显示为 `Blue Observatory (2020) [tmdbid-902]`。第二次只增加生成的 `movie.nfo`，电影显示为 `Blue Observatory`，年份、编号、版本和字幕不变。未测真实媒体、在线刮削、播放器界面和播放质量。

### Kodi 真实扫描与字幕轨道

以下步骤在 Debian 12、Kodi 20.1、Xvfb 和全新离线配置下实测。先生成样本，测试目录必须尚未使用。仅在隔离的 Kodi 实例中添加合成目录。

```sh
mise exec -- python -B - <<'PY'
from pathlib import Path
from tests.player_acceptance import stage

root = stage(Path("build/kodi-check"), "kodi-v1")
for path in root.rglob("*.mkv"):
    if "Movies" in path.parts:
        data = "<movie><title>Blue Observatory</title><year>2020</year></movie>"
    else:
        season, title = (0, "Pier") if "S00E01" in path.name else (1, "Crossing")
        data = (f"<episodedetails><title>{title}</title><season>{season}</season>"
                "<episode>1</episode></episodedetails>")
        (path.parent.parent / "tvshow.nfo").write_text(
            "<tvshow><title>Night Ferry</title><year>2019</year></tvshow>")
    path.with_suffix(".nfo").write_text(data)
PY
```

1. 把 `build/kodi-check/library` 下的 `Movies` 和 `TV Shows` 分别设为电影库和剧集库，选择 `Local information only`。电影启用递归扫描，关闭按文件夹名识别。先拒绝立即扫描，确认三类记录均为零。
2. 用 Kodi 本机 TCP JSON-RPC 的 `VideoLibrary.Scan`（`showdialogs=false`）请求扫描，返回 `OK`。结束后查询 `VideoLibrary.GetMovies`、`VideoLibrary.GetTVShows` 和 `VideoLibrary.GetEpisodes`。实测 2 条独立电影记录，列表中两条均为同名同年份，可按文件路径区分。剧集 1 部、2 集，分别是 S00E01 和 S01E01。
3. 对 4 条视频记录分别用 `Player.Open`、`Player.GetProperties` 的 `subtitles` 字段和 `Player.Stop` 核查。实测每条均有英语外挂，加长版另有法语强制外挂，共 5 条。
4. 对照组在另一空库中只给分集 NFO 写标题，结果为 1 部剧、0 集。成功组有明确的季集字段，不能单凭它认定文件名可独立识别。该隔离实例未启动 Web 服务，应用到 Kodi 的 HTTP 刷新仅测回环接口。未测 v21 以上自动版本分组、在线编号刮削和字幕实际显示。
