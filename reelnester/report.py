"""Offline, read-only HTML report. All external text is emitted as escaped text nodes."""

from base64 import b64encode
from hashlib import sha256
from html import escape
from importlib.resources import files
from pathlib import PurePosixPath

from .signals import VIDEO

_EMPTY = {
    "empty": ("当前为空", "扫描时目录为空。"),
    "system_only": ("仅含系统项", "目录里仍有系统文件或目录。"),
    "after_moves": ("调整后为空", "只有按本次计划调整文件后，目录才会变空。"),
}
_TYPES = {"video": "视频", "side": "附件", "system": "系统", "dir": "目录"}


def _text(value):
    return escape(str(value), quote=True)


def _path(path, label):
    prefix, sep, name = path.rpartition("/")
    return (
        f'<span class="line"><span class="label">{label}</span>'
        f'<bdi class="path">{_text(prefix + sep)}<strong>{_text(name)}</strong></bdi></span>'
    )


def _versions(entries, selections):
    """Index confirmed videos separately from their associated files."""
    versions, alternatives = {}, {}
    for index, primary in enumerate(sorted(selections, key=lambda p: entries[p]["target"])):
        group = selections[primary]
        alternatives[entries[primary]["target"]] = [
            entries[p]["target"] for p in group["members"] if p != primary
        ]
        for source in group["members"]:
            role = "primary" if source == primary else "duplicate"
            versions[source] = index, role, group["reason"]
    return versions, alternatives


_ROLES = {
    "main": "正片入口",
    "structure": "播放结构",
    "extra": "花絮",
    "trailer": "预告",
    "sample": "样片",
    "subtitle": "字幕",
    "artwork": "封面",
    "metadata": "元数据",
}


def _disc_details(disc):
    members = disc["members"]
    details = [f"<p>整盘共 {len(members):,} 项，按同一作品核对，保留相对路径。</p>"]
    if disc.get("reason"):
        details.append(f"<p>{_text(disc['reason'])}</p>")
    details.append("<ul>")
    for path, role in sorted(members.items()):
        label = _ROLES.get(role, "同盘资源")
        details.append(f'<li>{label}　<bdi class="disc-path">{_text(path)}</bdi></li>')
    details.append("</ul>")
    return "".join(details)


def _details(entry, item, entries, alternatives):
    parts = []
    media = entry.get("media") or {}
    if media:
        tags = [media.get("name"), media.get("year"), media.get("version")]
        if media.get("id"):
            tags.append(f"TMDB {media.get('kind', '')}/{media['id']}")
        for key, label in (("season", "季"), ("episode", "集")):
            if media.get(key) is not None:
                tags.append(f"第 {media[key]} {label}")
        parts.append("<p>匹配作品　" + " · ".join(_text(s) for s in tags if s) + "</p>")
    if disc := entry.get("disc"):
        parts.append(_disc_details(disc))
    elif anchor := entry.get("disc_anchor"):
        parts.append(f"<p>所属原盘　<bdi>{_text(anchor)}</bdi></p>")
    if entry.get("related"):
        parts.append(f"<p>关联视频　<bdi>{_text(entry['related'])}</bdi></p>")
    if primary := entry.get("winner"):
        parts.append(f'<p>主版来源　<bdi class="primary-path">{_text(primary)}</bdi></p>')
        parts.append(
            f'<p>主版目标　<bdi class="primary-path">{_text(entries[primary]["target"])}</bdi></p>'
        )
    evidence = entry.get("evidence") or item.get("evidence")
    if evidence:
        parts.append("<ul>" + "".join(f"<li>{_text(e)}</li>" for e in evidence) + "</ul>")
    targets = item.get("possible_video_targets", [])
    instruction = item.get("check")
    if instruction:
        parts.append(f"<p>{_text(instruction)}</p>")
    elif any(target in alternatives for target in targets):
        parts.append("<p>附件尚未绑定，请分别核对主版和副本。</p>")
    for target in targets:
        if target in alternatives:
            parts.append(f"<p>主版目标　<bdi>{_text(target)}</bdi></p>")
            for copy in alternatives[target]:
                parts.append(f"<p>副本目标　<bdi>{_text(copy)}</bdi></p>")
        else:
            parts.append(f"<p><bdi>{_text(target)}</bdi></p>")
    if not parts:
        parts.append("<p>没有额外的识别依据。</p>")
    if item.get("fingerprint"):
        label = "原盘入口文件指纹" if "disc" in entry else "文件指纹"
        parts.append(
            f'<div class="print"><span>{label}</span>'
            f"<code>{_text(item['fingerprint'])}</code>"
            '<button type="button" class="copy" hidden>复制指纹</button>'
            '<span role="status"></span></div>'
        )
    return "".join(parts)


def _row(src, dst, category, review, reason, detail, version=None):
    changed = dst != src
    paths = _path(src, "目录" if category == "dir" else "来源")
    if changed:
        paths += _path(dst, "拟至")
    elif category != "dir":
        paths += '<span class="stay">保留原位</span>'
    badge = '<span class="flag">待复核</span>' if review else ""
    attrs = ""
    if version:
        group, role, criterion = version
        attrs = f' data-version="{role}" data-group="{group}"'
        label = "主版" if role == "primary" else "副本"
        explanation = "" if role == "primary" else '<span class="basis">主版依据 · </span>'
        badge = (
            f'<span class="selection"><span class="flag {role}">{label}</span>'
            f'{explanation}<span class="criterion">{_text(criterion)}</span></span>'
        )
    return (
        f'<details class="entry" data-type="{category}"{attrs}'
        f"{' data-review' if review else ''}{' data-change' if changed else ''}"
        f"{'' if review else ' hidden'}><summary>"
        f'<span class="kind">{_TYPES[category]}</span>'
        f'<span class="paths">{paths}</span>'
        f'<span class="reason">{badge}<span class="why">{_text(reason)}</span></span>'
        '<span class="more">详情</span></summary>'
        f'<div class="detail">{detail}</div></details>'
    )


_FILE_RELATIONS = {
    "identical": "独立副本 · 完整摘要相同",
    "same_digest": "读取端完整摘要相同",
    "hardlink": "同一文件的硬链接",
    "different": "文件字节不同",
    "unknown": "文件关系未确认",
}
_CONTENT = {
    "exact": "字节相同，无需音画抽样",
    "transcode": "同内容转码或换封装候选",
    "intro": "主体相似，核对片头",
    "tail": "疑似缺尾，核对片尾",
    "cut": "偏移发生变化，核对剪辑",
    "partial": "仅部分片段相似",
    "different": "未发现一致的音画片段",
    "uncertain": "证据不足，请人工核对",
}
_CAUSES = {
    "tool_missing": "缺少媒体工具",
    "timeout": "抽样超时",
    "invalid_media": "未取得有效媒体信息",
    "too_short": "时长不足",
    "duration_gap": "时长差超出抽样范围",
    "decode_failed": "片段解码失败",
    "low_information": "窗口信息不足",
    "repeated": "窗口重复",
}


def _comparison(pair, digests):
    a, b = pair["left"], pair["right"]
    av = pair.get("av", {})
    verdict = _CONTENT[pair["verdict"]]
    cuts = pair["cuts"]
    if pair["cut_conflict"]:
        verdict = "剪辑标签不同，请核对 · " + verdict
    reason = _CAUSES.get(av.get("error"))
    if reason:
        verdict += f"（{reason}）"
    basis = {
        "inode": "相同文件编号",
        "work": "同一作品或季集",
        "name": "名称与分集线索",
        "size": "文件等长",
    }[pair["basis"]]
    left, right = pair["sizes"]
    lines = [f"<p>筛选依据　{basis} · A {left:,} 字节 · B {right:,} 字节</p>"]
    for key, path, cut, state in zip(("A", "B"), (a, b), cuts, pair["states"], strict=True):
        if state != "ok":
            note = "文件身份已变化" if state == "mismatch" else "未能读取"
            lines.append(f"<p>{key}　{note}，请重新扫描。</p>")
        if cut:
            lines.append(f"<p>{key} 版标签　{_text(cut)}</p>")
        if path in digests and left == right and pair["file"] not in {"unknown", "hardlink"}:
            lines.append(f"<p>{key} · SHA-256　<code>{_text(digests[path])}</code></p>")
    if av.get("windows"):
        lines.append("<p>抽样起点与时长以秒计。偏移为 B 的起点减去 A 的起点。</p>")
        lines.append(
            '<table class="windows"><thead><tr><th>A 起点</th><th>时长</th><th>偏移</th><th>音频</th><th>画面</th></tr></thead><tbody>'
        )
        for w in av["windows"]:
            lines.append("<tr>")
            for key in ("start", "duration", "offset", "audio", "video"):
                value = w.get(key)
                cell = "—" if value is None else format(value, "+.3f" if key == "offset" else ".3f")
                lines.append(f"<td>{cell}</td>")
            lines.append("</tr>")
        lines.append("</tbody></table>")
        for key, title in (("uncovered_head", "片头未覆盖"), ("uncovered_tail", "片尾未覆盖")):
            if key in av:
                x, y = av[key]
                lines.append(f"<p>{title}　A {x:g} 秒 · B {y:g} 秒</p>")
    return (
        '<details class="pair"><summary>'
        f"<strong>{_FILE_RELATIONS[pair['file']]}</strong> · {_text(verdict)}"
        f"{_path(a, 'A')}{_path(b, 'B')}</summary>{''.join(lines)}</details>"
    )


def _comparison_panel(content):
    if not content:
        return ""
    pairs = content["pairs"]
    count = f"{len(pairs)} 对"
    if content["limited"]:
        count += " · 已达上限，其余未测"
    notice = "仅供核查，不影响选版与去向。音画抽样不覆盖整片，不能证明字节相同。"
    if not content["native"]:
        notice += "挂载端的读取结果不能确认远端的硬链接关系。"
    return (
        f'<details class="panel compare"><summary>内容比对　{count}</summary>'
        f'<p class="hint">{notice}</p>'
        + "".join(_comparison(pair, content["digests"]) for pair in pairs)
        + "</details>"
    )


_COMPARE_CSS = """
.compare{margin:0 0 22px;overflow-wrap:anywhere}
.compare summary{padding:13px 20px}
.compare>summary,.pair>summary>strong{color:var(--green);font-weight:650}
.compare p{padding:0 20px;margin:4px 0 12px;font-size:14px}
.pair{border-top:1px solid var(--line)}
.pair .line{display:flex;gap:9px;margin-top:5px;font-size:14px}
.pair .path{min-width:0}.pair .line strong{color:#1c3333}
.pair code{font-size:12px;word-break:break-all}
.windows{border-collapse:collapse;width:calc(100% - 40px);max-width:620px;margin:12px 20px;
 font-size:14px;font-variant-numeric:tabular-nums;text-align:right}
.windows th,.windows td{padding:4px;border-bottom:1px solid var(--line)}
.windows th{background:#f4f7f6;color:var(--muted)}
@media(max-width:540px){
 .compare summary,.compare p{padding-inline:12px}.windows{width:calc(100% - 16px);font-size:12px;margin-inline:8px}
 .windows th,.windows td{padding:4px 1px}
}
"""


_CAPTIONS = {
    "unbound": "归属未明",
    "unpaired": "缺少配对",
    "changed": "读取失败",
    "aligned": "抽验同步",
    "fixed_offset": "固定偏移",
    "drift": "逐渐漂移",
    "different_cut": "疑似不同剪辑",
    "language": "语言冲突",
    "outside": "超出片长",
    "insufficient": "证据不足",
    "unsupported": "未验证时间轴",
}


def _clock(ms):
    minutes, seconds = divmod(ms, 60_000)
    return f"{minutes // 60:02}:{minutes % 60:02}:{seconds // 1000:02}.{seconds % 1000:03}"


def _caption(path, record, entries):
    from .subtitles import can_export

    timing = []
    if "reference" in record:
        timing.append(f"内封轨 #{record['reference']} · {record['anchors']} 个唯一对白锚点")
    if record.get("sample"):
        if record["status"] == "drift":
            timing.append(f"首尾漂移 {record['drift_ms']:+} ms")
        timing.append("以下为三处外挂与内封时刻，正值表示外挂需延后。")
        for sample in record["sample"]:
            start, delta = sample["start_ms"], sample["offset_ms"]
            timing.append(f"{_clock(start)} → {_clock(start + delta)}　{delta:+} ms")
    if can_export(record, entries):
        timing.extend(
            [
                f"可另存 SRT 副本，统一平移 {record['offset_ms']:+} ms，最大残差 {record['residual_ms']} ms。",
                "核实后用 subtitle-copy 指定本页计划标识和上方原路径。可在播放器中随时切回原件。",
            ]
        )
    bits = [record["tags"] or "无语言标签"]
    if "encoding" in record:
        bits.extend((record["encoding"], f"{record['cue_count']} 条"))
    lines = [record["reason"], *timing]
    rows = []
    for line in lines:
        attr = ' class="cue"' if " → " in line else ""
        rows.append(f"<p{attr}>{_text(line)}</p>")
    owner = _path(record["owner"], "候选") if record["owner"] else ""
    partner = _path(record["pair"], "配对") if record["pair"] else ""
    return (
        '<details class="pair caption-check"><summary>'
        f"<strong>{_CAPTIONS[record['status']]}</strong> · {_text(' · '.join(bits))}"
        f"{_path(path, '外挂')}{owner}{partner}</summary>" + "".join(rows) + "</details>"
    )


def _subtitle_panel(plan):
    data = plan.get("subtitles")
    if data is None:
        return ""
    videos, files = data["videos"], data["external"]
    tracks = sum(len(v["tracks"]) for v in videos.values())
    summary = f"字幕核对　{len(files)} 份外挂 · {tracks} 条内封轨"
    parts = [
        f'<details class="panel compare subtitles"><summary>{summary}</summary>',
        '<p class="hint">按版本原名确认归属。仅比较同语言、同角色的唯一文字轨。未验证的字幕仍需试听。</p>',
    ]
    for p, record in sorted(files.items(), key=lambda item: (not item[1]["block"], item[0])):
        parts.append(_caption(p, record, plan["entries"]))
    for path, video in sorted(videos.items()):
        parts.append(
            '<details class="pair"><summary>'
            f"<strong>内封轨 · {len(video['tracks'])}</strong>　{_text(video['reason'])}"
            f"{_path(path, '视频')}</summary>"
        )
        for t in video["tracks"]:
            roles = [
                label
                for key, label in [("default", "默认"), ("forced", "强制"), ("sdh", "听障")]
                if t[key]
            ]
            bits = [f"#{t['index']}", t["language"], t["codec"], *roles, t["reason"]]
            parts.append(f"<p>{_text(' · '.join(bits))}</p>")
        parts.append("</details>")
    return "".join(parts) + "</details>"


def _policy(source):
    return "'sha256-" + b64encode(sha256(source.encode()).digest()).decode() + "'"


def render(plan, review) -> str:
    """Render a self-contained report without reading or writing files."""
    rows = []
    total = changed = pending = videos = system = 0
    items = review["items"]
    entries = plan["entries"]
    count_note = "原盘与多盘套装按组计" if any("disc" in e for e in items.values()) else "视频与附件合计"
    comparison = _comparison_panel(plan.get("content")) + _subtitle_panel(plan)
    css = _CSS + (_COMPARE_CSS if comparison else "")
    if "subtitles" in plan:
        css += ".caption-check .cue{font-variant-numeric:tabular-nums;font-size:clamp(12px,3.7vw,14px)}"
    groups = plan.get("selections", {})
    versions, alternatives = _versions(entries, groups)
    version_tab = ""
    if versions:
        version_tab = (
            '<button type="button" data-mode="versions" aria-pressed="false" '
            f'data-summary="全部 {len(groups):,} 组 · 主版 {len(groups):,} 份 · 副本 {len(versions) - len(groups):,} 份，均保留">'
            f"版本选择 <span>{len(versions):,}</span></button>"
        )
    for src, entry in sorted(entries.items()):
        if entry["kind"] != "file":
            continue
        item = items.get(src, {})
        dst = entry["target"]
        waiting = src in items or (entry["status"] == "review" and entry.get("disc_anchor", src) == src)
        category = "video" if PurePosixPath(src).suffix.lower() in VIDEO else "side"
        if "disc" in entry:
            category = "video"
        if entry["status"] == "system":
            category = "system"
            system += 1
        total += 1
        pending += waiting
        videos += waiting and category == "video"
        changed += dst != src
        reason = item.get("reason") or entry.get("reason") or "未记录原因"
        detail = _details(entry, item, entries, alternatives)
        rows.append(_row(src, dst, category, waiting, reason, detail, versions.get(src)))
    empty = plan.get("empty_dirs", {})
    for path, state in sorted(empty.items()):
        label, detail = _EMPTY[state]
        rows.append(_row(path, path, "dir", False, label, f"<p>{detail}本报告不删除目录。</p>"))

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; base-uri 'none'; form-action 'none'; style-src {_policy(css)}; script-src {_policy(_JS)}">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>整理预览 · ReelNester</title>
<style>{css}</style>
</head>
<body>
<header><div class="wrap top">
  <div class="brand"><svg viewBox="0 0 36 36" width="32" height="32" aria-hidden="true">
    <rect width="36" height="36" rx="9" fill="#116553"/>
    <path fill="white" d="M7 8h22v20H7z"/>
    <path fill="#116553" d="M9 10h3v3H9zm0 6h3v4H9zm0 7h3v3H9zm15-13h3v3h-3zm0 6h3v4h-3zm0 7h3v3h-3zM15 13l7 5-7 5z"/>
  </svg>ReelNester</div>
  <span class="mode">DRY-RUN · 仅预览</span>
</div></header>
<main class="wrap">
  <h1>媒体整理预览</h1>
  <p class="hint">本次仅模拟路径变化，未移动、改名或删除任何文件。</p>
  <dl class="stats">
    <div><dt>全部文件</dt><dd>{total:,}</dd><dd class="caption">含 {system:,} 个系统文件</dd></div>
    <div><dt>路径调整</dt><dd>{changed:,}</dd><dd class="caption">含拟移入复核区的文件</dd></div>
    <div class="amber"><dt>待复核</dt><dd>{pending:,}</dd><dd class="caption">{count_note}</dd></div>
    <div class="amber"><dt>待核视频</dt><dd>{videos:,}</dd><dd class="caption">计入待复核总数</dd></div>
  </dl>{comparison}
  <section class="panel" aria-label="整理明细">
    <div id="controls" hidden>
      <nav class="tabs{" with-versions" if versions else ""}" aria-label="查看范围">
        <button type="button" data-mode="review" aria-pressed="true">待复核</button>
        <button type="button" data-mode="change" aria-pressed="false">路径调整</button>
        {version_tab}
        <button type="button" data-mode="all" aria-pressed="false">全部文件</button>
        <button type="button" data-mode="dirs" aria-pressed="false">空目录 <span>{len(empty):,}</span></button>
      </nav>
      <div class="filters">
        <label class="search"><svg width="18" height="18" viewBox="0 0 20 20" aria-hidden="true">
          <circle cx="8" cy="8" r="6"/><path d="M12 12l6 6"/></svg>
          <input id="query" type="search" aria-label="搜索源路径或目标路径" placeholder="搜索源路径或目标路径" autocomplete="off">
        </label>
        <select id="type" aria-label="文件类型"><option value="">全部类型</option>
          <option value="video">视频</option><option value="side">附件</option><option value="system">系统文件</option>
        </select>
        <select id="reason" aria-label="筛选原因"><option value="">全部原因</option></select>
        <button type="button" id="reset">重置筛选</button>
      </div>
      <div class="status"><span id="count" role="status"></span>
      <span id="tip">展开详情可查看依据、复制指纹</span></div>
    </div>
    <noscript>当前仅展示待复核条目。启用浏览器脚本后可筛选其他条目。</noscript>
    <div id="items">{"".join(rows)}</div>
    <p id="none" hidden></p>
    <nav id="pages" aria-label="翻页" hidden>
      <button type="button" id="prev">上一页</button><span id="page"></span>
      <button type="button" id="next">下一页</button>
    </nav>
  </section>
  <details class="ids"><summary>扫描与计划标识</summary>
    <p>扫描 ID　<code>{_text(plan["scan_id"])}</code></p>
    <p>计划 ID　<code>{_text(plan["plan_id"])}</code></p>
  </details>
</main>
<footer class="wrap" lang="en">This product uses the TMDB API but is not endorsed or certified by TMDB.</footer>
<script>{_JS}</script>
</body></html>"""


_CSS = """
:root{font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
 color:#1c3333;background:#f4f7f6;--green:#116553;--line:#dce5e2;--muted:#556969;--gold:#91540a}
*{box-sizing:border-box}
body,p,h1,dl,dd,ul{margin:0}
[hidden]{display:none!important}
button,input,select{font:inherit;color:inherit;background:#fff;min-width:0}
button,select,summary{cursor:pointer}
button,select,input{border:1px solid #cddbd7;border-radius:8px;padding:8px 12px}
button:hover,summary:hover{background:#f1f7f4}
button:disabled{cursor:default;opacity:.5}
:focus-visible{outline:3px solid #247cce;outline-offset:2px}
.wrap{width:min(1140px,92%);margin-inline:auto}
header{background:#fff;border-bottom:1px solid var(--line)}
.top,.brand,.tabs,.status,.filters,.print,#pages{display:flex;align-items:center;gap:12px}
.top,.status{justify-content:space-between}
.top{min-height:68px}
.brand{font-weight:750;font-size:21px;letter-spacing:-.6px;gap:9px}
.mode{color:var(--green);background:#e7f5ee;border:1px solid #cde6dc;border-radius:99px;
 padding:5px 13px;font-weight:650;font-size:12px;letter-spacing:.6px}
h1{font-size:29px;margin-top:29px;font-weight:700;letter-spacing:-.6px}
.hint,.caption,.status,.path,.stay,.label,.ids,footer,.more,#none{color:var(--muted)}
.hint{font-size:14px;margin-top:2px}
.stats,.panel{border:1px solid var(--line);border-radius:14px;background:#fff;box-shadow:0 3px 7px #233d3804}
.stats{display:grid;grid-template-columns:repeat(4,1fr);margin:22px auto 24px;padding:21px 0}
.stats div{padding:0 26px;border-left:1px solid var(--line)}
.stats div:first-child{border:none}
dt{font-size:14px;font-weight:550}
dd{font-size:32px;font-weight:650;font-variant-numeric:tabular-nums;letter-spacing:-.8px;line-height:1.4}
.amber dd{color:var(--gold)}
.caption{font-size:12px;font-weight:400;letter-spacing:0}
.tabs{gap:26px;padding:0 22px;border-bottom:1px solid var(--line)}
.tabs button{border:none;background:none;color:var(--muted);border-radius:0;border-bottom:3px solid transparent;
 padding:16px 2px 13px;font-weight:550;white-space:nowrap}
.tabs button:hover{color:var(--green)}
.tabs button[aria-pressed=true]{color:var(--green);border-color:var(--green)}
.tabs span{font-size:12px}
.filters{padding:18px 22px 12px;font-size:14px}
.filters input,.filters select{height:42px}
.filters select{width:19%;text-overflow:ellipsis}
.search{flex:1;position:relative}
.search svg{position:absolute;top:12px;left:12px;fill:none;stroke:var(--muted);stroke-width:1.8}
input{width:100%;padding-left:39px}
#reset,.copy{color:var(--green);font-weight:550}
#reset{border:none}
.status{font-size:13px;padding:0 22px 12px}
.entry{border-top:1px solid var(--line);overflow-wrap:anywhere;font-size:14px}
.entry:last-child,.entry:last-child summary{border-radius:0 0 14px 14px}
.entry>summary{display:grid;grid-template-columns:48px minmax(0,1fr) minmax(140px,23%) 50px;
 gap:18px;align-items:start;padding:18px 22px;list-style:none}
.entry>summary::-webkit-details-marker{display:none}
.entry:not([open]) .reason{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.entry[open]>summary{background:#f7fbf9}
.kind,.flag{display:inline-block;font-size:12px;font-weight:600;padding:3px 7px;border-radius:5px;text-align:center}
.kind{color:#465e70;background:#edf2f6}
[data-type=video] .kind{color:var(--green);background:#e5f4ed}
.flag{color:var(--gold);background:#fff2da;margin:0 6px 4px 0}
.flag.primary{color:var(--green);background:#e5f4ed}
.flag.duplicate{color:#465e70;background:#edf2f6}
.selection,.versions .why{display:none}
.versions .selection{display:inline}
.basis{color:var(--muted);font-size:12px}
#items.versions .reason{display:block}
.versions [data-version=primary] summary{background:#f7fbf9}
.versions .entry summary:hover{background:#eff7f4}
.line{display:flex;gap:12px}
.line+.line{margin-top:5px}
.label{flex:none;font-size:12px;padding-top:2px}
.path{white-space:pre-wrap;font-size:13px}
.path strong{color:#1c3333;font-size:14px;font-weight:550}
.line+.line strong{color:var(--green)}
.stay{display:block;margin:4px 0 0 36px;font-size:12px}
.more{font-size:13px;white-space:nowrap}
.more:after{content:"";display:inline-block;width:6px;height:6px;margin:0 0 3px 8px;
 border-right:1.5px solid;border-bottom:1.5px solid;transform:rotate(45deg)}
.entry[open] .more:after{transform:rotate(225deg);margin-bottom:0}
.detail{padding:0 22px 18px 88px;background:#f7fbf9;font-size:13px}
.detail p,.detail ul{padding-top:4px}
ul{padding-left:20px}
.print{flex-wrap:wrap;margin-top:10px}
.print code{word-break:break-all;user-select:all}
.copy{padding:5px 10px}
.print [role=status]{color:var(--green)}
#pages{justify-content:center;padding:18px 12px;font-size:14px;border-top:1px solid var(--line)}
#none{text-align:center;padding:32px 12px}
.ids{margin:22px 0 14px;font-size:13px;overflow-wrap:anywhere}
.ids p{margin-top:6px}
footer{font-size:12px;padding:0 0 34px}
footer::before{display:block;width:100px;height:13px;margin:0 0 9px;content:"";background:center/contain no-repeat url(data:image/svg+xml;base64,TMDB_LOGO)}
@media(max-width:760px){
 .stats{grid-template-columns:1fr 1fr;padding:0}
 .stats div{padding:14px 18px}
 .stats div:nth-child(odd){border-left:0}
 .stats div:nth-child(n+3){border-top:1px solid var(--line)}
 .filters{display:grid;grid-template-columns:1fr 1fr auto;gap:8px}
 .search{grid-column:1/-1}
 .filters select{width:100%;grid-column:span 1}
 .filters button,.filters select{padding-inline:6px}
 #reason{grid-column:2}
 #type[hidden]+#reason{grid-column:1/3}
 .entry>summary{grid-template-columns:44px minmax(0,1fr) 46px;gap:10px}
 .paths{grid-column:1/-1;grid-row:2}
 .reason{grid-column:2;grid-row:1}
 .more{grid-column:3;grid-row:1}
 .detail{padding-left:22px}
 .status{align-items:flex-start;flex-wrap:wrap;gap:4px}
}
@media(max-width:520px){
 .wrap{width:calc(100% - 28px)}
 .top{min-height:56px}.brand{font-size:19px}.mode{font-size:11px;padding:4px 10px}
 h1{font-size:23px;margin-top:17px}.hint{font-size:13px}
 .stats{margin:16px 0}.stats div{padding:12px}
 dd{font-size:25px}
 .tabs,.filters,.status,.entry>summary,.detail{padding-inline:12px}
 .tabs{gap:4px;justify-content:space-between;font-size:13px}
 .tabs.with-versions{gap:0;padding-inline:9px}
 .tabs.with-versions button{padding-inline:1px}
 .tabs.with-versions span{display:none}
 #reset{font-size:13px}
 .line{gap:8px}.stay{margin-left:32px}
 .print{gap:8px}
}
"""


# Official TMDB attribution mark, bundled unchanged for offline reports.
_CSS = _CSS.replace(
    "TMDB_LOGO", b64encode(files("reelnester").joinpath("tmdb.svg").read_bytes()).decode("ascii")
)


_JS = """
'use strict';
const byId = id => document.getElementById(id);
const list = byId('items'), type = byId('type'), reason = byId('reason'), query = byId('query');
const tabs = [...document.querySelectorAll('[data-mode]')];
const fileOptions = [...type.options];
const roles = [new Option('全部版本',''), new Option('主版','primary'), new Option('副本','duplicate')];
const normalize = s => s.normalize('NFC').toLowerCase();
const rows = [...list.children].map(node => ({
    node, category: node.dataset.type, why: node.querySelector('.why').textContent,
    criterion: node.querySelector('.criterion')?.textContent,
    search: normalize([...node.querySelectorAll('.path')].map(p => p.textContent).join('\\n')),
    members: normalize([...node.querySelectorAll('.disc-path')].map(p => p.textContent).join('\\n')),
    primary: normalize([...node.querySelectorAll('.primary-path')].map(p => p.textContent).join('\\n'))
}));
const size = 40;
let mode = 'review', page = 0;
const reasonOf = row => mode === 'versions' ? row.criterion : row.why;
function included(row) {
    if (mode === 'versions') {
        const role = row.node.dataset.version;
        return role && (!type.value || role === type.value);
    }
    if ((row.category === 'dir') !== (mode === 'dirs')) return false;
    if (mode === 'review' && !row.node.hasAttribute('data-review')) return false;
    if (mode === 'change' && !row.node.hasAttribute('data-change')) return false;
    return !type.value || row.category === type.value;
}
function display() {
    const terms = normalize(query.value.trim()).split(/\\s+/);
    const result = rows.filter(r => included(r) && (!reason.value || reasonOf(r) === reason.value) &&
                                terms.every(term => r.search.includes(term) ||
                                    (mode === 'review' && r.members.includes(term)) ||
                                    (mode === 'versions' && r.primary.includes(term))));
    const total = result.length;
    let units = result;
    if (mode === 'versions') {
        // Keep all copies of a work together when paging and filtering.
        const grouped = new Map();
        for (const r of result) {
            const id = Number(r.node.dataset.group);
            if (!grouped.has(id)) grouped.set(id, []);
            const group = grouped.get(id);
            if (r.node.dataset.version === 'primary') group.unshift(r);
            else group.push(r);
        }
        units = [...grouped.keys()].sort((a,b) => a-b).map(k => grouped.get(k));
    }
    const pages = Math.ceil(units.length/size);
    const visible = units.slice(page*size, page*size+size).flat();
    visible.forEach(r => { r.node.hidden = false; });
    list.replaceChildren(...visible.map(r => r.node));
    byId('count').textContent = '共 ' + total.toLocaleString('zh-CN') + ' 项';
    byId('none').hidden = !!total;
    byId('none').textContent = query.value || type.value || reason.value ? '没有匹配项，请更改筛选条件。' :
        ({review:'没有待复核的文件。',change:'没有拟调整的路径。',versions:'没有可比较的版本。',
          dirs:'没有空目录候选。',all:'没有文件。'})[mode];
    byId('pages').hidden = pages <= 1;
    byId('prev').disabled = page === 0;
    byId('next').disabled = page >= pages-1;
    byId('page').textContent = '第 ' + (page+1) + ' / ' + pages + ' 页';
}
function filter() { page = 0; display(); }
function reasons() {
    const counts = new Map();
    for (const row of rows) if (included(row)) {
        const why = reasonOf(row);
        counts.set(why, (counts.get(why)||0)+1);
    }
    reason.replaceChildren(new Option('全部原因',''));
    for (const [why,n] of [...counts].sort((a,b)=>b[1]-a[1])) reason.add(new Option(why+' ('+n+')',why));
    filter();
}
function reset() { query.value=''; type.value=''; reasons(); }
for (const tab of tabs) tab.addEventListener('click', () => {
    mode = tab.dataset.mode;
    list.classList.toggle('versions', mode === 'versions');
    for (const t of tabs) t.setAttribute('aria-pressed', String(t===tab));
    type.hidden = mode === 'dirs';
    type.replaceChildren(...(mode === 'versions' ? roles : fileOptions));
    type.setAttribute('aria-label', mode === 'versions' ? '版本角色' : '文件类型');
    byId('tip').textContent = mode === 'dirs' ? '仅列出候选目录，不会删除' :
        mode === 'versions' ? tab.dataset.summary :
        mode === 'review' ? '展开详情可查看依据、复制指纹' : '展开详情可查看依据';
    reset();
});
function turn(by) {
    page += by; display();
    list.querySelector('summary').focus();
    byId('controls').scrollIntoView({block:'start'});
}
byId('prev').addEventListener('click',()=>turn(-1));
byId('next').addEventListener('click',()=>turn(1));
type.addEventListener('change',reasons);
reason.addEventListener('change',filter);
query.addEventListener('input',filter);
byId('reset').addEventListener('click',reset);
for (const button of list.querySelectorAll('.copy')) {
    button.hidden=false;
    button.addEventListener('click', async () => {
        const code = button.previousElementSibling;
        const message = button.nextElementSibling;
        try {
            await navigator.clipboard.writeText(code.textContent);
            message.textContent = '已复制';
        } catch {
            const range = document.createRange();
            range.selectNodeContents(code);
            const selection = window.getSelection();
            selection.removeAllRanges(); selection.addRange(range);
            message.textContent = '已选中指纹，请手动复制';
        }
    });
}
byId('controls').hidden = false;
reset();
"""
