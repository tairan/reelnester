# 对比选版和命名规则

先在私有的 `library.toml` 中设置 `best_version = true`，配置媒体根、状态目录和所需基线。装好 FFmpeg 和 ffprobe 后生成完整预览。复制 [rules.toml](../examples/rules.toml) 到私有目录，填写作品范围和偏好。下方使用已安装的命令，在源码目录可将 `reelnester` 换成 `mise exec -- python -m reelnester`。

```sh
reelnester all --config library.toml
reelnester policy --config library.toml --rules rules.toml
```

已有完整预览时直接跑第二条。配置须与预览时一致，包括探测、增量基线、命名和选版开关。对 SSH 来源，所有 `policy` 命令均须另加 `--allow-ssh`，用于只读盘点。当前配置的本地镜像应与远端同步。

## 选定规则

```toml
schema = 1
version = "1.0"
scope = ["tv/901", "movie/902"]
preference = "language"
languages = ["zho", "eng"]
template = "inherit"
```

- `version` 是自己的规则版本，1–48 个字符，须以字母或数字开头，另可用 `._+-`。调整偏好后建议递增。程序同时核对实际规则内容。
- `scope` 填 TMDB 电影或剧集编号，整部作品及关联附件一起处理。选择全部用 `["*"]`。不能选目录、单集或单个版本。
- `template` 省略或填 `inherit` 沿用原计划，`default` 用基础命名，四个[播放器模板](players.md)为 `plex-v1`、`jellyfin-v1`、`emby-v1`、`kodi-v1`。只允许受支持的模板。已确认的库目录沿用原名，整盘保留播放结构。
- 一份规则只选择一种偏好。仅 `language` 要求填写 `languages`，其他偏好须去掉该字段。

| 偏好 | 同一作品、季集、剪辑的比较方法 |
| --- | --- |
| `picture` | 按[原选版顺序](usage.md#主版本选择)比较像素、动态范围、位深、可比视频码率、无损音轨、声道、音轨数、内封字幕数和可比总码率。 |
| `language` | 逐个查找首选的正片音轨语言。文件名和字幕不参与。未知标签可能改变优胜者时跳过这项比较。 |
| `space` | 优先选择快照中占用字节较少的主文件。副本仍会保留，不会释放存储空间。 |
| `compatibility` | 优先 H.264、8 bit SDR、不超过 1920×1080 且有 AAC 双声道的版本。此组合只表示解码偏好，设备直放仍需实测。 |
| `original` | 同一电影的唯一已核完整盘与新散片争用同一尚未建立的作品目录时，优先整盘。已有空目录也会阻断。散片和绑定附件在原位复核，不判定二者为相同剪辑。独立视频之间仍按画质排序。 |

所有视频先通过作品身份、剪辑、探测完整性与时长检查。基准排序拒绝的组不会因偏好获准。偏好并列时只在并列成员中比较画质；偏好缺测时回退画质。完整指标相同才沿用在库版、较短路径和字典序的并列规则。[原盘](usage.md#原盘与随盘资源)需要同盘证据及完整性校验，不能从 REMUX 标签推断。涉及在库版、已有占用或无法独占时不强行改选。执行后用回执基线重扫，身份未变的散片及附件保持暂缓。

语言使用 `zho eng jpn kor fra deu spa ita rus por ara nld tha vie hin tur swe pol cmn yue`。支持 `zh`、`chi` 等别名，见[语言列表](../reelnester/policy_rules.py)。普通话 `cmn` 和粤语 `yue` 分别匹配。

## 核对历史和独立标注

保存每次完整预览返回的 `plan_id`。同一状态目录中，可用一个或多个 `--history` 指定旧计划，以各自的原始证据分别重算。历史来源不会重新扫描。比较使用冻结的探测、识别证据和本地元数据缓存，需保留原缓存。已有[批量复核](batch-review.md)决定时，先明确撤回决定，历史对照则选复核前的计划。

```sh
reelnester policy --config library.toml --rules rules.toml --history "$OLD_PLAN" --truth truth.json
```

两个可选参数可分别省略。`truth.json` 中的键替换为完整计划标识和该次盘点的原始相对路径。请用独立核对的样本，避免从候选输出复制答案。

```json
{
  "schema": 1,
  "plans": {
    "PLAN_ID": {
      "_Incoming/Night.Ferry.S01E01.mkv": {"work": "tv/901", "season": 1, "episode": 1, "edition": "", "primary": true},
      "_Incoming/Night.Ferry.S01E01.en.srt": {"related": "_Incoming/Night.Ferry.S01E01.mkv"},
      "_Incoming/Undecided.mkv": {"status": "review"}
    }
  }
}
```

每项选一种约束。核对作品时填写作品、季、集和剪辑，电影季集填 `null`，无剪辑标记填空字符串。只有明确要求保持指定主版或副本时才加 `primary`。附件可指定原视频路径。处置可指定 `review`、`keep`、`move` 或 `duplicate`。

## 启用与回退

1. 打开返回的 `page`，查看当前和每个历史快照里的原计划、候选、主版、去向、理由和阻断项。`report` 是同一回测的 JSON。两者位于状态目录的 `policy` 下，含私有路径。回测不改活动计划、媒体或执行授权。
2. 任一快照出现目标冲突、越界、身份或附件归属错误、违背标注、离线重放差异、证据不可用、复核项遗漏或额外移动都会阻断。五种偏好都检查范围内已确认的目标，例如两版影片各带一张同名作品海报、季附件目标已存在、原盘无法独占作品目录。普通未关联附件仍待复核。没有独立标注时只能检查这些结构性约束，无法据此证明识别正确。退出 1 时先处理报告中的阻断项，退出 2 时检查配置、授权、最新预览、标识和证据。
3. 全部通过后，保留原命令和全部参数，追加 `--enable` 和回测返回的完整 `fingerprint`。启用时重新比对 JSON 和页面。缺失或内容变化时，请重新回测和核对。只切换当前预览。若要撤回，使用切换后返回的 `plan_id`。示例沿用前一条带历史和标注的命令。

```sh
reelnester policy --config library.toml --rules rules.toml --history "$OLD_PLAN" --truth truth.json --enable "$FINGERPRINT"
reelnester verify --config library.toml --live
# 若要恢复切换前的预览
reelnester policy --config library.toml --revert "$ACTIVE_PLAN"
```

启用和回退都会废止旧预检。策略只绑定本轮冻结的预览，后续修改规则文件不会改写已启用的计划。切换偏好前请回退；重新运行 `all` 会按库配置生成新预览。执行文件移动仍需[预检与确认](execution.md)。已移动的文件须用执行记录回滚，策略回退不能代替文件回滚。

## 离线演练

准备 Python、支持 libx264、AAC、FFV1 和 FLAC 的 FFmpeg 及 ffprobe。在源码目录使用一个新目录或空目录。

```sh
mise exec -- python -B -m tests.policy_acceptance --out build/policy-check
```

演练生成合成素材、历史快照和独立标注。查看 `results.md` 和 `results.json`，预期五项回测均可重放，投影无额外操作，四类错误均被拒绝。每轮都在样本目录实际应用、回滚并恢复原计划。整盘样例仅模拟目录与归属，不验证真实播放。
