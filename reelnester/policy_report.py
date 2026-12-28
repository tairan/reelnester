"""Read-only comparison of a candidate policy against frozen plans."""

from base64 import b64encode
from collections import defaultdict
from importlib.resources import files

from .report import _policy, _text

_PREFERENCES = {
    "picture": "画质优先",
    "original": "原盘优先",
    "language": "语言优先",
    "space": "空间效率优先",
    "compatibility": "播放兼容性优先",
}
_STATUS = {
    "review": "待复核",
    "move": "拟移动",
    "keep": "保留原位",
    "duplicate": "副本",
    "system": "系统项",
}


def _value(text):
    # HTML normalizes raw CR and CRLF, including in filenames.
    return "<bdi>" + _text(text).replace("\r", "&#13;") + "</bdi>"


def _identity(item):
    parts = []
    if work := item.get("work"):
        parts.append(_value(work))
    if item.get("season") is not None and item.get("episode") is not None:
        parts.append(f"S{item['season']:02d}E{item['episode']:02d}")
    if "edition" in item:
        parts.append(_value(item["edition"] or "无剪辑标记"))
    if "primary" in item:
        parts.append("主版" if item["primary"] else "非主版")
    if "related" in item:
        parts.append("关联视频 " + _value(item["related"]) if item["related"] else "作品附件")
    if item.get("winner"):
        parts.append("主版来源 " + _value(item["winner"]))
    return " · ".join(parts)


def _decision(title, item):
    state = _STATUS[item["status"]]
    reason = _value(item.get("reason") or "未记录依据")
    return (
        f"<div><strong>{title}</strong> · {state}<p>{_identity(item)}</p>"
        f'<p>去向 {_value(item["target"])}</p><p class="muted">依据 {reason}</p></div>'
    )


def _difference(before, after):
    old, new = ("主版" if d.get("primary") else _STATUS[d["status"]] for d in (before, after))
    if old != new:
        return f"{old} → {new}"
    if any(before.get(k) != after.get(k) for k in ("work", "season", "episode", "edition")):
        return "身份变化"
    if before.get("related") != after.get("related"):
        return "附件归属变化"
    if before.get("winner") != after.get("winner"):
        return "主版来源变化"
    return "去向变化" if before["target"] != after["target"] else "仅依据变化"


def _changes(changes):
    groups = defaultdict(list)
    for source, pair in sorted(changes.items()):
        before, after = pair["before"], pair["after"]
        work = after.get("work") or before.get("work") or "作品未确定"
        groups[work].append(
            f'<details class="item"><summary><span>{_difference(before, after)}</span> {_value(source)}</summary>'
            f'<div class="pair">{_decision("原计划", before)}{_decision("候选", after)}</div></details>'
        )
    return (
        "".join(
            f"<h3>{_value(work)} · {len(rows):,} 条变化</h3>{''.join(rows)}"
            for work, rows in sorted(groups.items())
        )
        or "<p>无决策变化</p>"
    )


def _labels(snapshot):
    labels = snapshot["labels"]
    count = snapshot["unlabelled"]
    parts = []
    missing = f"{count:,} 个候选主版缺少身份标注。" if count else ""
    if not labels:
        return f'<p class="warn">{missing}未提供独立标注，正确性未测。</p>'
    if missing:
        parts.append(f'<p class="warn">{missing}</p>')
    passed = sum(item["after"] for item in labels.values())
    parts.append(f"<details><summary>独立标注 · 候选匹配 {passed:,} / {len(labels):,}</summary><ul>")
    for path, item in sorted(labels.items()):
        ref = item["expected"]
        expected = _STATUS[ref["status"]] if "status" in ref else _identity(ref)
        before = "匹配" if item["before"] else "不匹配"
        after = "匹配" if item["after"] else '<strong class="bad">不匹配</strong>'
        parts.append(
            f'<li>{_value(path)} · 原计划{before} → 候选{after}<p class="muted">预期　{expected}</p></li>'
        )
    return "".join(parts) + "</ul></details>"


def _title(number):
    return f"历史快照 {number}" if number else "当前快照"


def _snapshot(number, snapshot):
    blockers = snapshot["blockers"]
    candidate = snapshot["candidate_id"]
    parts = [
        f'<section id="snapshot-{number}"><div class="line"><h2>{_title(number)}</h2>',
        f'<strong class="bad">{len(blockers):,} 项阻断</strong>'
        if blockers
        else "<strong>无阻断</strong>",
        "</div>",
    ]
    if blockers:
        issues = defaultdict(list)
        for issue in blockers:
            issues[issue["reason"]].append(_value(issue["source"]) if issue["source"] else "整个快照")
        parts.append('<div class="issues">')
        for reason, sources in issues.items():
            if len(sources) == 1:
                parts.append(f"<p><strong>{_value(reason)}</strong> · {sources[0]}</p>")
            else:
                rows = "".join(f"<li>{path}</li>" for path in sources)
                parts.append(
                    f"<details><summary>{_value(reason)} · {len(sources):,} 项</summary><ul>{rows}</ul></details>"
                )
        parts.append("</div>")
    if checks := snapshot.get("checks"):
        replay = "离线复算一致" if checks["replayed"] else "离线复算失败"
        retained = "复核项保留" if checks["review_retained"] else "复核项变化"
        parts.append(
            f'<p class="muted">{replay} · {retained} · 再次整理预计额外移动 {checks["projected_moves"]:,}'
            f" · 查询不可用 {checks['projected_unavailable']:,}</p>"
        )
    else:
        parts.append('<p class="muted">离线复算或再次整理检查未完成。</p>')
    parts.append(
        f"<details><summary>快照与计划标识</summary><p>扫描　<code>{_text(snapshot['scan_id'])}</code></p>"
        f"<p>原计划　<code>{_text(snapshot['plan_id'])}</code></p>"
        f"<p>候选　<code>{_text(candidate or '未生成')}</code></p></details>"
    )
    if candidate is None:
        parts.append("<p>候选未生成，决策差异和标注匹配均未测。</p>")
    else:
        parts.extend((_labels(snapshot), _changes(snapshot["changes"])))
    return "".join(parts) + "</section>"


def _rules(rules):
    preference = _PREFERENCES[rules["preference"]]
    if "languages" in rules:
        preference += " · " + _value(" → ".join(rules["languages"]))
    scope = "全部作品" if rules["scope"] == ["*"] else _value("、".join(rules["scope"]))
    template = rules["template"]
    preset = {"inherit": "沿用原计划", "default": "默认命名"}.get(template, _value(template))
    return (
        f'<p class="rules"><strong>{preference}</strong><span>版本 {_value(rules["version"])}</span>'
        f"<span>命名 {preset}</span><span>范围 {scope}</span></p>"
    )


def render(report: dict) -> str:
    """Return a self-contained preview. Only the CLI can activate the current candidate."""
    snapshots = report["snapshots"]
    fingerprint = _text(report["fingerprint"])
    if report["ok"]:
        state = "<strong>全部快照通过</strong>"
        guide = (
            '<details class="guide"><summary>如何启用当前预览</summary>'
            "<p>核对差异后，保留 <code>reelnester policy</code> 的配置和全部原参数，追加</p>"
            f"<code>--enable {fingerprint}</code>"
            "<p>启用只更新当前预览，历史计划保持不变。执行文件移动需另行确认。</p></details>"
        )
    else:
        state = '<strong class="bad">已阻断启用</strong>'
        guide = (
            "<p>请先处理下方阻断项，再按原参数回测。所有快照通过后才能启用当前预览。</p>"
            f'<details class="guide"><summary>回测指纹</summary><code>{fingerprint}</code></details>'
        )
    links = []
    for number, snapshot in enumerate(snapshots):
        count = len(snapshot["blockers"])
        note = f"{count:,} 项阻断" if count else f"{len(snapshot['changes']):,} 条变化"
        color = ' class="bad"' if count else ""
        links.append(f'<a href="#snapshot-{number}"{color}>{_title(number)} · {note}</a>')
    comparisons = "".join(_snapshot(i, item) for i, item in enumerate(snapshots))
    body = f"""  <div class="line"><h1>策略回测</h1>{state}</div>
  {_rules(report["rules"])}
  <p class="muted">本页不会启用策略或移动文件。未标注的判断无法核实，回测通过不代表准确率达标。</p>
  {guide}
  <nav aria-label="跳转到快照">{"".join(links)}</nav>
  {comparisons}"""
    return document("策略回测预览", body)


def document(title, body):
    """Wrap escaped trial content in the same self-contained, script-free page."""
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; base-uri 'none'; form-action 'none'; style-src {_policy(_CSS)}">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_text(title)} · ReelNester</title>
<style>{_CSS}</style>
</head>
<body>
<header><div class="wrap line">
  <div class="brand"><svg viewBox="0 0 36 36" width="30" height="30" aria-hidden="true">
    <rect width="36" height="36" rx="9" fill="#116553"/>
    <path fill="white" d="M7 8h22v20H7z"/>
    <path fill="#116553" d="M9 10h3v3H9zm0 6h3v4H9zm0 7h3v3H9zm15-13h3v3h-3zm0 6h3v4h-3zm0 7h3v3h-3zM15 13l7 5-7 5z"/>
  </svg>ReelNester</div>
  <span>离线 · 仅预览</span>
</div></header>
<main class="wrap">
{body}
  <footer lang="en">This product uses the TMDB API but is not endorsed or certified by TMDB.</footer>
</main>
</body></html>"""


_CSS = """
:root{font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
 color:#1c3333;background:#f4f7f6;--green:#116553;--line:#dce5e2;--muted:#536969;
 font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
*{box-sizing:border-box}
body,h1,h2,h3,p,ul{margin:0}
.wrap{width:min(1100px,94%);margin-inline:auto}
header{background:white;border-bottom:1px solid var(--line);margin-bottom:20px}
.line,.brand,nav{display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.line{justify-content:space-between}
header .line{min-height:58px}
.brand{font-weight:750;font-size:20px;letter-spacing:-.6px}
header span,.line strong,nav a{background:#e8f5ef;color:var(--green);padding:4px 9px;
 border-radius:6px;font-weight:600;font-size:13px}
h1{font-size:26px}h2{font-size:19px}h3{font-size:15px;margin:14px 0 6px}
.rules{margin:6px 0;display:flex;flex-wrap:wrap;gap:2px 16px}
.rules strong,summary,.pair strong{color:var(--green)}
.muted,footer{color:var(--muted)}
:focus-visible{outline:3px solid #247cce;outline-offset:2px}
summary{cursor:pointer;padding:9px 0;font-weight:550}
summary:hover,nav a:hover{background:#f1f7f4;text-decoration:underline}
code{user-select:all}
bdi{white-space:pre-wrap}
nav{margin:8px 0}
nav a{background:white;border:1px solid var(--line);text-decoration:none;padding:9px 12px}
section{background:white;margin:14px 0;padding:16px 20px;border:1px solid var(--line);border-radius:12px}
section:target{border-color:var(--green)}
section .line{margin-bottom:5px}
ul{padding:0 0 0 22px}li{margin:6px 0}
.issues,.warn{padding:8px 12px;border-radius:7px;margin:6px 0}
.issues summary{color:inherit}
.issues,.bad,.line .bad{color:#9d302b;background:#fff0ed}
.warn{color:#864c08;background:#fff3dc}
.item{border-top:1px solid var(--line)}
.item summary{color:#1c3333}
.item span{display:inline-block;color:var(--green);min-width:104px;padding-right:9px;font-size:13px}
.item summary::marker{color:var(--green)}
.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin-bottom:10px}
.pair>div{padding:10px 14px;border-radius:7px;background:#f4f7f6}
.pair>div+div{background:#eaf6f1}
.pair p{margin-top:4px}
footer{padding:6px 0 18px;font-size:12px}
footer::before{display:block;width:96px;height:13px;margin-bottom:6px;content:"";
 background:center/contain no-repeat url(data:image/svg+xml;base64,TMDB_LOGO)}
@media(max-width:660px){
 header{margin-bottom:12px}.brand{font-size:18px}h1{font-size:22px}h2{font-size:17px}
 .pair{grid-template-columns:minmax(0,1fr)}
 .item summary bdi{display:block}
 nav{gap:5px}nav a{padding:9px 7px}
 section{padding:12px}.pair>div{padding:8px}
}
""".replace(
    "TMDB_LOGO", b64encode(files("reelnester").joinpath("tmdb.svg").read_bytes()).decode("ascii")
)
