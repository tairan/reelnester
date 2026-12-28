"""Offline, read-only comparison of review evidence and local recognition clues."""

import json

from .picture_report import _CSS as _PICTURE_CSS
from .picture_report import _command
from .policy_report import _value
from .report import _policy, _text

_GROUPS = {
    "ambiguous": ("候选冲突", "核对年份与演职员，排除同名或翻拍作品。"),
    "unavailable": ("证据不完整", "查看未测原因。即使已有候选，也请保留复核。"),
    "unique": ("单一候选", "仅在本地目录命中一部作品，仍需独立查证。"),
    "none": ("未命中", "本次采样未能定位作品，请核对采样范围和本地目录。"),
}
_SOURCES = {"ocr": "画面 OCR", "subtitle": "字幕", "speech": "语音"}
_STATES = {"ok": "已采样", "empty": "无文本", "unavailable": "未测", "unsupported": "不支持"}


def _match(match):
    seconds, ms = divmod(match["at_ms"], 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    stream = match["stream"]
    label = "外挂" if stream.casefold().endswith(".srt") else "轨道"
    when = "请求起点 " if match["source"] == "speech" else ""
    return (
        f'<p class="match"><span>{_SOURCES[match["source"]]} · {when}'
        f"{hours:02}:{minutes:02}:{seconds:02}.{ms:03}</span>　{label} {_value(stream)}"
        f"　命中「{_value(match['phrase'])}」</p>"
    )


def _candidate(candidate, heading):
    kind = {"movie": "电影", "tv": "剧集"}[candidate["kind"]]
    work = f"{candidate['kind']}/{candidate['id']}"
    aliases = "、".join(map(_value, candidate["aliases"]))
    alias = f"<p>别名　{aliases}</p>" if aliases else ""
    matches = candidate["matches"]
    evidence = _match(matches[0]) if matches else ""
    if len(matches) > 1:
        evidence += (
            f'<details><summary aria-describedby="{heading}">另有 {len(matches) - 1:,} 处命中</summary>'
            + "".join(map(_match, matches[1:]))
            + "</details>"
        )
    return f"""
    <div class="candidate">
      <h4 id="{heading}">{_value(candidate["name"])} · {_value(candidate["year"])} · {kind}</h4>
      <p>目录出处　{_value(candidate["source"])} · {_value(work)}</p>{alias}
      {evidence}
    </div>"""


def _source(source):
    name = _SOURCES[source["source"]]
    state = _STATES[source["status"]]
    scopes = "、".join(map(_value, source["scopes"]))
    speech = source["source"] == "speech"
    label = "请求区间" if speech else "范围"
    scope = f"<p>{label}　{scopes}</p>" if scopes else ""
    counts = []
    measured = source["status"] in ("ok", "empty")
    if measured or source["sample_bytes"]:
        counts.append(f"采样 {source['sample_bytes']:,} 字节")
        if speech:
            # The first track may end before the video. Input is mono 16 kHz s16le.
            counts.append(f"实际音频共 {source['sample_bytes'] / 32_000:.3f} 秒")
    if measured or source["observed"]:
        counts.append(f"观测 {source['observed']:,} 条")
    metrics = f"<p>{' · '.join(counts)}</p>" if counts else ""
    engine = ""
    if source["engine"]:
        config = json.dumps(source["engine"], ensure_ascii=False, sort_keys=True, indent=2)
        engine = (
            f"<details><summary>{name} · 引擎与模型配置</summary><pre>{_text(config)}</pre></details>"
        )
    return (
        f"<li><strong>{name} · {state}</strong>　{_value(source['reason'])}{scope}{metrics}{engine}</li>"
    )


def _sources(sources, heading):
    if not sources:
        return '<p class="warn">未测 · 没有采样记录</p>'
    states = "　".join(f"<span>{_SOURCES[s['source']]} · {_STATES[s['status']]}</span>" for s in sources)
    return (
        f'<details><summary aria-describedby="{heading}">采样与模型　{states}</summary>'
        f"<ul>{''.join(map(_source, sources))}</ul></details>"
    )


def _item(item, heading):
    label = _GROUPS[item["status"]][0]
    tone = "warn" if item["status"] in ("ambiguous", "unavailable") else "note"
    evidence = "、".join(map(_value, item["original_evidence"])) or "未记录"
    candidates = "".join(
        _candidate(candidate, f"{heading}-{i}") for i, candidate in enumerate(item["candidates"], 1)
    )
    return f"""
    <section>
      <div class="line"><h3 id="{heading}">{_value(item["path"])}</h3>
        <strong class="{tone}">{label}</strong></div>
      <div class="versions">
        <div><strong>原复核理由</strong>　{_value(item["original_reason"] or "未记录")}
          <p>既有证据　{evidence}</p></div>
        <div><strong>原计划去向</strong><p>{_value(item["target"] or "未确定")}</p></div>
      </div>
      <p class="result">追加线索　{_value(item["reason"])}</p>
      <div class="candidates">{candidates}</div>
      {_sources(item["sources"], heading)}
    </section>"""


def _groups(items):
    if not items:
        return "", "<section><h2>本次没有待复核文件</h2></section>"
    groups = {key: [] for key in _GROUPS}
    for item in items:
        groups[item["status"]].append(item)
    links, sections = [], []
    for key, (label, advice) in _GROUPS.items():
        group = groups[key]
        title = f"{label} · {len(group):,} 份"
        if group:
            links.append(f'<a href="#{key}">{title}</a>')
            sections.append(f'<h2 id="{key}" tabindex="-1">{title}</h2><p>{advice}</p>')
            sections.extend(_item(item, f"{key}-{i}") for i, item in enumerate(group, 1))
        else:
            links.append(f"<span>{title}</span>")
    nav = f'<nav class="trend" aria-label="跳转到复核文件">{"".join(links)}</nav>'
    return nav, "".join(sections)


def _guide(report):
    command = "reelnester clues --config library.toml --replay " + report["id"]
    return f"""
    <section id="guide" tabindex="-1">
      <h2>核对与重放</h2>
      <ol>
        <li>按命中时间回看原片。对白提到其他作品、预告片或错配字幕都可能造成误报。</li>
        <li>对照演职员表和可靠资料，核实片名、年份和本地目录提供的作品编号，排除同名作品与翻拍版。</li>
        <li>逐项核实季集和剪辑版。仅在独立查证后按《使用指南》处理并重新预览，存疑时保留复核。</li>
      </ol>
      <details><summary>证据标识与离线重放</summary>
        <p>策略　{_value(report["policy"])}</p>
        <p>扫描　{_value(report["scan_id"])}</p>
        <p>计划　{_value(report["plan_id"])}</p>
        <p>证据　{_value(report["evidence_id"])}</p>
        <p>复制命令，使用保存的证据重放本次结果。</p>
        {_command("离线重放命令", command)}
      </details>
    </section>"""


def render(report: dict) -> str:
    """Present frozen clues without reading media or updating the plan."""
    nav, results = _groups(report["items"])
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; base-uri 'none'; form-action 'none'; style-src {_policy(_CSS)}">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>本地识别线索 · ReelNester</title>
<style>{_CSS}</style>
</head>
<body>
<header><div class="wrap line">
  <div class="brand"><svg viewBox="0 0 36 36" width="30" height="30" aria-hidden="true">
    <rect width="36" height="36" rx="9" fill="#116553"/>
    <path fill="white" d="M7 8h22v20H7z"/>
    <path fill="#116553" d="M9 10h3v3H9zm0 6h3v4H9zm0 7h3v3H9zm15-13h3v3h-3zm0 6h3v4h-3zm0 7h3v3h-3zM15 13l7 5-7 5z"/>
  </svg>ReelNester</div>
  <a href="#guide">核对与重放</a>
  <a href="#overview">返回汇总 ↑</a>
</div></header>
<main class="wrap" id="overview" tabindex="-1">
  <div class="line"><h1>本地识别线索</h1><strong class="note">离线只读 · 私密</strong></div>
  <p>模型猜测不能单独触发归档。不会自动推断季集或剪辑，不会修改原计划或移动文件。</p>
  <p>报告含片名、路径和命中短语，请勿公开。</p>
  <p class="total">待复核文件 · {len(report["items"]):,} 份</p>
  {nav}
  {results}
  {_guide(report)}
  <footer lang="en">This product uses the TMDB API but is not endorsed or certified by TMDB.</footer>
</main>
</body></html>"""


_CSS = (
    _PICTURE_CSS
    + """
.result,.candidate{margin-top:12px}
.candidates{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr));column-gap:14px}
.candidate{border-left:3px solid #a6c8bd;padding-left:12px}
.candidate h4{margin:0;font-size:15px}
.match span,summary span{display:inline-block;max-width:100%}
.match span{color:var(--green);font-variant-numeric:tabular-nums}
ul{padding:0;list-style:none;margin:0}
pre{white-space:pre-wrap;background:#f4f7f6;padding:10px;border-radius:7px;margin:0}
"""
)
