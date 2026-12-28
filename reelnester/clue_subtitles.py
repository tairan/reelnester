"""Read exactly one selected SubRip track or its uniquely associated sidecar."""

import hashlib
import subprocess

from . import clue_engines, companions, planner, subtitle_media, subtitle_text, subtitles
from .resolve import resolve
from .signals import disc_members


def owners(rows, signals, bundle, plan):
    decisions = resolve(signals, bundle["facts"])
    protected = disc_members(rows) | set(bundle.get("policy_holds", {}))
    sources = companions.subtitle_sources(rows, excluded=protected, decisions=decisions)
    blocked = planner._subtitle_blocks(sources, plan.get("subtitles"))
    return {p: info for p, info in sources.items() if info["owner"] and p not in blocked}


def inspect(root, rows, plan, sources, path, track, video):
    external = isinstance(track, str)
    record = dict(
        source="subtitle",
        scopes=[track if external else f"内封轨道 {track}"],
        engine={},
        observations=[],
        status="unsupported",
        sample_bytes=0,
    )
    prior = plan.get("subtitles", {}).get("external", {}).get(track, {})
    if external:
        if track not in sources or sources[track]["owner"] != path:
            return dict(record, reason="外挂字幕归属不唯一、与所选视频不符或已有否决证据")
    elif not any(t["index"] == track and t["codec"] in ("subrip", "srt") for t in video["tracks"]):
        return dict(record, reason="指定的全局轨号不是内封 SubRip 字幕")
    if not external and not clue_engines.available("ffmpeg"):
        return dict(record, status="unavailable", reason="内封字幕需要已安装并可直接调用的 FFmpeg")
    try:
        data = (
            subtitle_media.read_external(root, track, rows[track], native=True)
            if external
            else subtitle_media.read_stream(root / path, track)
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return dict(record, status="unavailable", reason="字幕读取失败、超时或超出上限")
    record["sample_bytes"] = len(data)
    checksum = hashlib.sha256(data).hexdigest()
    if prior.get("sha256", checksum) != checksum:
        raise ValueError("subtitle differs from the approved preview")
    try:
        encoding, cues = subtitle_text.parse(data, ".srt")
    except ValueError:
        return dict(record, reason="字幕缺少可核实的正文或时间轴")
    if max(end for _, end, _ in cues) > video["duration_ms"]:
        return dict(record, reason="字幕事件超出视频轨时长")
    if external:
        tags = companions.subtitle_tags(track, sources[track]["language_suffix"])
        if subtitles._language_conflict(list(companions.languages(tags)), cues):
            return dict(record, reason="外挂字幕标注与正文语言冲突")
    record["engine"] = dict(
        name="SubRip",
        encoding=encoding,
        content_sha256=checksum,
        settings=dict(format="srt", stream=track if not external else "external"),
    )
    note = "唯一归属，未独立验证对白同步" if external else "仅提取指定内封字幕"
    observations = [
        dict(stream=track, at_ms=t, text=subtitle_text._MARKUP.sub(" ", text)) for t, _, text in cues
    ]
    return dict(record, status="ok", reason=note, observations=observations)
