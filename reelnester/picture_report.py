"""Offline comparison of the planned primary and sampled picture quality."""

from .health_report import _CSS as _HEALTH_CSS
from .policy_report import _value
from .report import _policy, _text


def _command(label, command):
    return (
        f'<textarea readonly spellcheck="false" rows="2" aria-label="{label}">'
        f"{_text(command)}</textarea>"
    )


def _scope(report):
    parts = []
    if not report["compared"]:
        parts.append(
            "<section><h2>未启用内容比对</h2><p>在同一份 <code>library.toml</code> 中设置 "
            "<code>best_version = true</code> 和 <code>compare_content = true</code>，依次运行</p>"
            + _command("重新生成计划", "reelnester all --config library.toml")
            + _command("重新分析画质", "reelnester picture --config library.toml")
            + "</section>"
        )
    if report["limited"]:
        parts.append('<p class="warn">内容比对已达候选上限，部分版本未参与比对。</p>')
    if not report["pairs"]:
        parts.append("<p>本次没有候选对。画质分析仅适用于同内容、同剪辑的两个版本。</p>")
    return "".join(parts)


def _version(pair, index):
    label, path = (("左版", pair["left"]), ("右版", pair["right"]))[index]
    primary = path == pair["primary"]
    target = pair["primary_target"] if primary else pair["targets"][index]
    version = pair["versions"][index]
    match = version["compatible"]
    badge = "note" if match == "匹配" else "warn"
    role = " · 当前主版" if primary else ""
    if path == pair["winner"]:
        role += " · 画质建议"
    return (
        f"<div><strong>{label}{role}</strong>"
        f"<p>来源　{_value(path)}</p><p>目的路径　{_value(target or '未确定')}</p>"
        f"<p>{_value(version['spec'])}</p>"
        f'<p><span class="{badge}">设备{_value(match)}</span> {_value(version["compatibility_reason"])}</p></div>'
    )


def _timing(window):
    return (
        f"<span>左版起点 {_text(window['start'])} 秒</span> · "
        f"<span>偏移 {window['offset']:+} 秒</span> · "
        f"<span>时长 {_text(window['duration'])} 秒</span>"
    )


def _evidence(pair, heading):
    windows = pair["windows"]
    valid = sum(w["ok"] for w in windows)
    count = f"有效 {valid} / {len(windows)}" if windows else "未采样"
    parts = [
        f'<details><summary aria-describedby="{heading}">采样窗口与对齐证据 · {count}</summary>',
        f"<p>内容比对　{_value(pair['content'])}</p>",
    ]
    if windows or pair["anchors"]:
        parts.append("<p>偏移为右版起点减去左版起点。正值表示右版更晚。</p>")
    if windows:
        parts.append("<ol>")
        for w in windows:
            status = '<span class="note">有效</span>' if w["ok"] else '<span class="warn">已剔除</span>'
            detail = f"<p>{_value(w['detail'])}</p>" if w["detail"] else ""
            parts.append(
                f"<li>{status} {_timing(w)}<p>{_value(w['reason'])}</p>{detail}"
                f"<p><span>单侧 {_text(w['frames'])} 帧</span> · <span>尝试 {_text(w['attempts'])} 次</span> · "
                f"<span>共取回 {_text(w['decoded_frames'])} 帧</span></p></li>"
            )
        parts.append("</ol>")
    if pair["anchors"]:
        rows = "".join(
            f"<li>{_timing(a)} · <span>音频相关系数 {_text(a['audio'])}</span> · "
            f"<span>视频相关系数 {_text(a['video'])}</span></li>"
            for a in pair["anchors"]
        )
        parts.append(f"<h4>内容对齐窗口</h4><ol>{rows}</ol>")
    else:
        parts.append("<p>无对齐窗口。</p>")
    return "".join(parts) + "</details>"


def _pair(pair, heading):
    edition = " · " + _value(pair["edition"]) if pair["edition"] else ""
    baseline = ("原选版依据" if pair["primary"] else "选版偏好") + "　" + _value(pair["preference"])
    if pair["baseline_reason"]:
        baseline += " · " + _value(pair["baseline_reason"])
    badge = "warn"
    decision = "画质未决 · 沿用原选版" if pair["primary"] else "此配对尚无主版，保留原计划"
    if pair["decision"] == "suggest":
        side = "左版" if pair["winner"] == pair["left"] else "右版"
        badge = "note"
        decision = f"画质建议 · {side}"
    notes = "".join(f"<p>{_value(note)}</p>" for note in pair["notes"])
    return f"""
    <section>
      <div class="line"><h3 id="{heading}">{_value(pair["title"])}{edition}</h3>
        <strong class="{badge}">{decision}</strong></div>
      <p>{baseline}</p>
      <p class="result">{_value(pair["reason"])}</p>{notes}
      <div class="versions">{_version(pair, 0)}{_version(pair, 1)}</div>
      {_evidence(pair, heading)}
    </section>"""


def _large(group):
    paths = "".join(f"<li>{_value(path)}</li>" for path in group["members"])
    return (
        f"<section><p><strong>当前主版　{_value(group['primary'])}</strong></p>"
        f"<p>{_value(group['reason'])}</p><details><summary>组内版本 · {len(group['members'])} 份</summary>"
        f"<ol>{paths}</ol></details></section>"
    )


def _groups(report):
    groups = {"different": [], "same": [], "pending": [], "large": report["larger"]}
    for pair in report["pairs"]:
        group = "pending"
        if pair["decision"] == "suggest":
            group = "same" if pair["winner"] == pair["primary"] else "different"
        groups[group].append(pair)
    links, sections = [], []
    for anchor, label in (
        ("different", "与主版不一致"),
        ("same", "与主版一致"),
        ("pending", "画质未决"),
        ("large", "3 版及以上"),
    ):
        items = groups[anchor]
        unit = "组" if anchor == "large" else "对"
        title = f"{label} · {len(items):,} {unit}"
        if items:
            links.append(f'<a href="#{anchor}">{title}</a>')
            sections.append(f'<h2 id="{anchor}" tabindex="-1">{title}</h2>')
            if anchor == "large":
                sections.append("<p>暂不支持三版及以上的画质判优，保留原计划。</p>")
                sections.extend(map(_large, items))
            else:
                sections.extend(_pair(pair, f"{anchor}-{i}") for i, pair in enumerate(items, 1))
        else:
            links.append(f"<span>{title}</span>")
    if not sections:
        return "", ""
    return f'<nav class="trend" aria-label="跳转到比对结果">{"".join(links)}</nav>', "".join(sections)


def _method(report):
    cost = report["cost"]
    tools = report["tools"]
    command = "reelnester picture --config library.toml --replay " + report["id"]
    return f"""
    <section id="method" tabindex="-1">
      <h2>方法与成本</h2>
      <p>{_value(report["method"])}</p>
      <p>仅比较同内容、同剪辑的版本。没有可信参考原片，模糊、放大和压缩损伤只能提示疑点。
      排除首尾区域仍可能漏掉片头，局部采样无法代表全片。</p>
      <p>每对采样预算　{_value(report["budget"])}</p>
      <p class="result"><span>本轮量测耗时 {cost["elapsed_ms"]:,} 毫秒</span> · <span>尝试 {cost["attempts"]:,} 次</span>
      · <span>取回 {cost["decoded_frames"]:,} 帧</span> · <span>有效窗口 {cost["valid_windows"]:,} / {cost["windows"]:,}</span></p>
      <details><summary>版本、证据与离线回放</summary>
        <p>判定策略 {_value(report["policy"])} · 算法 {_value(report["algorithm"])}</p>
        <p>ffprobe {_value(tools["ffprobe"])} · ffmpeg {_value(tools["ffmpeg"])}</p>
        <p>扫描　{_value(report["scan_id"])}</p>
        <p>计划　{_value(report["plan_id"])}</p>
        <p>证据　{_value(report["evidence_id"])}</p>
        <p>复制命令，用保存的观测值复算本次建议。</p>
        {_command("离线回放命令", command)}
      </details>
    </section>"""


def render(report: dict) -> str:
    """Present observations without changing the plan or opening media."""
    nav, results = _groups(report)
    counts = report["summary"]
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; base-uri 'none'; form-action 'none'; style-src {_policy(_CSS)}">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>画质与设备兼容性 · ReelNester</title>
<style>{_CSS}</style>
</head>
<body>
<header><div class="wrap line">
  <div class="brand"><svg viewBox="0 0 36 36" width="30" height="30" aria-hidden="true">
    <rect width="36" height="36" rx="9" fill="#116553"/>
    <path fill="white" d="M7 8h22v20H7z"/>
    <path fill="#116553" d="M9 10h3v3H9zm0 6h3v4H9zm0 7h3v3H9zm15-13h3v3h-3zm0 6h3v4h-3zm0 7h3v3h-3zM15 13l7 5-7 5z"/>
  </svg>ReelNester</div>
  <a href="#method">方法与成本</a>
  <a href="#overview">返回汇总 ↑</a>
</div></header>
<main class="wrap" id="overview" tabindex="-1">
  <div class="line"><h1>画质与设备兼容性</h1><strong class="note">离线只读 · 私密</strong></div>
  <p>建议仅供复核，不会更改主版、目的路径或移动文件。报告含片名与路径，请勿公开。</p>
  <p class="result">设备限制　{_value(report["profile"])}。匹配仅表示符合示例参数，播放效果需实机确认。</p>
  {_scope(report)}
  <p class="total">候选 {counts["pairs"]:,} 对 · 画质建议 {counts["suggested"]:,} 对</p>
  {nav}
  {results}
  {_method(report)}
  <footer lang="en">This product uses the TMDB API but is not endorsed or certified by TMDB.</footer>
</main>
</body></html>"""


_CSS = (
    _HEALTH_CSS
    + """
.brand{margin-right:auto}
h2,.total{margin-top:16px}
section h2,section h3{margin-top:0}
h4{margin:12px 0 0}
.total,.result{color:#1c3333;font-weight:600}
.trend{margin-top:6px;gap:4px 8px}
.trend a,.trend span{padding:10px 12px;border:1px solid var(--line)}
.trend a{background:white}
.versions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-top:10px}
.versions>div{padding:10px 14px;border-radius:7px;background:#f4f7f6}
.versions p:last-child{margin-top:8px}
.versions span,li span,.result span{display:inline-block;max-width:100%}
header a,summary,.trend a,.trend span{min-height:44px}
details ol{padding-left:28px}
textarea{display:block;font:14px/1.5 monospace;color:#1c3333;background:#f4f7f6;
 border:1px solid var(--line);border-radius:6px;padding:9px;width:100%;margin:6px 0;resize:vertical;
 field-sizing:content;min-height:44px;overflow-wrap:anywhere}
@media(max-width:760px){
 .versions{grid-template-columns:minmax(0,1fr);gap:6px}
 .versions>div{padding:8px 10px}
 .trend{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}
 .trend a,.trend span{padding:10px 6px;text-align:center}
 header .line{gap:8px}
}
@media(max-width:360px){
 header{position:static}
 header .brand{width:100%;margin-top:8px}
}
"""
)
