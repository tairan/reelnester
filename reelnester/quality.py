"""Pick one primary in a confirmed group. No path allocation or media I/O."""

import re
from dataclasses import dataclass

from .alignment import supported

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


def _metrics(data):
    """Compare like with like. Missing measurements never become a low score."""
    yield "实测画面像素", lambda t: t["width"] * t["height"]
    if all(t.get("hdr") in _RANGES for t in data):
        yield "高动态范围", lambda t: t["hdr"] != "SDR"
    if all(_valid_depth(t.get("bit_depth")) for t in data):
        yield "视频位深", lambda t: t["bit_depth"]
    same_codec = len({t["codec"] for t in data}) == 1
    if same_codec and all(_positive(t.get("video_bitrate")) for t in data):
        yield "同编码视频码率", lambda t: t["video_bitrate"]
    yield "无损音轨", _lossless
    yield "最大音轨声道数", lambda t: max(track["channels"] for track in t["audio"])
    yield "音轨数量", lambda t: len(t["audio"])
    yield "内封字幕数量", lambda t: len(t["subtitles"])
    if same_codec and all(_positive(t.get("bitrate")) for t in data):
        yield "同编码同档总码率", lambda t: t["bitrate"]


def choose(members, incumbents, probes, signals, alignments=()):
    """Duration is a gate, not a bonus. Never discard files based on this order."""
    measurements = {p: probes.get(p, {}) for p in members}
    for p, item in measurements.items():
        if not _usable(item):
            return Choice(None, "版本技术信息、音轨或字幕记录缺失或无效")
        known = signals[p].stream if p in signals else {}
        if any(known.get(k) and known[k] != item[k] for k in ("width", "height", "codec", "seconds")):
            return Choice(None, "版本技术信息与首次探测冲突")
    durations = [t["seconds"] for t in measurements.values()]
    remaining = list(members)
    reasons = []
    if max(durations) - min(durations) > max(30, min(durations) / 100):
        pair = sorted(members, key=lambda p: probes[p]["seconds"])
        if len(pair) != 2 or not supported(*pair, probes, alignments):
            return Choice(None, "版本时长差异过大，需核对剪辑和完整性")
        reasons.append("三段音频偏移一致")
    for name, metric in _metrics(measurements.values()):
        values = {p: metric(measurements[p]) for p in remaining}
        if len(set(values.values())) == 1:
            continue
        best = max(values.values())
        remaining = [p for p in remaining if values[p] == best]
        reasons.append(name)
        if len(remaining) == 1:
            return Choice(remaining[0], "、".join(reasons) + "优先")
    # A missing discriminator or two different codecs cannot establish a tie.
    first = measurements[remaining[0]]
    if any(measurements[p] != first or not _positive(measurements[p].get("bitrate")) for p in remaining):
        return Choice(None, "版本指标不可直接比较")
    winner = min(remaining, key=lambda p: (p not in incumbents, len(p), p))
    tie = "保留已归档路径" if winner in incumbents else "按路径长度及字典序选定主版"
    return Choice(winner, "实测指标并列，" + tie + "，未判定内容相同")
