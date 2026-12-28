"""Read inventory-bound subtitles. Only track metadata can enter a frozen observation."""

import json
import os
import re
import selectors
import subprocess
import time
from pathlib import Path

from . import filematch, probe, subtitle_text
from .tree import require

_MAX_BYTES = 8 * 1024 * 1024
_TEXT = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}
_IMAGE = {"dvd_subtitle", "dvb_subtitle", "hdmv_pgs_subtitle", "xsub"}
_INPUT = ["-v", "error", "-protocol_whitelist", "file", "-format_whitelist", probe.FORMATS]
_FIELDS = (
    "format=format_name:stream=index,codec_name,codec_type,duration:stream_tags=language,DURATION"
    ":stream_disposition=attached_pic,still_image,timed_thumbnails,default,forced,hearing_impaired"
)


def read_external(root: Path, path: str, row: dict, *, native: bool) -> bytes:
    """Check the actual descriptor as well as the original name, including on a mirror."""
    require(root is not None, "missing subtitle reader")
    before = filematch.identity(root, path, row, native=native)
    require(0 < before[2] <= _MAX_BYTES, "invalid subtitle size")
    fd = os.open(root / path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        require(filematch._key(os.fstat(fd)) == before, "subtitle replaced")
        data = stream.read(before[2] + 1)
        require(len(data) == before[2] and filematch._key(os.fstat(fd)) == before, "subtitle changed")
    require(filematch.identity(root, path, row, native=native) == before, "subtitle replaced")
    return data


def _capture(args, *, limit, timeout):
    """Bound stdout while reading it. With -v error any stderr invalidates the whole result."""
    deadline = time.monotonic() + timeout
    data = bytearray()
    with (
        selectors.DefaultSelector() as pipes,
        subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as proc,
    ):
        try:
            pipes.register(proc.stdout, selectors.EVENT_READ)
            pipes.register(proc.stderr, selectors.EVENT_READ)
            while pipes.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(args[0], timeout)
                for key, _ in pipes.select(remaining):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        pipes.unregister(key.fileobj)
                        continue
                    require(key.fileobj is proc.stdout, "media tool reported errors")
                    require(len(data) + len(chunk) <= limit, "media output exceeded limit")
                    data.extend(chunk)
            require(proc.wait(timeout=max(0, deadline - time.monotonic())) == 0, "media tool failed")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    return bytes(data)


def _duration(video, container):
    """Only trust a video-specific clock. A subtitle can extend the container's duration."""
    formats = set(container.split(","))
    if formats & {"matroska", "webm"}:
        raw = video.get("tags", {}).get("DURATION", "")
        match = re.fullmatch(r"([0-9]{1,6}):([0-5][0-9]):([0-5][0-9])(?:\.([0-9]{1,9}))?", raw)
        if not match:
            return 0
        seconds = int(match[1]) * 3600 + int(match[2]) * 60 + int(match[3])
        fraction = match[4]
    elif formats & {"mov", "mp4"}:
        match = re.fullmatch(r"([0-9]{1,9})(?:\.([0-9]{1,9}))?", str(video.get("duration", "")))
        if not match:
            return 0
        seconds, fraction = int(match[1]), match[2]
    else:
        return 0
    return seconds * 1000 + int(((fraction or "") + "000")[:3])


def _track(stream):
    codec = probe._codec(stream) or "unknown"
    language = stream.get("tags", {}).get("language", "")
    if not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8}){0,4}", language):
        language = "und"
    if codec in _IMAGE:
        status, reason = "image", "图形字幕仅记录轨道信息"
    elif codec in _TEXT:
        status, reason = "unavailable", "尚未取得完整字幕"
    else:
        status, reason = "unsupported", "不支持的字幕编码"
    return dict(
        index=stream["index"],
        codec=codec,
        language=language,
        forced=probe._marked(stream, "forced"),
        sdh=probe._marked(stream, "hearing_impaired"),
        default=probe._marked(stream, "default"),
        status=status,
        reason=reason,
    )


def _probe(video):
    args = [
        "ffprobe",
        *_INPUT,
        "-probesize",
        "262144",
        "-analyzeduration",
        "500000",
        "-show_entries",
        _FIELDS,
        "-of",
        "json",
        str(video),
    ]
    data = json.loads(_capture(args, limit=512 * 1024, timeout=16))
    streams = data.get("streams")
    require(
        isinstance(streams, list)
        and all(type(s.get("index")) is int and s["index"] >= 0 for s in streams)
        and len({s["index"] for s in streams}) == len(streams),
        "invalid stream indices",
    )
    videos = [
        s
        for s in streams
        if s.get("codec_type") == "video"
        and not probe._marked(s, "attached_pic", "timed_thumbnails", "still_image")
    ]
    tracks = [_track(s) for s in streams if s.get("codec_type") == "subtitle"]
    duration = (
        _duration(videos[0], data.get("format", {}).get("format_name", "")) if len(videos) == 1 else 0
    )
    if not duration:
        return dict(
            status="unsupported", reason="缺少唯一视频轨或可靠的轨道时长", duration_ms=0, tracks=tracks
        )
    return dict(status="ok", reason="已核实视频轨时长和字幕轨道", duration_ms=duration, tracks=tracks)


def _empty(status, reason):
    return dict(status=status, reason=reason, duration_ms=0, tracks=[]), {}


def inspect_video(root: Path, path: str, row: dict, *, native: bool, read_cues=True):
    """Return a metadata-only observation and separate transient cues keyed by stream index."""
    if root is None:
        return _empty("unavailable", "没有本地视频或镜像")
    changed = _empty("changed", "视频与清单不一致，已丢弃测量")
    try:
        before = filematch.identity(root, path, row, native=native)
    except (ValueError, FileNotFoundError):
        return changed
    except OSError:
        return _empty("unavailable", "无法访问视频")

    def unchanged():
        try:
            return before == filematch.identity(root, path, row, native=native)
        except (OSError, ValueError):
            return False

    video = root / path
    try:
        info = _probe(video)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError):
        return _empty("unavailable", "无法可靠读取轨道信息") if unchanged() else changed
    if not unchanged():
        return changed
    text = [track for track in info["tracks"] if track["codec"] in _TEXT]
    if not read_cues:
        for track in text:
            track.update(status="metadata", reason="没有可关联的外挂文字字幕，仅记录轨道信息")
        return info, {}
    if info["status"] != "ok" or not text:
        return info, {}
    if len(text) > 32:
        info.update(status="unsupported", reason="文字字幕轨道过多，未提取正文")
        return info, {}

    deadline = time.monotonic() + 120
    budget = 32 * 1024 * 1024
    cues = {}
    for track in text:
        index = track["index"]
        args = [
            "ffmpeg",
            "-nostdin",
            "-xerror",
            *_INPUT,
            "-i",
            str(video),
            "-map",
            f"0:{index}",
            "-vn",
            "-an",
            "-dn",
            "-c:s",
            "srt",
            "-f",
            "srt",
            "pipe:1",
        ]
        try:
            remaining = deadline - time.monotonic()
            require(remaining > 0 and budget > 0, "subtitle extraction limit")
            data = _capture(args, limit=min(_MAX_BYTES, budget), timeout=remaining)
        except (OSError, subprocess.SubprocessError, ValueError):
            info.update(status="unavailable", reason="字幕提取失败、超时或超出读取上限")
            return (info, {}) if unchanged() else changed
        if not unchanged():
            return changed
        budget -= len(data)
        try:
            _, parsed = subtitle_text.parse(data, ".srt")
        except ValueError:
            track.update(status="unsupported", reason="字幕时间或正文无法可靠解析")
            continue
        cues[index] = parsed
    # A later extraction failure discards the entire set. Publish ready tracks together.
    for track in text:
        if track["index"] in cues:
            track.update(status="text", reason="已读取时间轴", cue_count=len(cues[track["index"]]))
    return (info, cues) if unchanged() else changed
