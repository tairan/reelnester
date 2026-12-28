# 使用指南

以下示例从源码目录运行。安装 wheel 后可以把 `python3 -m reelnester` 换成虚拟环境里的 `reelnester`。本地运行使用 Python 3.11 以上版本和 POSIX 文件路径。只在新建的、由本人控制的本地目录中保存状态，一个目录一次运行一条命令。

接入脚本、开发插件或保留旧版快照时，先看[稳定接口与升级](interfaces.md)。`report` 可在断开媒体后读取决定和依据，不替代执行前的现场核对。

## 增量处理

只想核对大库新增、修改、改名或消失时，可先用[独立目录索引](index.md)。整理和执行沿用下方的盘点基线。

对已经整理过的媒体库，先做一次只读盘点。核实根目录、文件数和内容范围后，保留终端返回的完整 `scan_id`。

```sh
umask 077
python3 -m reelnester scan --root ./library --state ./preview
```

等新文件复制完成后，用这次盘点作为对照。将下方的 `SCAN_ID` 替换为保存的值。

```sh
python3 -m reelnester all --root ./library --state ./preview --baseline-scan SCAN_ID
```

| 文件情况 | 处理方式 |
| --- | --- |
| 基线之外新出现的文件、原位替换或可唯一追溯的移动 | 重新提取证据，纳入本轮判断 |
| 未发生变化的常规文件 | 保留原位，参与目录归属、冲突和版本检查 |
| `_Incoming`、`_Review/NeedsIdentification`、`_Review/NeedsIdentification-数字`（如 `NeedsIdentification-2`） | 每轮重新判断，即使文件未变化 |
| `Books`、`X-Art`、其他 `_Review` 分区、系统目录、隐藏路径 | 保留在索引中，排除自动整理 |
| 已消失的路径 | 写入 `index.json` 的 `missing`，不发起删除 |
| 软链接和特殊节点 | 记录节点，扫描不跟随链接 |
| 蓝光、DVD、ISO 及同盘资源 | 按[整盘](#原盘与随盘资源)核对身份和目的地，无法确认时原位复核 |

普通文件按类型、inode、字节数和纳秒修改时间比较。移动推断要求原路径消失，身份在前后各出现一次。目录按类型和 inode 比较。跨设备挂载、换盘或连接别名变更可能使旧基线不可用。先确认挂载正常，再为新来源独立建库。

**预览不会自动成为基线。** 没有实际整理前请继续使用原先审核过的扫描 ID。把预览前的最新扫描直接提升为基线，可能让尚未处理的普通路径被当成未变化。没有提供基线时，首次扫描中的普通文件均按新增处理。

正式应用后请使用 `execution.json` 中已验收的 `baseline_scan`，详见[执行与恢复](execution.md)。

## 分步运行

```sh
python3 -m reelnester scan --root ./library --state ./preview
python3 -m reelnester fetch --state ./preview
python3 -m reelnester dry-run --state ./preview
python3 -m reelnester verify --state ./preview
python3 -m reelnester verify --state ./preview --root ./library --live
```

1. `scan` 递归记录每一层、每个叶子文件、直接位于父目录的文件及 NFO 摘要。快照保存到本地 SQLite。遇到无法访问的目录或嵌套挂载会中止。
2. `fetch` 从指定快照采集证据。默认选最近扫描，可传入 `--scan-id`。本地技术探测使用 `--probe --root ./library`。可在此阶段重新采集人工校正后的证据。
3. `dry-run` 只消费冻结的快照和证据。默认选择最近扫描及其最近一次采集。用 `--evidence-id` 可以回到该证据对应的扫描，同时传入不匹配的 `--scan-id` 会报错。
4. `verify` 对照 SQLite、缓存和各份导出文件，离线重算并模拟新路径。`--live` 额外复扫源目录。`all` 连续执行以上步骤并包含现场复扫。
5. 每个阶段都会把 `verification.json` 置为待校验。中断后可能还留有上次导出的文件。重新运行完整流程或对相应快照重算并校验，确认 ID 一致后再使用。纯离线校验会把 `live` 置空。

## 在线检索

准备自己的 [TMDB API Read Access Token](https://developer.themoviedb.org/docs/authentication-application)。支持从进程环境读取 `TMDB_ACCESS_TOKEN`，或在私有 TOML 中配置 `sops_file`。两者同时存在时使用 SOPS。需要本机可用的 `sops`、解密权限和 YAML 中的 `themoviedb.access_token`。命令行和 TOML 中都不填写明文令牌。

把 [local.toml](../examples/local.toml) 复制为私有的 `library.toml` 并按实际路径调整。

```toml
root = "./library"
state = "./preview"
sops_file = "./secrets.enc.yaml"
web = false
probe = false
```

```sh
python3 -m reelnester all --config ./library.toml --online
```

- `--online` 允许缓存未命中时查询 TMDB，传出清洗后的候选标题、年份、类型或作品与季集标识。不会把媒体内容作为网络请求体。清洗可能残留私人命名，请在开启前核对资料范围。
- `--web` 或 `web = true` 增加公开检索。ASCII 剧名查询 TVmaze，其余查询 Cinemeta。结果只作候选，还需核实 TMDB。没有 `--online` 时仍只读缓存。
- `--probe` 或 `probe = true` 需要 ffprobe，仅读取媒体技术信息。缺失或探测失败的结果为空对象。检查 `streams.json`，空值不提供时长或分辨率证据。
- 可复用的成功结果按请求缓存，不自动过期。需要重新向服务核实时，请保留当前目录，用一个新的独立状态目录从 `scan` 开始。服务不可用与查询无结果分开记录。已冻结的缺失记录要经 `fetch` 重新采集才能改变。
- TOML 中的本地相对路径以配置文件所在目录为起点，命令行相对路径以当前目录为起点。命令行已提供的值优先，未知配置键会报错。

### NAS

参考 [ssh.toml](../examples/ssh.toml)。`host` 是已有 SSH 主机别名，`root` 是远端绝对路径，`state` 始终在本机。应预先用可信的主机指纹建立非交互 SSH 连接，远端需有 Python 3.8 或更高版本，可执行 `python3 -B -`。预览可使用只读账号，实际移动需要相应目录和日志权限。远端无需安装 ReelNester。SSH 盘点和 `--live` 会访问远端，即使没有启用外部检索。

如果同一目录另有本机挂载，可把 `probe_root` 设为挂载路径，并启用 `probe`。跨挂载使用相对路径、大小和 100 纳秒精度的时间比对，无法证明两个不同挂载一定指向相同内容。不要混用不同媒体库。没有本地挂载时关闭 `probe`、`best_version`、`compare_content` 和 [`check_subtitles`](subtitles.md)。

## 核对发行顺序

默认按 TMDB 的季集编号核对。相同的编号在首播版和 DVD 版可能指向不同内容。看见 `DVD.Order`、`Aired.Order` 或 `ABS0123` 等明确顺序时，先查本地发行表。集号后的独立 `DVD` 标签和剧集下单独的 DVD 目录也要核对 DVD 发行表。`DVDRip`、`DVDScr` 表示片源格式，片名中的 DVD 保留原意。普通第 0 季用 `S00E01` 或 `特别篇/01.mkv`。无号特别篇、合并集（如 `S01E01-E02`）保留整个文件复核，不拆分，不按空位补号。

例如合成片源 `_Incoming/Night Ferry/Season 01/Night.Ferry.S01E02.mkv` 的 DVD 第 2 集实际对应 TMDB 第 1 集。在私有配置加入 `orders = "./orders.json"`，将同一发行版的编号对照表写入 UTF-8 JSON 数组。也可以给 `fetch` 或 `all` 加 `--orders ./orders.json`。准备执行时，配置文件要引用同一份内容。

```json
[
  {
    "folder": "_Incoming/Night Ferry",
    "id": 901,
    "order": "dvd",
    "source": "合成示例，DVD 版随盒分集单",
    "episodes": [
      {"from": "S01E02", "season": 1, "episode": 1, "episode_id": 903}
    ]
  }
]
```

- 每个发行版单放一个剧目录。`folder` 精确匹配媒体根下的相对剧目录，不含末级季目录。`id` 为 TMDB 剧集作品编号，`source` 写可复查的出处，表本身留在本机。
- `aired` 和 `dvd` 的 `from` 是片源季集号，`absolute` 用不带前导零的字符串，例如 `"123"` 对应 `ABS0123`。`season`、`episode`、`episode_id` 都是目标 TMDB 分集数据。每个原号、目标季集和目标分集 ID 在一张表内都要唯一。
- 表中作品还需通过实际检索、片名、年份与本地证据核对。分集 NFO 按目标编号核对。目标季表须完整，分集 ID 一致，有实测时长时继续比对。原号缺失、编号冲突或叠加逐文件更正时留待复核。表内目录的待审文件留在原位，避免下次扫描失去发行范围。修改表后重新生成预览。
- 在 `plan.json` 和 `review.html` 核对来源、片名、候选取舍与最终路径。`rejected.json` 保留候选编号和排除原因。IMDb 和 TVDB 只按相同层级比对，作品 NFO 中的 TVDB 依赖 TMDB 详情已返回的外部编号。老缓存若缺该编号，需重新采集。证据展示实际匹配条件，不估算置信概率。
- 检索失败、离线缺缓存与成功返回空结果分开记录。冻结的证据可以离线重放。外部查询未完成时执行预检会拒绝继续。

识别规则版本记在 `evidence.json` 的 `identity_policy`。跨版本复查旧预览时，如证据或决策发生变化，校验和执行预检会拒绝继续。复查历史结果请使用原软件版本。按新规则处理时先保留原始记录和执行日志，再运行 `all` 并重新审核、预检。不要在尚未完成的执行中更换版本。

[发行顺序留出集](benchmark.md#发行顺序留出集)记录误配、复核、未决、网络异常与回归结果。

## 原盘与随盘资源

先确认电影盘使用独立目录，保留原有目录名和文件名。例如下面的两张 DVD 共用一份作品说明。每张盘都保留自己的菜单、视频和空音频目录。

```text
_Incoming/August (2020)/
  movie.nfo
  Disc 1/VIDEO_TS/VIDEO_TS.IFO
  Disc 1/VIDEO_TS/VTS_01_0.IFO
  Disc 1/VIDEO_TS/VTS_01_1.VOB
  Disc 1/AUDIO_TS/
  Disc 2/VIDEO_TS/…
  Disc 2/AUDIO_TS/
```

- 身份取自专属的电影 NFO。核对 `title`、`year` 和唯一的正数 `tmdbid`。片名与年份须符合盘名，且与已有档案及本轮已知作品信息一致。只有盘名时仍需复核。相同作品的连续编号多盘按一套判断。编号缺失、同套混合蓝光与 DVD，或 TMDB、IMDb、TVDB 中任一来源的编号前后冲突时，先原位核对。相邻的其他电影和剧集各自处理。
- 蓝光保留 `BDMV` 下的播放列表、片段和其他结构以及同盘证书。DVD 保留 `VIDEO_TS` 与 `AUDIO_TS`。ISO 整文件处理，使用同名 NFO，例如 `September (2020).iso` 配 `September (2020).nfo`。程序不挂载镜像，不解析菜单或验证能否播放。
- 收件目录中的 ISO 可带走独属的字幕目录。例如 `Subs/September (2020).en.srt` 和 `Subs/September (2020).zh.srt` 都唯一对应 `September (2020).iso` 时，保留 `Subs` 及原文件名。目录混有其他作品、竞争归属或未知成员时，相关盘和字幕留在原位，不接管共享目录。
- 专盘的 `Extras`、`Trailers`、`Samples` 等按角色列出。盘根的同名预告及其字幕、NFO 一起核对，临时下载标记也会阻止整组移动。不要把单个分片的大小或时长当作正片依据。只有所有成员都是新增、修改或已移动文件，且有独立可用的作品目录时才可自动归档。身份未知、结构不全、成员仍在下载、受保护、明确要求保留或目标冲突时，整组留在原位。待审盘不会因为邻片移走而自动放行。核实范围和身份后，将完整原盘单独放入空的收件目录再预览。
- 待复核页按组列一项，搜索成员路径可以找到整组。展开查看各成员及角色。指纹只标识当前入口文件。可在 `index.json`、`plan.json` 逐项核查源文件及去向，`disc_dirs` 记录要复制的同盘目录。执行按文件登记，保留原目录骨架，其他读者在中断时可能看见中间状态。按[执行与恢复](execution.md)继续同一批次或回滚。

在仓库根目录运行 `mise exec -- python -B -m unittest discover -s tests -p 'test_disc*.py'`。样本仅模拟目录、元数据和文件内容，校验同盘路径、身份、冲突拒绝、中断恢复、基线重跑与逆序回滚。另用 `mise exec -- python -B -m tests.disc_matrix` 验证相邻文件调整前后的复核成员。收件目录、复核区和已有基线的普通目录合计 3,822 个去重场景应全部通过，不计入作品准确率。

## 主版本选择

需要复核高分辨率版本是否真的更清晰时，在本地预览中同时开启 `best_version` 与 `compare_content`。再运行 [picture 画质对比](picture.md)，查看正文片段、设备限制和不确定性。画质建议不会改写原计划。

若想优先选择特定音轨、较小文件、兼容编码或完整原盘，先在配置里启用 `best_version`，再[对当前和历史快照回测偏好](policy.md)。可将命名模板限定到指定的整部电影或剧集。

在本地配置中设 `best_version = true`，或在采集时使用 `--best-version` 并在正式配置中保留该设置。该模式会自动开启技术探测。使用 `mise install` 提供的 ffprobe 和 FFmpeg，SSH 场景需配置 `probe_root`。

- 先确认 TMDB 作品、季集和剪辑版，再比较同一组。导演剪辑、院线、加长版分开保留。无法可靠区分剪辑、目标占用或已有版本带有不确定归属的附件时，先复核。
- 在选优模式中，零字节视频、带 `.partial`、`.incomplete`、`.truncated`、`.downloading`、`.下载中` 或 `.未完成` 等结尾标记（如 `a.partial.mkv` 或 `a.mkv.partial`）的视频，以及有 `.aria2`、`.!qB`、`.part`、`.crdownload` 或 `.xltd` 下载标记的文件暂留原位。同名附件一并保留。下载完成后重新扫描。无标记不代表文件完整，勿在下载期间应用计划。
- 时长差通常不得超过 30 秒和短版时长 1% 中的较大值。只对两份已确认的同一集、差值同时在 120 秒和 4% 以内的情况，额外核对三段音频。三段相关系数至少为 0.85，时间偏差须稳定并与片头或片尾差异相符。音频片段仅存于内存。
- 依次比较实测像素数、动态范围、位深、同编码视频码率、无损音轨、最大声道数、音轨数、内封字幕数和同编码总码率。完整性和时长检查覆盖所有版本。每轮只比较尚未淘汰的版本，已淘汰的异编码副本不影响后续码率比较。每份视频都需要有效的尺寸、时长、编码、正片音轨和字幕清单（允许空清单）。缺少动态范围、位深或可比码率时跳过对应指标，不给未知项打低分。各项实测完全相同且有总码率时，优先现存主版，再按路径长度和字典序稳定选择。技术指标无法保证主观画质或完整性。
- 主版进入媒体库，副本保存在 `_Review/Duplicates`。独属附件跟随对应版本，无法唯一归属的附件另行复核。同一来源再次出现会使用空闲的副本名。若已确认归属的附件因目标占用或重名无法随迁，整组取消选版，已有版本保持原位。历史自定义版名如与技术词完全相同，须核对旧命名的含义。

## 比对文件与剪辑

已选定主版且另一份 MKV 有需要的配音或字幕时，参阅[合并轨道](remux.md)。该命令会进一步核实五段偏移、完整时间轴和章节。只有确认独立指纹后才生成副本。

在配置中启用 `compare_content = true`，或仅在 `fetch`、`all` 时添加 `--compare-content`。媒体根目录必须可用，SSH 盘点需另配 `probe_root`。本功能默认关闭。它不启用技术选优，也不改变识别、主版、附件或目录计划。使用新证据后要重新预检。

```sh
mise exec -- python -m reelnester all --config ./library.toml --compare-content
```

展开 `review.html` 的「内容比对」查看两条路径及证据。`plan.json` 的 `content.pairs` 分别给出文件关系 `file`、内容判断 `verdict` 和剪辑标签冲突 `cut_conflict`。`evidence.json` 的 `content` 保存采集结果，和计划一起纳入指纹。原始音画片段只在内存中处理。报告、摘要和路径请保留在本地。

- 每对至少有一个当前候选视频。优先查找同 inode、同作品与季集、文件名线索相同或大小相同的组合，跳过受保护区域、原盘、样片和未完成下载。每轮最多 64 对，超限会显示「其余未测」。改名后同时改变大小且没有共同线索的文件可能无法入选。
- 原生卷核对设备和 inode。独立文件同长且非空才完整读取并计算 SHA-256，同一个文件每轮至多计算一次。大小不同或完整摘要不同，才进入音画抽样。挂载端同摘要只证明本机所读内容，无法证明远端文件身份。读取失败或身份变化时请重新扫描。
- 音画比较使用第一条音轨和第一条非封面视频流，在短版的开头、中部和结尾选取 5 个窗口，每窗 1.8–6 秒。用音频包络定位，再按相同偏移比较灰度画面。偏移为 B 的时间减去 A 的时间，正值表示同一段在 B 出现得更晚。稳定偏移的容差为 0.25 秒。音频相关值至少 0.85、画面至少 0.90 才算命中，相关值不是概率。窗口间仍可能有未发现的差异。
- 转码或重封装候选仍需人工确认。分别留意片头变化、偏移跳变、局部重复和疑似缺尾。若文件不足 10 秒、时长差超过 120 秒、工具不可用、信息过少或两路证据不一致，结论可能不确定。即使字节相同也要核对相互冲突的剪辑标签。选优并列说明只针对技术指标。

用 `mise exec -- python -m unittest tests.test_content tests.test_filematch tests.test_avmatch tests.test_content_media` 复跑。真实音画用例需要 FFmpeg 和 ffprobe，缺少时会跳过。冻结后用 `dry-run` 和不带 `--live` 的 `verify` 可以在媒体离线时重放。

## 读懂输出

| 文件 | 目的 |
| --- | --- |
| `review.html` | 直接用浏览器打开。按类型、原因和路径过滤，展开详情，查看证据并复制指纹 |
| `index.json`、`catalog.sqlite` | 原始节点、差异记录、历史扫描、检索证据和逐文件决策 |
| `evidence.json`、`streams.json` | 采集结果、外部查询及错误、技术探测摘要 |
| `plan.json` | 每个源节点的唯一目标、决策、理由及所需目录。`empty_dirs` 只供参考 |
| `selections.json` | 分组键是主版源路径，`primary_target` 是实际主版去向，另含成员、已入库成员、剪辑及选择依据 |
| `changes.json` | 所有源路径和目标不同的文件，含拟转入复核区的文件 |
| `review.json`、`rejected.json` | 待核对指纹、核对方法、可能关联的视频及未采用的候选理由 |
| `verification.json`、`repeat/`、`projected/` | 校验结果、重放和虚拟整理后的下一轮预览 |

`review` 与路径发生变化可以同时成立。未识别的普通文件拟转入 `_Review/NeedsIdentification`，按原始层级区分来源。在复核区、原盘内部、后缀无法安全保留或复核区被文件占用时会保留原位。附件的 `possible_video_targets` 是核对提示，不等同于已绑定。

- 文件名与目录的季号冲突时，检查两者对应的分集表。即使文件名里的季尚无已登记集数，复核清单仍会列出可查到的目录季分集。单集时长相近或主库恰好缺一集都不足以自动改号。
- 实测时长和 TMDB 片长均可用时，即使已指定作品编号和季集号，也要核对时长。剧集允许的差值取 4 分钟与参考片长 12% 中的较大值，电影取 6 分钟与 8% 中的较大值。以整秒比较，恰好达到上限仍可通过。另行指定电影剪辑版时，实测时长与该版参考片长的差值须在 2 分钟以内。
- 复核时留意发行顺序、片头回顾和片尾预告。缺少年份的电影可以显示片名匹配的候选，不能据此确认具体版本。人工校正了作品类型但仍未通过核验时，清单按校正后的类型给出核对提示。
- 使用正式执行产生的基线时，附件和整组候选视频均在上次计划的位置且身份未变，清单才会沿用上次的同目录提示。因复核区被占用而留在原位的附件也适用。更换文件后应重新核对。历史提示不参与移动决策。
- 已在 `_Review/Duplicates` 的文件默认保留，本轮不会逐个核验主版。清理前请核对原执行批次的 `selections.json`、主版落点和文件内容。尤其要检查早于本项目整理的文件，目录名本身无法证明已有主版。

一份可复核的清单应满足 `ok=true`、`replayed=true`、`projected_moves=0`、`review_retained=true`。核对 `plan_id`，同时查看首轮的 `unavailable`、模拟后复算的 `projected_unavailable` 和现场比对 `live`。现场有路径变化时请待复制结束后重跑。单纯目录时间或大小变化单独记录。退出码 `0` 表示命令完成，`1` 表示校验条件未满足，`2` 表示参数、输入、存储或一致性检查报错。校验通过仍可能有待复核条目或不可用的查询。

## 人工复核

要按作品比较版本、整组暂缓或撤销本次决定，请用[批量复核](batch-review.md)。片名线索不足时，可从选定视频的[画面、字幕或语音](clues.md)中查找候选。独立核实后，再按下文维护校正记录。

必要时在私有配置中增加 `aliases = "./aliases.json"` 或 `corrections = "./corrections.json"`。两份文件均为 UTF-8 JSON 对象。别名键应使用实际提取出的候选名称，值提供经核实的作品名、可选年份及出处。以下均为合成数据。

```json
{
  "夜渡": {"title": "Night Ferry", "year": "2019", "source": "演示发行目录第 7 页"}
}
```

逐文件更正使用原始相对路径。把示例指纹替换为该条 `review.json` 的 `fingerprint`，填写独立核实的 TMDB 编号和依据。

```json
{
  "_Incoming/夜渡/01.mkv": {
    "fingerprint": "COPY_FROM_THIS_SCAN",
    "kind": "tv", "id": 901, "season": 1, "episode": 1,
    "source": "对照演示发行目录与片头编号"
  },
  "_Incoming/Unknown.mp4": {
    "fingerprint": "COPY_FROM_THIS_SCAN",
    "hold": true,
    "source": "两个剪辑版仍待区分"
  }
}
```

电影使用 `kind = movie`，不填写季集。需确认特定剪辑版时同时填写 `edition` 和正整数 `minutes`，程序要求实测时长可以佐证。剧集可用第 0 季表示特别篇，集号必须为正数。`hold` 只与指纹和依据一起使用。

更正只能用于参与识别的视频。指纹绑定当时的文件元数据，文件替换、改名或离开原目录后可能失效。逐项检查过期说明，重新确认或移出该记录，再运行 `fetch`、`dry-run`、`verify`。人工指定会改变候选范围，提供的来源文本由人审核，程序不会自动判断链接是否可信。

同一发行目录有至少两集经过核实的相同别名时，可[提取并回测剧集别名](feedback.md)。先独立标注其他集及反例，再复核所有变化并决定是否启用。规则只对当前预览有效。
