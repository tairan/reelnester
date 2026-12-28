"""Explain a scoped correction trial without scripting, network or write actions."""

from collections import defaultdict

from .policy_report import _STATUS, _changes, _identity, _value, document

_CATEGORIES = {
    "new_error": "新增误配",
    "regression": "原本正确，现已退化",
    "counterexample": "正确挡住的反例",
    "new_correct": "新增正确归档",
    "unresolved": "仍待复核",
    "known_error": "原有误配",
    "known_correct": "原已正确",
    "related_correct": "附件归属核实",
    "status_only": "仅核实处置状态",
    "excluded": "非独立标注",
}


def _list(items):
    return "<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>"


def _actual(item):
    state = _STATUS[item["status"]]
    identity = _identity(item)
    return f"{state} · {identity}" if identity else state


def _holdout(report):
    if not report["candidate_id"]:
        return "<p>未生成候选，标注和决策差异均未测。</p>"
    groups = defaultdict(list)
    for path, label in sorted(report["labels"].items()):
        expected = label["expected"]
        target = _STATUS[expected["status"]] if "status" in expected else _identity(expected)
        if pair := report["changes"].get(path):
            outcome = f"原计划　{_actual(pair['before'])}<br>候选　{_actual(pair['after'])}"
        else:
            outcome = "维持原计划，符合预期" if label["after"] else "维持原计划，未满足标注"
        groups[label["category"]].append(
            f'{_value(path)}<p>{outcome}</p><p class="muted">预期　{target}</p>'
        )
    parts = []
    for key, title in _CATEGORIES.items():
        items = groups[key]
        if not items and key not in ("new_error", "counterexample", "new_correct"):
            continue
        color = ' class="bad"' if items and key in {"new_error", "regression", "excluded"} else ""
        parts.append(f"<h3{color}>{title} · {len(items):,}</h3>")
        if items:
            parts.append(_list(items))
    return "".join(parts)


def _origins(rule):
    parts = ["<h3>采用的人工校正</h3>"]
    if notes := rule["sources"]:
        parts.append(
            _list(
                f"{_value(path)} · {_value(ref['source'])}"
                f'<p class="muted">文件指纹　<code>{_value(ref["fingerprint"])}</code></p>'
                for path, ref in sorted(notes.items())
            )
        )
    else:
        parts.append("<p>没有符合条件的校正。</p>")
    parts.append(f"<h3>范围内的例外 · {len(rule['exceptions']):,}</h3>")
    for path, ref in sorted(rule["exceptions"].items()):
        kind = "人工排除" if ref.get("manual") else "规则排除"
        parts.append(f"<p>{kind} · {_value(path)} · {_value(ref['reason'])}</p>")
    return "".join(parts)


def _pending(report):
    pending = report["confirmation_required"]
    if not pending:
        return ""
    changes = report["changes"]
    attached = defaultdict(list)
    for source, pair in sorted(changes.items()):
        destination = pair["after"]
        if owner := destination.get("related"):
            attached[owner].append(f"附件　{_value(source)} → {_value(destination['target'])}")
    items = []
    for path in pending:
        after = changes.get(path, {}).get("after")
        target = _value(after["target"]) if after and after.get("primary") else "仍待复核"
        items.append(f"{_value(path)} → {target}")
        items.extend(attached[path])
    return (
        f'<div class="warn"><strong>未核实身份的命中 · {len(pending):,}</strong>'
        "<p>同名异作可能误配。请核对下列原件及去向。每部主视频须单独确认，附件随主视频处理。"
        "存疑时用 <code>--exclude</code> 排除并重测。</p>"
        f"{_list(items)}</div>"
    )


def render(report):
    rule = report["rule"]
    scope = rule["scope"]
    fingerprint = _value(report["fingerprint"])
    if report["ok"]:
        state = "<strong>回测无阻断</strong>"
        instruction = (
            "<p>对上方列出的每部主视频分别追加 <code>--confirm 原始相对路径</code>。"
            "请勿添加附件或其他已标注视频。漏选、重复或多选将拒绝整批启用。</p>"
            if report["confirmation_required"]
            else ""
        )
        guide = (
            '<details class="guide"><summary>核对后如何启用</summary>'
            "<p>请逐项核实未标注的命中和附件归属。确认后，保留原命令的全部参数，追加</p>"
            f"<code>--enable {fingerprint}</code>"
            f"{instruction}"
            "<p>新预览会使旧预检失效。移动文件仍须另行确认。"
            "如需停用，请用原配置和启用后返回的计划 ID 运行 "
            "<code>reelnester feedback --config library.toml --revert PLAN_ID</code>。</p></details>"
        )
    else:
        state = '<strong class="bad">已阻断启用</strong>'
        issues = _list(
            _value(item["reason"]) + (" · " + _value(item["source"]) if item["source"] else "")
            for item in report["blockers"]
        )
        guide = f'<div class="issues"><strong>处理后重新回测</strong>{issues}</div>'
    checks = report["checks"]
    audit = (
        f"已离线重放 · 再次整理额外移动 {checks['projected_moves']:,} · "
        f"缺少查询 {checks['projected_unavailable']:,}"
        if checks
        else "离线重放或再次整理未完成"
    )
    parts = f"""
  <div class="line"><h1>剧集别名回测</h1>{state}</div>
  <p class="rules"><strong>{_value(scope["title"])} → {_value(rule["work"])}</strong>
  <span>第 {scope["season"]} 季 · 集号不变</span><span>{_value(rule["version"])}</span></p>
  <p>限当前库的 {_value(scope["folder"] or "根目录")}，完整文件名须符合
  <code>{_value(scope["pattern"].replace("{episode:02}", "〔两位集号〕"))}</code>。</p>
  <p class="muted">仅对本轮预览有效。本页不会启用规则或移动文件。</p>
  {_pending(report)}
  {guide}
  <nav aria-label="跳转到回测明细">
    <a href="#holdout">独立留出 · {len(report["labels"]):,}</a>
    <a href="#changes">决策变化 · {len(report["changes"]):,}</a>
    <a href="#origins">校正出处 · {len(rule["sources"]):,}</a>
  </nav>
  <section id="holdout"><h2>独立留出</h2>
    {_holdout(report)}
  </section>
  <section id="changes"><h2>决策变化</h2>
    {_changes(report["changes"]) if report["candidate_id"] else "<p>尚未评测</p>"}
  </section>
  <section id="origins"><h2>范围与依据</h2>
    <p class="muted">从 {_value(rule["example"])} 提取 · {len(rule["matches"]):,} 个待核候选</p>
    {_origins(rule)}
    <details><summary>核对报告与计划标识</summary>
    <p>{audit}</p>
    <p>原计划　<code>{_value(report["plan_id"])}</code></p>
    <p>候选　<code>{_value(report["candidate_id"] or "未生成")}</code></p>
    <p>回测指纹　<code>{fingerprint}</code></p>
    </details>
  </section>"""
    return document("剧集别名回测", parts)
