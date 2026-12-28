"""Stream Matroska packet evidence without retaining payloads or whole movie timelines."""

import hashlib
import heapq
import re
import subprocess
from contextlib import closing
from fractions import Fraction
from pathlib import Path

from .media_process import chunks
from .tree import require

_TIMEOUT = 3600
_FRAME = re.compile(rb"stream_index=(\d+)[|]pts=(-?\d+)[|]nb_samples=(\d+)")
_PACKET = re.compile(
    rb"stream_index=(\d+)[|]pts=(-?\d+)[|]duration=(\d+)[|]size=(\d+)[|]data_hash=SHA256:([0-9a-f]{64})"
    rb"(?:[|]side_datum/skip_samples:skip_samples=(\d+)[|]side_datum/skip_samples:discard_padding=(\d+))?"
)


def _lines(path, *fields):
    args = [
        "ffprobe",
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        "matroska,webm",
        "-threads",
        "1",
        *fields,
        "-of",
        "compact=p=0:nk=0",
        str(path.absolute()),
    ]
    tail = b""
    with closing(chunks(args, timeout=_TIMEOUT)) as output:
        for chunk in output:
            rows = (tail + chunk).split(b"\n")
            tail = rows.pop()
            require(len(tail) <= 1024, "媒体包记录过长")
            yield from rows
    require(not tail, "媒体包读取不完整")


def _rate(value):
    try:
        rate = Fraction(value)
    except (TypeError, ValueError, ZeroDivisionError):
        raise ValueError("视频帧率缺失或无效") from None
    require(rate > 0, "视频帧率必须为正")
    return rate


class _Track:
    def __init__(self, stream):
        self.kind = stream["type"]
        require(stream["time_base"] == "1/1000", "仅支持毫秒时间基")
        self.sample_rate = stream.get("sample_rate", 0)
        self.payload = hashlib.sha256()
        self.timing = hashlib.sha256()
        self.count = self.size = self.samples = 0
        self.start = self.end = self.last = self.padding = 0
        if self.kind == "video":
            self.rate = _rate(stream.get("avg_frame_rate"))
            require(self.rate == _rate(stream.get("r_frame_rate")), "视频帧率不一致")
            self.pending = []
            self.frames = 0
            self.pts = hashlib.sha256()

    def _present(self):
        # Compare each presentation time to the original rational clock. Rounding
        # to whole milliseconds per frame would accumulate drift at e.g. 23.976.
        pts, duration = heapq.heappop(self.pending)
        if not self.frames:
            self.start = pts
        n, step = self.rate.numerator, 1000 * self.rate.denominator
        require(
            abs((pts - self.start) * n - self.frames * step) < n and abs(duration * n - step) < n,
            "视频变帧、缺帧或时间戳漂移",
        )
        self.end = pts + duration
        self.pts.update(f"{pts}\n".encode())
        self.frames += 1

    def add(self, pts, duration, size, digest, skip, padding):
        require(duration > 0 and size > 0, "媒体包时长或大小无效")
        require(self.kind == "audio" or not (skip or padding), "非音频包存在裁剪信息")
        if self.kind == "video":
            # Hash the coded order as read. Only the separate presentation clock
            # is reordered, with a bounded window to accommodate B-frames.
            heapq.heappush(self.pending, (pts, duration))
            if len(self.pending) > 32:
                self._present()
        elif self.kind == "audio":
            if self.count:
                require(
                    not skip and not self.padding and pts > self.last and abs(pts - self.end) <= 1,
                    "音轨包间断或时间戳回跳",
                )
            else:
                require(self.sample_rate > 0, "缺少音频采样率")
                self.start = pts + round(skip * 1000 / self.sample_rate)
                require(self.start <= pts + duration + 1, "音轨预卷超出首包")
            # FFprobe's Matroska duration already excludes final discard padding.
            self.end = pts + duration
            self.padding = padding
        else:
            require(not self.count or pts >= self.last, "字幕事件时间回跳")
            if not self.count:
                self.start = pts
            self.end = max(self.end, pts + duration)
        self.last = pts
        self.count += 1
        self.size += size
        # Each lower-case SHA-256 hex digest is exactly 64 bytes.
        self.payload.update(digest)
        self.timing.update(f"{pts},{duration},{skip},{padding}\n".encode())

    def audio_frame(self, pts, count):
        require(self.kind == "audio" and count > 0 and self.count, "音频帧缺失或无法匹配")
        if not self.samples:
            require(abs(pts - self.start) <= 1, "音频预卷与实际起点不一致")
            self.start = pts
        # Check against the first decoded sample, never a sum of packet durations
        # rounded to milliseconds. Even 1 ms per packet could hide a drifting dub.
        require(
            abs((pts - self.start) * self.sample_rate - self.samples * 1000) <= self.sample_rate,
            "音轨时间戳偏离采样时钟",
        )
        self.samples += count

    def finish(self):
        require(self.count, "轨道没有可验证的媒体包")
        result = dict(
            type=self.kind,
            packet_count=self.count,
            payload_bytes=self.size,
            packet_sha256=self.payload.hexdigest(),
            timing_sha256=self.timing.hexdigest(),
        )
        if self.kind == "video":
            while self.pending:
                self._present()
            result.update(frame_rate=str(self.rate), pts_sha256=self.pts.hexdigest())
        elif self.kind == "audio":
            # The end uses two rounded fields (last PTS and duration).
            require(
                self.samples
                and abs((self.end - self.start) * self.sample_rate - self.samples * 1000)
                <= 2 * self.sample_rate,
                "音频结尾与采样时钟不一致",
            )
            result["sample_count"] = self.samples
        require(self.end > self.start, "轨道没有有效播放时长")
        return dict(result, start_ms=self.start, end_ms=self.end)


def _video(records):
    videos = [track for track in records if track["type"] == "video"]
    require(len(videos) == 1, "需要唯一视频轨")
    return videos[0]


def measure(path: Path, streams: list[dict]) -> list[dict]:
    """Return index-ordered, remap-independent evidence for one local file."""
    streams = sorted(streams, key=lambda stream: stream["index"])
    require([s["index"] for s in streams] == list(range(len(streams))), "流号不连续")
    _video(streams)
    require(any(s["type"] == "audio" for s in streams), "缺少音轨")
    require(
        all(
            s["type"] in {"audio", "video"} or (s["type"] == "subtitle" and s["codec"] == "subrip")
            for s in streams
        ),
        "不支持的轨道",
    )
    tracks = [_Track(stream) for stream in streams]
    try:
        packets = _lines(
            path,
            "-show_packets",
            "-show_entries",
            "packet=stream_index,pts,duration,size,data_hash:packet_side_data=skip_samples,discard_padding",
            "-show_data_hash",
            "sha256",
        )
        with closing(packets) as rows:
            for row in rows:
                match = _PACKET.fullmatch(row) if len(row) <= 1024 else None
                require(match, "媒体包证据缺失或格式无效")
                index, pts, duration, size, digest, skip, padding = match.groups(b"0")
                index = int(index)
                require(index < len(tracks), "媒体包轨道与文件头不一致")
                tracks[index].add(int(pts), int(duration), int(size), digest, int(skip), int(padding))
        # Restrict decoding to audio. FFprobe applies skip samples and final padding.
        frames = _lines(
            path,
            "-select_streams",
            "a",
            "-show_frames",
            "-show_entries",
            "frame=stream_index,pts,nb_samples:frame_side_data=",
        )
        with closing(frames) as rows:
            for row in rows:
                match = _FRAME.fullmatch(row) if len(row) <= 1024 else None
                require(match, "音频帧证据缺失或格式无效")
                index, pts, count = map(int, match.groups())
                require(index < len(tracks), "音频帧轨道与文件头不一致")
                tracks[index].audio_frame(pts, count)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("无法完成本地媒体包检查") from None
    result = [track.finish() for track in tracks]
    video = _video(result)
    for track in result:
        if track["type"] == "audio":
            require(
                all(abs(track[k] - video[k]) <= 50 for k in ("start_ms", "end_ms")),
                "音画首尾偏差超过 50 毫秒",
            )
        elif track["type"] == "subtitle":
            require(
                video["start_ms"] <= track["start_ms"] and track["end_ms"] <= video["end_ms"],
                "字幕事件超出视频范围",
            )
    return result


def compare(left: list[dict], right: list[dict]) -> None:
    """The two encodes may differ, but all presentation timestamps must match."""
    a, b = _video(left), _video(right)
    require(
        _rate(a.get("frame_rate")) == _rate(b.get("frame_rate"))
        and all(
            a.get(k) is not None and a[k] == b.get(k)
            for k in ("packet_count", "pts_sha256", "start_ms", "end_ms")
        ),
        "两版视频帧率、帧数或逐帧显示时间不一致",
    )
