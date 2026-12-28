"""Freeze selected pairs and replay their eligibility and playback restrictions offline."""

from pathlib import Path

from . import avmatch, layout, policy_rules, quality

PROFILE = "H.264、8 bit SDR、至多 1920×1080、至少一条 AAC 双声道正片音轨"
_PREFERENCES = {
    "picture": "画质优先",
    "space": "空间优先",
    "original": "原盘优先",
    "compatibility": "播放兼容性优先",
    "language": "语言优先",
}
_CONTENT = {
    "transcode": "多段音画匹配，疑似同内容转码",
    "exact": "内容字节一致，无需画质判优",
    "intro": "片头不同",
    "tail": "片尾或时长不同",
    "partial": "仅部分片段匹配",
    "cut": "剪辑不同",
    "different": "音画内容不同",
    "uncertain": "音画匹配证据不足",
}


def _title(media, path):
    if not media:
        return Path(path).name
    title = f"{media['name']} ({media['year']})"
    if media["episode"] is not None:
        title += f" · S{media['season']:02}E{media['episode']:02}"
    return title


def _pair(index, plan, bundle, paths, evidence, primary):
    entries = [plan["entries"][p] for p in paths]
    media = [entry.get("media") for entry in entries]
    group = plan["selections"][primary] if primary else {}
    rule = plan.get("policy", {}).get("rules")
    probes = bundle["quality"]["probes"]
    streams = [probes.get(path, {}) for path in paths]
    slots = [layout._slot(item) if item else None for item in media]
    preference, locked = "best-v1", False
    if primary and slots[0] and policy_rules.applies(rule, slots[0][0]):
        preference = rule["preference"]
        if preference != "picture" and all(map(quality._usable, streams)):
            leaders, _ = quality._preferred({p: probes[p] for p in paths}, rule, index["rows"])
            locked = set(leaders) == {primary}
    files = bundle.get("content", {}).get("files", {})
    return dict(
        left=paths[0],
        right=paths[1],
        title=_title(media[0], paths[0]),
        targets=[entry["target"] for entry in entries],
        primary=primary,
        primary_target=group.get("primary_target", ""),
        baseline_reason=group.get("reason", ""),
        edition=group.get("edition", ""),
        preference=_PREFERENCES.get(preference, "技术参数优先"),
        locked=locked,
        slots=slots,
        probes=streams,
        files=[files.get(p, {}) for p in paths],
        comparison=evidence,
        headers=[],
        windows=[],
    )


def collect(index, plan, bundle):
    """Intersect actual two-version selections with direct #6 pairs. Never infer transitive matches."""
    selected, larger = {}, []
    for primary, group in sorted(plan["selections"].items()):
        paths = sorted(group["members"])
        if len(paths) == 2:
            selected[tuple(paths)] = primary
        else:
            larger.append(dict(primary=primary, members=paths, reason=group["reason"]))
    evidence = plan.get("content", {})
    comparisons = {(p["left"], p["right"]): p for p in evidence.get("pairs", [])}
    keys = sorted(selected.keys() | comparisons.keys(), key=lambda k: (k not in selected, k))
    return dict(
        plan_id=plan["plan_id"],
        scan_id=plan["scan_id"],
        evidence_id=plan["evidence_id"],
        compared=bool(evidence),
        limited=evidence.get("limited", False),
        larger=larger,
        pairs=[_pair(index, plan, bundle, k, comparisons.get(k), selected.get(k)) for k in keys],
    )


def anchors(pair):
    """Select only the three disjoint interior anchors. Offsets are right time minus left time."""
    record = pair["comparison"]
    if not record:
        return [], "没有这两个版本的直接音画比对证据"
    if record["cut_conflict"]:
        return [], "剪辑标签冲突"
    verdict = record["verdict"]
    if verdict != "transcode":
        return [], _CONTENT[verdict]
    a, b = pair["slots"]
    if not pair["primary"] or not a or a != b:
        return [], "不属于同一已核作品、季集和剪辑的双版本选版组"
    if record["cuts"] != [pair["edition"]] * 2:
        return [], "音画证据与已核剪辑不符"
    if record["file"] != "different" or not all(
        f.get("state") == "ok" and f.get("native") and f.get("identity") for f in pair["files"]
    ):
        return [], "缺少本地原件的文件身份"
    av = record.get("av", {})
    if avmatch.classify(av) != "transcode" or len(av["windows"]) != 5:
        return [], "没有完整的五段同内容音画证据"
    anchors = av["windows"][1:-1]
    for window in anchors:
        for side, length in enumerate(av["seconds"]):
            start = window["start"] + side * window["offset"]
            if start < length * 0.18 or start + window["duration"] > length * 0.82:
                return [], "对齐片段落入片头或片尾排除区"
    return anchors, ""


def restriction(pair):
    """Screen frozen observations before any optional full-size picture decoding."""
    streams = pair["probes"]
    if not all(map(quality._usable, streams)):
        return "版本技术参数不完整"
    if [v["seconds"] for v in streams] != pair["comparison"]["av"]["seconds"]:
        return "音画证据与选版时长不一致"
    if not all(v.get("hdr") == "SDR" for v in streams):
        return "动态范围未知或含 HDR，未校准至同一显示环境"
    a, b = streams
    if any(v["width"] > 7680 or v["height"] > 4320 for v in streams):
        return "超出 7680×4320 采样范围"
    x, y = a["width"] * b["height"], a["height"] * b["width"]
    if abs(x - y) > min(x, y) * 0.01:
        return "宽高比差异超过 1%，无法排除裁切"
    return ""


def header_error(headers):
    for stream in headers:
        if stream.get("error"):
            return stream["error"]
    if len(headers) != 2:
        return "未核实双方主视频流"
    if headers[0] != headers[1]:
        return "视频传递特性或信号范围不同"
    return ""


def version(item):
    match, reason = quality.compatibility(item)
    return dict(
        spec=quality.summary(item) if quality._usable(item) else "未取得可靠的流信息",
        compatible={True: "匹配", False: "未匹配", None: "未测"}[match],
        compatibility_reason=reason,
    )
