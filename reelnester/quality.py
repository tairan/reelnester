"""Pick one primary in a confirmed group. No path allocation or media I/O."""

import re
from dataclasses import dataclass

from .alignment import supported
from .policy_rules import language_code

POLICY = "best-v1"
DUPLICATES = "_Review/Duplicates"
_LOSSLESS = {"truehd", "flac", "alac", "mlp", "wavpack"}
_RANGES = ("SDR", "DV", "PQ", "HLG", "HDR10+")


@dataclass(frozen=True)
class Choice:
    winner: str | None
    reason: str


def _positive(value):
    return type(value) is int and value > 0


def _codec(value):
    return (
        isinstance(value, str) and value != "unknown" and bool(re.fullmatch(r"[a-z0-9_]{1,48}", value))
    )


def _language(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[a-z]{2,3}", value))


def _valid_depth(value):
    return type(value) is int and 8 <= value <= 16


def _usable(record):
    """Check every field required by ranking and reporting before selecting a winner."""
    return (
        isinstance(record, dict)
        and all(_positive(record.get(key)) for key in ("seconds", "width", "height"))
        and _codec(record.get("codec"))
        and isinstance(record.get("audio"), list)
        and bool(record["audio"])
        and all(
            isinstance(t, dict)
            and _codec(t.get("codec"))
            and _positive(t.get("channels"))
            and _language(t.get("language"))
            for t in record["audio"]
        )
        and isinstance(record.get("subtitles"), list)
        and all(_language(language) for language in record["subtitles"])
    )


def summary(record):
    video = f"{record['width']}×{record['height']} {record['codec']}"
    if record.get("hdr") in _RANGES:
        video += f" {record['hdr']}"
    if _valid_depth(record.get("bit_depth")):
        video += f" {record['bit_depth']} bit"
    tracks = "、".join(f"{a['codec']} {a['channels']} 声道 {a['language']}" for a in record["audio"])
    rate = record.get("video_bitrate")
    label = f"{rate / 1_000_000:.2f} Mbps" if _positive(rate) else "未知"
    if _positive(record.get("bitrate")):
        label += f"，总码率 {record['bitrate'] / 1_000_000:.2f} Mbps"
    return (
        f"{video}，{record['seconds']} 秒，"
        f"视频码率 {label}，音轨 {tracks}，内封字幕 {len(record['subtitles'])} 条"
    )


def _lossless(item):
    return any(a["codec"] in _LOSSLESS or a["codec"].startswith("pcm_") for a in item["audio"])


def _comparable_rate(items, field):
    return len({t["codec"] for t in items}) == 1 and all(_positive(t.get(field)) for t in items)


# Each optional metric must be comparable across the candidates still tied at that step.
_METRICS = (
    ("实测画面像素", lambda t: t["width"] * t["height"], None),
    (
        "高动态范围",
        lambda t: t["hdr"] != "SDR",
        lambda items: all(t.get("hdr") in _RANGES for t in items),
    ),
    (
        "视频位深",
        lambda t: t["bit_depth"],
        lambda items: all(_valid_depth(t.get("bit_depth")) for t in items),
    ),
    (
        "同编码视频码率",
        lambda t: t["video_bitrate"],
        lambda items: _comparable_rate(items, "video_bitrate"),
    ),
    ("无损音轨", _lossless, None),
    ("最大音轨声道数", lambda t: max(track["channels"] for track in t["audio"]), None),
    ("音轨数量", lambda t: len(t["audio"]), None),
    ("内封字幕数量", lambda t: len(t["subtitles"]), None),
    ("同编码同档总码率", lambda t: t["bitrate"], lambda items: _comparable_rate(items, "bitrate")),
)


def _language_rank(item, priorities):
    tags = {language_code(track["language"]) for track in item["audio"]}
    # An unknown track could improve any rank except the first.
    if None in tags and priorities[0] not in tags:
        return None
    return next((i for i, code in enumerate(priorities) if code in tags), len(priorities))


def compatibility(item):
    """One playback profile for policy selection and read-only diagnostics."""
    if not _usable(item):
        return None, "缺少可靠的视频或音轨记录"
    depth, hdr = item.get("bit_depth"), item.get("hdr")
    limits = []
    if item["codec"] != "h264":
        limits.append("视频编码不是 H.264")
    if item["width"] > 1920 or item["height"] > 1080:
        limits.append("超过 1920×1080")
    if not any(t["codec"] == "aac" and t["channels"] == 2 for t in item["audio"]):
        limits.append("没有 AAC 双声道正片音轨")
    if _valid_depth(depth) and depth != 8:
        limits.append(f"视频为 {depth} bit")
    if hdr in _RANGES and hdr != "SDR":
        limits.append(f"动态范围为 {hdr}")
    if limits:
        return False, "、".join(limits)
    if _valid_depth(depth) and hdr in _RANGES:
        return True, "实测视频及至少一条正片音轨符合兼容偏好"
    return None, "位深或动态范围未知"


def _compatible(item):
    return compatibility(item)[0]


def _preferred(items, rules, rows):
    """Return all leaders, or no candidates if the preference cannot discriminate."""
    preference = rules["preference"]
    if preference == "original":
        # Complete discs are handled as logical objects, never inferred from release tags.
        return {}, "原盘优先，整盘另行核验，本组仅比较独立视频"
    if preference == "language":
        priorities = rules["languages"]
        ranks = {p: _language_rank(item, priorities) for p, item in items.items()}
        if None in ranks.values():
            return {}, "正片音轨语言未知，可能影响排序"
        best = min(ranks.values())
        if best == len(priorities):
            return {}, "正片音轨未命中偏好语言"
        label = f"正片音轨语言 {priorities[best]} 优先（第 {best + 1} 顺位）"
    elif preference == "space":
        ranks = {}
        for p in items:
            row = rows.get(p) if rows is not None else None
            if not isinstance(row, dict) or not _positive(row.get("size")):
                return {}, "空间优先，快照字节数缺失或无效"
            ranks[p] = row["size"]
        best = min(ranks.values())
        label = f"空间优先，快照最小文件 {best} 字节"
    elif preference == "compatibility":
        ranks = {p: _compatible(item) for p, item in items.items()}
        if None in ranks.values():
            return {}, "播放兼容性证据不足"
        if not any(ranks.values()):
            return {}, "无版本满足播放兼容性要求"
        best = True
        label = "播放兼容性优先（H.264、8 bit SDR、至多 1920×1080、AAC 双声道）"
    else:
        raise ValueError("unknown policy preference")
    return {p: item for p, item in items.items() if ranks[p] == best}, label


def choose(members, incumbents, probes, signals, alignments=(), *, rules=None, rows=None):
    """Duration is a gate, not a bonus. Never discard files based on this order."""
    measurements = {p: probes.get(p, {}) for p in members}
    for p, item in measurements.items():
        if not _usable(item):
            return Choice(None, "版本技术信息、音轨或字幕记录缺失或无效")
        known = signals[p].stream if p in signals else {}
        if any(known.get(k) and known[k] != item[k] for k in ("width", "height", "codec", "seconds")):
            return Choice(None, "版本技术信息与首次探测冲突")
    durations = [t["seconds"] for t in measurements.values()]
    reasons = []
    if max(durations) - min(durations) > max(30, min(durations) / 100):
        pair = sorted(members, key=lambda p: probes[p]["seconds"])
        if len(pair) != 2 or not supported(*pair, probes, alignments):
            return Choice(None, "版本时长差异过大，需核对剪辑和完整性")
        reasons.append("三段音频偏移一致")
    # Even an unambiguous preference must not promote a group rejected by best-v1.
    baseline = _picture(measurements, incumbents, reasons.copy())
    if rules is None or baseline.winner is None:
        return baseline
    if rules["preference"] == "picture":
        return Choice(baseline.winner, "画质优先，" + baseline.reason)
    leaders, label = _preferred(measurements, rules, rows)
    if len(leaders) == 1:
        return Choice(next(iter(leaders)), "、".join([*reasons, label]))
    if leaders:
        label += "并列"
    choice = baseline
    if leaders and len(leaders) < len(measurements):
        choice = _picture(leaders, incumbents, reasons)
    return Choice(choice.winner, label + "，回退画质排序，" + choice.reason)


def _picture(remaining, incumbents, reasons):
    for name, metric, comparable in _METRICS:
        if comparable and not comparable(remaining.values()):
            continue
        values = {p: metric(item) for p, item in remaining.items()}
        if len(set(values.values())) == 1:
            continue
        best = max(values.values())
        remaining = {p: item for p, item in remaining.items() if values[p] == best}
        reasons.append(name)
        if len(remaining) == 1:
            return Choice(next(iter(remaining)), "、".join(reasons) + "优先")
    # A missing discriminator or two different codecs cannot establish a tie.
    first = next(iter(remaining.values()))
    if any(item != first or not _positive(item.get("bitrate")) for item in remaining.values()):
        return Choice(None, "版本指标不可直接比较")
    winner = min(remaining, key=lambda p: (p not in incumbents, len(p), p))
    tie = "保留已归档路径" if winner in incumbents else "按路径长度及字典序选定主版"
    return Choice(winner, "实测指标并列，" + tie + "，未判定内容相同")
