# 离线预览和导出 NFO、海报

用已有目录与核实过的 TMDB 编号给作品补资料。只读取本地媒体库，结果放在独立状态目录。普通 `all`、`apply` 和 `rollback` 不会执行这项操作。开始前按 [安装说明](../README.md) 准备 Python 和 FFmpeg。有 JPEG 时须能运行 FFmpeg。

## 用合成样例跑一遍

在源码根下选一个不存在的输出目录。

```bash
mise exec -- python -B -m tests.metadata_acceptance --out build/metadata-example
mise exec -- python -B -m unittest discover -s tests -p 'test_metadata*.py'
```

样例在断网下调用实际 CLI，生成 7 个目录。电影、整剧、特别篇、第 1 季和合集各补 1 份 NFO 与 1 张海报。第 6 个目录保留手工标题、锁空的简介、扩展节点与自选图片，仅提供 1 份 NFO 合并候选。第 7 个目录编号冲突，整项暂停。程序检查原库未改、同一交付重跑零重写、全新状态目录导入后 13 份交付文件字节一致。查看输出 `preview` 指向的离线 HTML。

## 选择目标与语言

用 [本机配置](../examples/local.toml) 中的 `root`、`state`。在状态输出目录之外保存自己的 `targets.json`。清单是操作者确认的映射，程序不会凭目录名猜测作品。编号与标题均为虚构示例，仅用于离线演练。

```json
{
  "version": 1,
  "languages": ["zh-CN", "en-US"],
  "items": [
    {"kind":"movie", "id":301, "directory":"Movies/Clay Shore (2020)", "locked":["plot"]},
    {"kind":"tvshow", "id":302, "directory":"TV Shows/Glass Tide (2022)"},
    {"kind":"season", "id":302, "season":0, "directory":"TV Shows/Glass Tide (2022)/Season 00"},
    {"kind":"collection", "id":304, "directory":"Collections/Coastal Seasons"}
  ]
}
```

每批 1 到 128 个已存在的相对目录，最多 5 种语言。季用所属剧的编号和季号，特别篇为 0。合集用独立编号，来源须给出不重复的成员电影编号。逐字段与海报依次取首个有值的语言版本，记录来源、请求语言及回退。TMDB 的语言参数无法证明返回文本和海报的实际语言，报告会标为未知。合成包中的语言、来源按声明展示，请确认包的出处。

## 预览、确认与复用

```bash
# 默认只读专用缓存。首次联网仅对核实过的实际编号显式加 --online
mise run metadata -- --config library.toml --targets targets.json

# 在状态目录外保存的资料包也可独立输入，不需要先填缓存
mise run metadata -- --config library.toml --targets targets.json --bundle source.json
```

打开输出的 `preview`，核对原值、来源值、图片、操作与目录。检查 `conflicts`，有冲突的条目整项排除。确认时重跑同一条命令，去掉 `--online`，保留原有的 `--bundle` 参数，追加 `--fingerprint 完整指纹`。若映射、来源、原件或预览变化，请重新预览。命令只在私有的 `state/metadata/指纹/package` 发布完整交付目录。相同结果再次导出时 `created=false`，已改动、缺失或多出的交付文件会阻止复用。

| 相对路径 | 用途 |
| --- | --- |
| `deploy/` | 按媒体库原层级放置缺少的 `movie.nfo`、`tvshow.nfo`、`season.nfo`、`set.nfo` 或 `poster.jpg` |
| `candidates/` | 已有文件仅补空白字段，单独核对，切勿整树覆盖 |
| `manifest.json` | 作用范围、指纹、逐项取舍、来源与交付文件 SHA-256 |
| `bundle.json` | 可再次传给 `--bundle` 的独立资料包，含选中的结构化资料和 JPEG，不含目录映射 |

部署与候选目录只在有对应结果时创建。重建时先在一份独立副本上核对缺件，仅将 `deploy/` 中仍空缺的文件按相对路径逐个补入，复核摘要和播放器识别结果。停止使用本次交付只需停用该目录。若另行手工复制过文件，先核实备份、路径与摘要，保留之后的人为修改。原归档批次回滚前须恢复当时的文件集合。手工改库后重建扫描基线。合集采用 `set` 根及 `movie` 成员，季用 `showtmdbid` 和 `seasonnumber`，各服务器的实际读取能力需另验。

## 保护与故障处理

- `locked` 可指定 `title`、`originaltitle`、`year`、`plot`、`poster`。非空字段、XML 字段属性 `locked="true"`、整份 `lockdata=true` 和自定义图片优先。保留空白锁。既有 NFO 不能核实类型、编号或季号时连海报一起暂停。同一份 NFO 被多个目录同时认领时，请先核对目标，消除重叠后再预览。已有海报兼查 TBN 等其他扩展名、片名后缀和父目录的季海报。
- 根节点和直属 `art` 中的 `poster` 或海报类 `thumb` 自定义引用和空值锁都受保护。只看属性和文字，不访问引用。父剧图片有明确季号时只影响对应季，季号不明的季图暂停补图。单集同名图片、演员缩略图和横幅不占季海报位置。
- 资料包为 `version=1` 的 JSON，最多 32 MiB。字段及 Base64 图片示例见样例的 `source.json`。NFO 限 1 MiB，来源 JPEG 限 4 MiB，本地既有图片核验限 16 MiB。拒绝软链接目标、路径冲突、重复键和校验失败的图片。仅在可信状态目录中逐条运行，期间停止其他写入。
- 在线路径复用 [TMDB 鉴权](usage.md#在线检索)、连接限流及失败重试。只请求列出的编号与语言，海报按 [TMDB 图片规则](https://developer.themoviedb.org/docs/image-basics) 使用固定 w500 地址，图片请求不带令牌。无凭据或 HTTP 401 直接停止。HTTP 429、服务端错误和短时传输错误最多尝试 3 次。服务端要求等待超过 60 秒时停止，请稍后重试。已成功的资料在专用缓存中复用，旧识别缓存不变。需要重新取数时用新的私有状态目录。
- 合成测试在传输层模拟响应，未调用真实 TMDB、SSH 或媒体服务器。所有缓存、路径、预览和资料包均按私有数据处理。
