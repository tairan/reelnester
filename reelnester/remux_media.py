"""Inspect and stream-copy one reviewed Matroska pair into an exclusive staging file."""

import json
import os
import re
import stat
from pathlib import Path

from . import probe, remux_packets
from .media_process import capture
from .tree import require

_INPUT = ["-protocol_whitelist", "file", "-format_whitelist", "matroska,webm"]
_FFMPEG = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-abort_on", "empty_output_stream"]
_PROPERTIES = (
    "width,height,pix_fmt,sample_aspect_ratio,color_space,color_range,color_transfer,color_primaries,"
    "channels,channel_layout"
)
_FIELDS = (
    "format=format_name:stream=index,codec_type,codec_name,time_base,r_frame_rate,avg_frame_rate,"
    f"extradata_size,extradata_hash,sample_rate,{_PROPERTIES}"
    ":stream_tags=language,title:stream_disposition:chapter=time_base,start,end:chapter_tags=title"
)
_UNSUPPORTED = {"attached_pic", "still_image", "timed_thumbnails", "dependent", "multilayer", "metadata"}


def _stream(raw, index):
    require(type(raw["index"]) is int and raw["index"] == index, "轨号缺失或重复")
    kind, codec = raw["codec_type"], probe._codec(raw)
    require(codec and kind in ("video", "audio", "subtitle"), "无法完整保留附件或未知轨道")
    require(kind != "subtitle" or codec == "subrip", "合并仅支持内封 SubRip 字幕")
    flags = raw["disposition"]
    require(
        {"default", "forced"} <= flags.keys() and all(v in (0, 1) for v in flags.values()),
        "无法核实轨道标记",
    )
    enabled = sorted(key for key, value in flags.items() if value)
    require(not _UNSUPPORTED.intersection(enabled), "不支持封面、缩略图或依赖轨道")
    tags = raw.get("tags", {})
    language, title = tags.get("language", ""), tags.get("title", "")
    require(
        isinstance(title, str)
        and (language == "" or re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8}){0,4}", language)),
        "无法核实轨道语言或标题",
    )
    extra = raw.get("extradata_hash", "")
    if raw.get("extradata_size"):
        require(re.fullmatch(r"SHA256:[0-9a-f]{64}", extra), "缺少编码参数摘要")
    details = {key: raw[key] for key in _PROPERTIES.split(",") if key in raw}
    return dict(
        index=index,
        type=kind,
        codec=codec,
        language=language,
        title=title,
        default=bool(flags["default"]),
        forced=bool(flags["forced"]),
        disposition=enabled,
        time_base=raw["time_base"],
        r_frame_rate=raw["r_frame_rate"],
        avg_frame_rate=raw["avg_frame_rate"],
        sample_rate=int(raw.get("sample_rate", 0)),
        extradata_hash=extra,
        **details,
    )


def _chapters(records):
    chapters, end = [], 0
    for row in records:
        start, stop = row["start"], row["end"]
        title = row.get("tags", {}).get("title", "")
        require(
            row["time_base"] == "1/1000000000"
            and type(start) is type(stop) is int
            and end <= start < stop
            and isinstance(title, str),
            "章节时间缺失、倒退或重叠",
        )
        chapters.append(dict(start_ns=start, end_ns=stop, title=title))
        end = stop
    return chapters


def catalog(path: Path) -> dict:
    """Keep only stream and chapter evidence. Never persist packet data or subtitle text."""
    args = [
        "ffprobe",
        "-v",
        "error",
        *_INPUT,
        "-show_entries",
        _FIELDS,
        "-show_data_hash",
        "sha256",
        "-of",
        "json=string_validation=fail",
        str(path),
    ]
    data = json.loads(capture(args, limit=2 * 1024 * 1024, timeout=45))
    try:
        require(data["format"]["format_name"] == "matroska,webm", "只支持 MKV")
        streams = [_stream(s, i) for i, s in enumerate(data["streams"])]
        require(
            sum(s["type"] == "video" for s in streams) == 1
            and any(s["type"] == "audio" for s in streams),
            "需要单一视频和至少一条音轨",
        )
        return dict(streams=streams, chapters=_chapters(data["chapters"]))
    except (TypeError, KeyError, AttributeError, OverflowError):
        raise ValueError("无法核实 MKV 轨道或章节信息") from None


def _mapped(proof, field):
    donor = proof["donor"][field]
    return proof["primary"][field] + [donor[i] for i in proof["tracks"]]


def _measure(path, info):
    measurements = remux_packets.measure(path, info["streams"])
    if info["chapters"]:
        video = next(m for m in measurements if m["type"] == "video")
        require(
            info["chapters"][0]["start_ns"] >= (video["start_ms"] - 50) * 1_000_000
            and info["chapters"][-1]["end_ns"] <= (video["end_ms"] + 50) * 1_000_000,
            "章节超出视频时间范围",
        )
    info["measurements"] = measurements


def plan(primary: Path, donor: Path, tracks: list[int]) -> dict:
    """Validate the full mapping and both timelines before offering any write."""
    require(
        tracks and all(type(i) is int and i >= 0 for i in tracks) and len(set(tracks)) == len(tracks),
        "需要不重复的音轨或字幕轨号",
    )
    left, right = catalog(primary), catalog(donor)
    choices = right["streams"]
    require(
        all(i < len(choices) and choices[i]["type"] in ("audio", "subtitle") for i in tracks),
        "所选轨号不是另一版的音轨或字幕",
    )
    proof = dict(primary=left, donor=right, tracks=list(tracks))
    defaults = [s["type"] for s in _mapped(proof, "streams") if s["default"]]
    require(len(defaults) == len(set(defaults)), "同类默认轨道冲突")
    # Localized titles may differ. Only the primary chapters, including their titles, are copied.
    bounds = [[(c["start_ns"], c["end_ns"]) for c in info["chapters"]] for info in (left, right)]
    require(bounds[0] == bounds[1], "两版章节缺失或时间不一致")
    _measure(primary, left)
    _measure(donor, right)
    remux_packets.compare(left["measurements"], right["measurements"])
    return proof


def mux(primary: Path, donor: Path, tracks: list[int], destination: int, proof: dict) -> None:
    """Write only to the caller's newly created, locked descriptor, never reopen its name."""
    require(tracks == proof["tracks"], "所选轨号与确认方案不一致")
    st = os.fstat(destination)
    require(stat.S_ISREG(st.st_mode) and st.st_size == 0, "暂存文件不是空白普通文件")
    args = [*_FFMPEG, "-n", "-copyts"]
    for source in (primary, donor):
        args += [*_INPUT, "-i", str(source)]
    args += ["-map", "0"]
    for track in tracks:
        args += ["-map", f"1:{track}"]
    args += ["-map_metadata", "0", "-map_chapters", "0", "-c", "copy"]
    args += ["-avoid_negative_ts", "disabled", "-default_mode", "passthrough"]
    # Without explicit dispositions FFmpeg can turn the first of two non-default tracks into a default.
    for index, stream in enumerate(_mapped(proof, "streams")):
        args += [f"-disposition:{index}", "+".join(stream["disposition"]) or "0"]
    args += ["-f", "matroska", "-protocol_whitelist", "fd", "-fd", str(destination), "fd:"]
    capture(args, limit=0, timeout=6 * 3600, pass_fds=(destination,))


def verify(destination: Path, proof: dict) -> dict:
    """Re-probe the actual output, compare each mapped track and decode every stream to null."""
    result = catalog(destination)
    expected = [dict(s, index=i) for i, s in enumerate(_mapped(proof, "streams"))]
    require(result["streams"] == expected, "输出轨道、标记或编码参数不一致")
    require(result["chapters"] == proof["primary"]["chapters"], "输出章节与主版不一致")
    _measure(destination, result)
    require(result["measurements"] == _mapped(proof, "measurements"), "输出码流或时序不一致")
    args = [*_FFMPEG, *_INPUT, "-threads", "1", "-i", str(destination)]
    args += ["-map", "0", "-c:s", "srt", "-f", "null", "-"]
    capture(args, limit=0, timeout=12 * 3600)
    return dict(result, decoded=True)
