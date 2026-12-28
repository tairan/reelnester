"""Private, offline drill-down into an immutable library health snapshot."""

from base64 import b64encode
from datetime import datetime
from importlib.resources import files

from .policy_report import _STATUS, _value
from .report import _policy

_METRICS = {
    "findings": "检查发现",
    "review_groups": "待复核组",
    "upgrades": "画质升级",
    "duplicates": "重复组",
    "works": "作品",
    "episodes": "逻辑分集",
    "files": "物理文件",
    "paths": "文件路径",
}
_CURRENT = {"new": "新增", "first_seen": "首次发现", "persistent": "持续"}
_PRIOR = {"fixed": "已修复", "unverified": "未复验"}
_ZONES = {"library": "归档", "quarantine": "隔离", "pending": "待识别"}


def _size(n):
    if n is None:
        return "未测"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB"):
        if abs(n) < 1024:
            break
        n /= 1024
    return f"{n:,.2f}".rstrip("0").rstrip(".") + " " + unit


def _overview(report):
    counts, trend = report["summary"], report["trend"]
    cards = []
    for key, label in _METRICS.items():
        anchor = {"review_groups": "review", "paths": "files"}.get(key, key)
        number = "未测" if counts[key] is None else f"{counts[key]:,}"
        change = ""
        if not trend["baseline"]:
            delta = trend["delta"].get(key)
            note = "不可比" if delta is None else f"{delta:+,}" if delta else "持平"
            change = f"<small>{note}</small>"
        cards.append(f'<a href="#{anchor}"><span>{label}</span><strong>{number}</strong>{change}</a>')
    intro = "首次扫描建立基线，尚无变化可比较。"
    if not trend["baseline"]:
        links = []
        for key, label in (_CURRENT | _PRIOR).items():
            count = len(trend[key])
            text = f"{label} {count:,}"
            links.append(f'<a href="#{key}">{text}</a>' if count else f"<span>{text}</span>")
        intro = (
            '<nav class="trend" aria-label="问题变化"><strong>较上次扫描</strong>'
            + "".join(links)
            + "</nav>"
            "<p>新增表示上次已核实正常。首次发现表示上次缺少可比证据。未复验的问题仍需核实。</p>"
        )
    return (
        f'<nav class="cards" aria-label="汇总与明细">{"".join(cards)}</nav>'
        f'<div class="line"><p>归档普通视频 {counts["videos"]:,} 条路径</p>'
        f'<a href="#unresolved">身份或分集待核实 {counts["unresolved"]:,} 项</a></div>'
        f'<section aria-label="问题变化">{intro}</section>'
    )


def _space(report):
    usage = report["storage"]["summary"]
    delta = report["trend"]["delta"].get("allocated")
    change = "" if delta is None else f"（较上次 {'+' if delta > 0 else ''}{_size(delta)}）"
    return f"""
    <section id="space" tabindex="-1">
      <div class="line"><h2>空间核算</h2>
        <p>逻辑大小 {_size(usage["bytes"])} · 已分配 {_size(usage["allocated"])}{change}</p></div>
      <div class="space">
        <a href="#duplicates">理论可节省<strong>{_size(usage["theoretical_bytes"])}</strong></a>
        <div>本次实际释放<strong>{_size(usage["released_bytes"])}</strong></div>
        <a href="#quarantine">隔离占用（独占）<strong>{_size(usage["quarantine_bytes"])}</strong></a>
      </div>
      <p>扫描只读。已分配空间的变化无法证明两次扫描间实际释放了多少空间。</p>
      <p>节省与占用按逻辑大小统计。待识别区独占 {_size(usage["pending_bytes"])}，复核区与其他区域共享 {_size(usage["shared_bytes"])}。</p>
    </section>"""


def _rows(items, row):
    """Keep large inventories out of the initial layout, leaving the first results visible."""
    parts = []
    start = 0
    while start < len(items):
        end = min(start + (100 if start else 10), len(items))
        if start:
            parts.append(f"<details><summary>第 {start + 1:,}–{end:,} 项</summary>")
        parts.append(f'<ol start="{start + 1}">')
        parts.extend(f"<li>{row(item)}</li>" for item in items[start:end])
        parts.append("</ol></details>" if start else "</ol>")
        start = end
    return "".join(parts)


def _section(anchor, title, body):
    return f'<section id="{anchor}" tabindex="-1"><h2>{title}</h2>{body}</section>'


def _episode(item):
    if item.get("season") is None:
        return ""
    episode = f"E{item['episode']:02d}" if item.get("episode") is not None else ""
    return f" · S{item['season']:02d}{episode}"


def _paths(item):
    return "<p>" + "<br>".join(map(_value, item["paths"])) + "</p>"


def _work(item):
    return f"<strong>{_value(item['title'])}</strong>{_episode(item)} · {_value(item['work'])}"


def _evidence(item, previous=False):
    advice = "原建议" if previous else "下一步"
    proof = "原始证据" if previous else "证据"
    return (
        f"<p>{proof}　{' · '.join(map(_value, item['evidence']))}</p>"
        f'<p class="next">{advice}　{_value(item["advice"])}</p>'
    )


def _finding(item, previous=False):
    risk = item["risk"]
    badge = "bad" if risk == "P0" else "warn" if risk == "P1" else "note"
    label = "本轮复验" if previous else "判据"
    reason = f"<p>{label}　{_value(item['reason'])}</p>" if item.get("reason") else ""
    return (
        f'<span class="{badge}">{_value(risk)}</span> <strong>{_value(item["title"])}</strong>'
        f"{_episode(item)} · {_value(item['path'])}{reason}{_evidence(item, previous)}"
    )


def _changes(trend, labels, previous=False):
    parts = []
    for key, name in labels.items():
        if items := trend[key]:
            parts.append(f'<h3 id="{key}" tabindex="-1">{name} · {len(items):,} 项</h3>')
            parts.append(_rows(items, lambda item: _finding(item, previous)))
    return "".join(parts)


def _findings(report):
    trend = report["trend"]
    current = _rows(report["findings"], _finding) if trend["baseline"] else _changes(trend, _CURRENT)
    body = _section("findings", "本次检查发现", current or "<p>已检查的范围内暂无发现。</p>")
    if previous := _changes(trend, _PRIOR, previous=True):
        body += _section("previous", "历史问题复查", previous)
    return body


def _reason(item):
    return f"{_value(item['path'])} · {_value(item['reason'])}"


def _upgrade(item):
    edition = " · " + _value(item["edition"]) if item["edition"] else ""
    return (
        f"{_work(item)}{edition} · {item['width']} × {item['height']}"
        f"<p>{_value(item['path'])}</p>{_evidence(item)}"
    )


def _review(group):
    members = "".join(
        f"<p>{_value(_STATUS.get(m['status'], m['status']))} · {_value(m['source'])}"
        f" · {_value(m['reason'] or '未记录依据')}</p>"
        for m in group["members"]
    )
    return f"<strong>{_value(group['title'])}</strong> · {_value(group['label'])}{members}"


def _duplicate(item):
    retained = "已有受保护的归档版本" if item["protected_library"] else "估算时至少保留一份"
    return (
        f"<strong>理论可节省 {_size(item['bytes'])}</strong> · {item['files']:,} 个物理文件"
        f" · {len(item['paths']):,} 条路径 · 每份 {_size(item['size'])} · 受保护 {item['protected_files']:,} 份"
        f" · {retained}<p>SHA-256　{_value(item['sha256'])}</p>{_paths(item)}"
    )


def _duplicates(storage):
    usage = storage["summary"]
    state = usage["hash_status"]
    if state == "skipped":
        note = "重复内容未测。重新扫描时加 <code>--hash-duplicates</code> 可核对同大小的视频。"
    else:
        note = f"已核对 {usage['hashed_files']:,} / {usage['hash_candidates']:,} 个候选文件。"
        if state == "incomplete":
            note += "核对未完成，仅列出已确认的组，无法估算总节省量。"
        note += "仅统计大小与 SHA-256 都相同的独立副本。跨区、存在范围外硬链接或含非候选路径的文件不计入节省量。"
    return _section("duplicates", "重复组", f"<p>{note}</p>" + _rows(storage["duplicates"], _duplicate))


def _file(item):
    zones = "、".join(_ZONES[z] for z in item["zones"])
    external = f" · 范围外硬链接 {item['external_links']:,} 条" if item["external_links"] else ""
    status = (
        ' <span class="warn">SHA-256 未核实</span>' if item.get("hash_status") == "unverified" else ""
    )
    return (
        f"<strong>{zones} · {_size(item['size'])}</strong>{status} · 已分配 {_size(item['allocated'])}"
        f" · 设备 {item['device']} / inode {item['inode']} · {len(item['paths']):,} 条路径{external}"
        f"{_paths(item)}"
    )


def _files(items):
    quarantine, others = [], []
    for item in items:
        exclusive = item["zones"] == ["quarantine"] and not item["external_links"]
        (quarantine if exclusive else others).append(item)
    body = (
        "<p>按设备与 inode 合并硬链接。每项对应一个物理文件，项内路径共享同一份内容。</p>"
        f'<h3 id="quarantine" tabindex="-1">隔离区独占 · {len(quarantine):,} 个文件</h3>'
        + _rows(quarantine, _file)
    )
    if others:
        body += f"<h3>其他文件 · {len(others):,} 个</h3>" + _rows(others, _file)
    return _section("files", "物理文件与路径", body)


def _details(report):
    review = report["review"]
    measurements = report["assessment"]["not_measured"]
    upgrades = f"<p>目标为 {report['target_height']}p。同一剪辑的所有版本实测宽高均低于目标才列入。</p>"
    upgrades += _rows(report["upgrades"], _upgrade) or "<p>没有符合条件的升级候选。</p>"
    if measurements:
        upgrades += (
            f"<details><summary>未参与评估 · {len(measurements):,} 项</summary>"
            f"{_rows(measurements, _reason)}</details>"
        )
    yield _section("upgrades", "画质升级清单", upgrades)
    yield _section(
        "review",
        "待复核组",
        f"<p>{_value(review['reason'])}</p>"
        if review["reason"]
        else (_rows(review["groups"], _review) or "<p>当前计划没有待复核组。</p>"),
    )
    yield _duplicates(report["storage"])
    yield _section(
        "unresolved",
        "身份或分集待核实",
        _rows(report["unresolved"], _reason) or "<p>没有待核实的正片路径或原盘组。</p>",
    )
    for key, note in (
        ("works", "同一作品的不同版本合并计数。"),
        ("episodes", "按已核作品、季和集去重。归属已确认不保证可播放。"),
    ):
        rows = _rows(report[key], lambda item: _work(item) + _paths(item))
        yield _section(key, _METRICS[key], f"<p>{note}</p>" + (rows or "<p>暂无已确认的条目。</p>"))
    yield _files(report["storage"]["files"])


def render(report: dict) -> str:
    """Return local HTML. Only the separate statistics export can be shared."""
    partial = '<span class="warn">部分检查未完成</span>' if report["partial"] else ""
    scanned = datetime.fromisoformat(report["scanned_at"]).strftime("%Y-%m-%d %H:%M:%S UTC")
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; base-uri 'none'; form-action 'none'; style-src {_policy(_CSS)}">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>媒体库健康报告 · ReelNester</title>
<style>{_CSS}</style>
</head>
<body>
<header><div class="wrap line">
  <div class="brand"><svg viewBox="0 0 36 36" width="30" height="30" aria-hidden="true">
    <rect width="36" height="36" rx="9" fill="#116553"/>
    <path fill="white" d="M7 8h22v20H7z"/>
    <path fill="#116553" d="M9 10h3v3H9zm0 6h3v4H9zm0 7h3v3H9zm15-13h3v3h-3zm0 6h3v4h-3zm0 7h3v3h-3zM15 13l7 5-7 5z"/>
  </svg>ReelNester</div>
  <a href="#overview">返回汇总 ↑</a>
</div></header>
<main class="wrap" id="overview" tabindex="-1">
  <div class="line"><h1>媒体库健康报告</h1>{partial}</div>
  <p class="dates"><span>扫描时间 {scanned}</span><span>播出截止日 {_value(report["as_of"])}</span></p>
  <p><strong>离线只读 · 私密</strong>　含片名和路径。加 <code>--redact</code> 导出脱敏统计，仅分享 <code>redacted.json</code>。</p>
  {_overview(report)}
  {_space(report)}
  {_findings(report)}
  {"".join(_details(report))}
  <footer lang="en">This product uses the TMDB API but is not endorsed or certified by TMDB.</footer>
</main>
</body></html>"""


_CSS = """
:root{font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
 color:#1c3333;background:#f4f7f6;--green:#116553;--line:#dce5e2;--muted:#536969;
 font-variant-numeric:tabular-nums;overflow-wrap:anywhere;scroll-padding-top:72px}
*{box-sizing:border-box}
body,h1,h2,h3,p,ol{margin:0}
.wrap{width:min(1100px,94%);margin-inline:auto}
header{background:white;border-bottom:1px solid var(--line);position:sticky;top:0;z-index:1}
.line,.brand,.trend{display:flex;align-items:center;gap:6px 12px;flex-wrap:wrap}
.line{justify-content:space-between}
header .line{min-height:58px}
.brand{font-weight:750;font-size:20px;letter-spacing:-.6px;gap:9px}
main{padding:16px 0}
h1{font-size:26px}h2{font-size:19px}h3{font-size:16px;margin-top:10px}
a,summary,.next{color:var(--green)}
a,summary{font-weight:600;cursor:pointer;text-underline-offset:3px}
header a,summary{padding:9px 0}
p,footer,small,.trend span{color:var(--muted)}
p{margin-top:3px}
bdi{white-space:pre-wrap}
.dates{display:flex;flex-wrap:wrap;column-gap:18px}
code{user-select:all;display:inline-block}
section,.cards a{background:white;border:1px solid var(--line);border-radius:12px;padding:14px 18px}
section,.cards{margin-top:14px}
.cards,.space{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
.cards a,.space a{text-decoration:none}
.cards a::before,.space a::before{float:right;content:"↘"}
.cards strong,.space strong{display:block;font-size:22px;line-height:1.3}
.cards a span{display:block}
.cards strong{display:inline-block;margin-right:10px}
.cards a::before{margin-left:10px}
.cards small{display:inline-block;font-size:13px;font-weight:400}
.cards+.line{margin-top:6px}
.space{grid-template-columns:repeat(3,minmax(0,1fr));margin:10px 0}
.space>*{background:#f4f7f6;padding:10px 14px;border-radius:8px}
.trend a,.trend span,.bad,.warn,.note{padding:5px 9px;border-radius:6px;font-size:13px;font-weight:600}
.trend a,.note{background:#e8f5ef;color:var(--green)}
.bad{color:#9d302b;background:#fff0ed}
.warn{color:#864c08;background:#fff3dc}
ol{padding-left:28px}
details ol{padding-left:54px}
li,details{border-top:1px solid var(--line);margin-top:9px}
li{padding-top:10px}
li::marker{color:var(--muted)}
a:hover,summary:hover{background:#e8f5ef;text-decoration:underline}
section:target{border-color:var(--green)}
h3:target{color:var(--green)}
:focus-visible{outline:3px solid #247cce;outline-offset:2px}
footer{margin-top:16px;font-size:12px}
footer::before{display:block;width:96px;height:13px;margin-bottom:6px;content:"";
 background:center/contain no-repeat url(data:image/svg+xml;base64,TMDB_LOGO)}
@media(max-width:760px){
 .brand{font-size:18px}h1{font-size:22px}h2{font-size:17px}
 .cards{grid-template-columns:repeat(2,minmax(0,1fr));gap:6px}
 .cards a,section{padding:9px 12px}
 .space{grid-template-columns:minmax(0,1fr);gap:6px}
 .space>*{padding:7px 10px}
 .space strong{display:inline-block;font-size:16px;margin-left:10px}
 .trend{gap:6px}
}
""".replace(
    "TMDB_LOGO", b64encode(files("reelnester").joinpath("tmdb.svg").read_bytes()).decode("ascii")
)
