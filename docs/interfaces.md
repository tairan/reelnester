# 稳定接口、插件与快照升级

脚本使用 v1 接口读取一次预览、交换建议或核对异地副本。四条命令只读，结果以 UTF-8 JSON 写到标准输出。文件重定向请使用新目录，切勿覆盖输入、原生状态或媒体。

## 读取一份可追溯的报告

以下示例在源码目录或已安装 wheel 的环境运行。用同一个 Python 3.11+ 解释器。除策略回测的媒体准备外，不需要 FFmpeg 或账号。

```sh
umask 077
OUT=$(mktemp -d)
python3 -m reelnester contract > "$OUT/contract.json"
python3 -m reelnester contract --schema report > "$OUT/report.schema.json"
python3 -m reelnester demo --state "$OUT/demo" > "$OUT/run.json"
python3 -m reelnester report --state "$OUT/demo" > "$OUT/decisions.json"
python3 -m reelnester snapshot --input "$OUT/demo/index.json" > "$OUT/inventory.json"
```

打开 `decisions.json`。示例有 7 条记录，含 4 个文件。电影、剧集和字幕有明确去向，另一个视频仍需复核。每项有原始 `source`、类型、状态、`target`、决策类别 `rule`、理由和原始证据。主视频可按 `work`、季集追溯，附件按 `related` 找所属视频，副本按 `winner` 找主版。整盘的 `related` 指回锚点，锚点的 `disc_reason` 说明整盘处置原因。保留项可能没有识别证据。

报告同时记录扫描、证据、计划三个原始标识及识别策略、命名模板、选版或反馈版本。用这些标识在原状态查阅完整细节。报告不能交给 `apply`。

`validation=structure` 表示导出与本地目录库一致，计划通过覆盖、路径、类型和引用存在性校验。`related` 和 `rule` 反映当时的记录。例如，历史计划把字幕关联到另一条确实存在的视频时，报告仍展示原关联。公共图片和 NFO 可以没有唯一主片，`related=null` 本身不能证明附件应当共享。核实匹配结果请用对应版本的 `verify` 重放，现场核对再加 `--live`。

## 分三步接入插件

1. 选择需要核对的作品或文件，导出最少字段的请求。
2. 在自己控制的环境单独运行插件。参考实现是 [example_plugin.py](../reelnester/example_plugin.py)，仅依赖标准库，源码与 wheel 均可运行。
3. 用相同选择再次运行 `plugin`，每个回复文件加一次 `--response`。检查返回码和每个 `results` 项。请求与回复只对本轮选择有效。

### 核对来源与候选作品

```sh
VIDEO=_Incoming/Night.Ferry.S01E01.mkv
python3 -m reelnester plugin metadata --state "$OUT/demo" --source "$VIDEO" > "$OUT/title.json"
python3 -m reelnester.example_plugin "$OUT/title.json" > "$OUT/provider.json"
python3 -m reelnester plugin metadata --state "$OUT/demo" --source "$VIDEO" \
  --response "$OUT/provider.json" > "$OUT/candidates.json"
```

`--source` 可重复。请求含对象编号 `item_id`、类型、片名线索、年份和季集，不含源文件路径。回复的 `payload.candidates` 是候选列表。每项给出 `item_id`、`work`（`movie/ID` 或 `tv/ID`）、`title`、四位字符串 `year` 和可回查的 `source`。这里的作品编号沿用 TMDB，插件自行注明真实资料来源。每个对象与作品组合只能出现一次。

请求的 `year` 只保留四位 ASCII 数字，缺失、冲突或格式异常时发空串。示例中的 `tv/901` 返回 `corroborated`。核对限于已知作品编号、可匹配名称和已有年份。冲突返回 `conflict` 和 `differences`，原预览无身份时为 `unverified`。插件没有提名时保留空数组。即使有冲突，本次处理仍可返回 `ok=true`。此接口不会认证单集或自动更正作品。独立核实后按[使用指南](usage.md)维护带文件指纹的人工校正，再生成预览。

### 按清单核对存储

```sh
python3 -m reelnester plugin storage --snapshot "$OUT/inventory.json" --source "$VIDEO" > "$OUT/stat.json"
python3 -m reelnester.example_plugin "$OUT/stat.json" --root "$OUT/demo/sample-media" > "$OUT/observed.json"
python3 -m reelnester plugin storage --snapshot "$OUT/inventory.json" --source "$VIDEO" \
  --response "$OUT/observed.json" > "$OUT/comparison.json"
```

也可始终用 `--state` 指向已发布预览。请求只给选中普通文件的相对路径和对象编号，不把预期答案给适配器。示例由操作者另行指定只读观察根，只取属性，不跟随相对路径中的符号链接。适配器可从独立存储清单读取相同字段。

`payload.observations` 每个对象最多一行。存在时回传 `item_id`、`state=present`、非负字节数 `size` 和整数纳秒 `mtime_ns`。已确认缺失时只给 `item_id` 和 `state=missing`。无法观察时省略。结果依次区分属性相符 `attributes_match`、不同 `changed`、明确缺失 `missing` 和未观察 `unobserved`。属性相符不能证明内容相同。报告没有删除、挂载或恢复能力。

### 比较选版策略

选择已启用 `best_version=true`、已完成预览且尚未启用批量、策略或反馈修订的状态。需要完整本地查询缓存。下面用文末验收创建的四版合成剧集。

```sh
STATE="$OUT/check/policy-case/state"
python3 -m reelnester plugin policy --state "$STATE" --work tv/901 > "$OUT/works.json"
python3 -m reelnester.example_plugin "$OUT/works.json" > "$OUT/language.json"
python3 -m reelnester plugin policy --state "$STATE" --work tv/901 \
  --response "$OUT/language.json" > "$OUT/trial.json"
```

每个 `--work` 只向插件披露作品键和已确认视频数。回复的 `payload.rules` 遵循[策略 v1](policy.md)，须显式提供模板。作品范围必须去重排序后与选择完全一致，禁止通配符。语言用规范三字码。宿主在内存试算，验证重放和二次投影。结果列出 `blockers`、是否重放和 `changes`。同一路径的决策理由或主版关系也可能改变。示例中 5 项决策变化，3 项改变去向，B 版及字幕成为首选。

先核对结果中 `ok`、规则和范围。仅在成功后把 `results[0].data.toml` 字符串原样保存到新文件，再通过 `policy --config library.toml --rules 新文件` 正式回测。启用需要该命令另行产生的授权指纹。真实移动还需[预检与确认](execution.md)。

## 版本、错误和权限

运行 `contract --schema 名称` 可导出独立的 JSON Schema 2020-12。名称为 `snapshot`、`report`、`request`、`response`、`result`。不带参数的 `contract` 同时输出全部模式、命令和退出码。结构验证之后，宿主还检查版本的实际类型、枚举、唯一性、摘要、角色、内容和授权对象。外部回复限 8 MiB，文件须为非链接的普通 UTF-8 JSON 对象，拒绝重复键、非有限数值和超过 64 层的嵌套。

- 对象声明 `format=reelnester.<名称>` 和整数 `version=1`。不要将布尔值、`1.0` 或包版本当作接口版本。v1 保持这些字段及语义，破坏兼容的变更须使用新版本。先按版本选模式，再处理内容。原命令参数、退出码和已有原生输出保持兼容。内部 SQLite、HTML、诊断文字及 Python 私有函数不属于插件协议。
- 回复的 `role` 和 `request_id` 必须原样带回。另给 `plugin`、`plugin_version` 和该角色唯一允许的 `payload`。`request_id` 与 `snapshot_id` 是对去掉自身标识的完整对象执行 `hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()` 的结果。它们能检测串包，不能证明作者身份或授权移动。状态、角色或范围变化后重新导出。
- 结果按命令行顺序从 1 编号。无效文件、未知版本、请求不符、字段不合法及处理异常分别为 `invalid_response`、`unsupported_version`、`request_mismatch`、`invalid_payload`、`evaluation_failed`。单个回复失败不丢弃其他结果，失败的回复不提供部分数据。

| 退出码 | 脚本应如何处理 |
| --- | --- |
| 0 | 请求、迁移或核对完成。继续检查候选和待复核决定。 |
| 1 | 有 JSON 报告。检查每项结果及存储差异 `differences` 或策略阻断 `blocked`，纠正后重试。 |
| 2 | 参数、原始快照、版本或状态无效，或无法完成读取。检查标准错误，勿沿用旧输出。 |

宿主不导入第三方模块，不运行插件命令，不发起网络、SSH 或现场扫描，不向原状态、缓存、预检或媒体写入数据。它只读显式指定的输入、状态和策略试算所需的本地缓存。插件没有宿主提供的网络或写入权限。外部程序在操作者自己的环境执行，并未受到宿主沙箱限制。请只运行可信代码，为第三方工具单独限制文件、账号和网络权限。

原生快照与迁移封套含绝对根和文件身份，决策报告含相对路径和证据，选中项的片名、作品编号或相对路径也可能敏感。请将全部材料留在受控目录，不要把凭据、全库清单或请求直接发给外部服务。

## 从已有版本升级

1. 先用原版完成或回滚在途执行。保留原程序、状态、日志和同版缓存备份，停止并行写入。在独立副本演练。
2. `snapshot --input 旧状态/index.json` 接受真实的无版本扫描，先校验层级、基线、缺失条目与原始 `scan_id`，再生成带 `snapshot_id` 的新封套。旧格式的字段见快照模式中的 `inventory`。再次读取同一封套内容保持不变。不要拿预测的 `projected/index.json` 代替真实扫描。封套可用于存储对账，不会导入活动数据库、执行日志或授权。
3. `report --state 旧状态` 需要完整的三份原生 JSON（`index`、`evidence`、`plan`）和静止的 `catalog.sqlite`。当前只读目录库支持 `user_version=0`，原生计划和证据为整数 `schema=1`。旧版缺少识别策略标识时输出 `identity_policy=null`。未知版本、未完成日志或摘要不符时停下，用对应版本检查备份，切勿手改版本号。
4. 新版算法可能补充证据描述，即使目标未变也会产生新计划标识。对兼容的历史输入，可在独立状态副本上运行 `dry-run --state 副本 --scan-id 原标识 --evidence-id 原标识`，再 `verify --state 副本`。若仍无法重放，保留旧版核查，在新状态重新 `all`。比较差异，重新审批并预检。不得复制旧预检授权或以迁移文件执行。

## 复跑验收

在仓库根使用项目工具链，需 FFmpeg、ffprobe、可写的本地临时目录和支持硬链接的文件系统。下面的历史兼容检查还需要该提交可用。若只验收当前代码，可省略准备原版和 `--legacy-state`。只传合成示例状态。

```sh
umask 077
OUT=$(mktemp -d)
mkdir "$OUT/old"
git archive fff693ad85a82273f220458cf0befb6cf5319cd7 | tar -x -C "$OUT/old"
(cd "$OUT/old" && python3 -B -m reelnester demo --state "$OUT/old-state")
python3 -B -m tests.contract_acceptance --out "$OUT/check" --legacy-state "$OUT/old-state"
```

`results.json` 记录逐命令返回码分布。合成验收中 M3 为 0/4，M8 为 4/4，M9 为 3/3。逐个核对文件身份、时间和 SHA-256，并验证回滚及原预检。旧版 7 项决定保留。附加 `--python 虚拟环境的解释器路径` 可在隔离导入模式复测已安装的 wheel。该组只验证接口行为，未覆盖真实账号、物理存储系统及外部程序自身的安全性。
