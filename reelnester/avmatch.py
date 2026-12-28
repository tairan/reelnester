"""Bounded audiovisual observations for review. No decision here establishes byte identity."""

import math
import statistics
import subprocess
from itertools import pairwise
from pathlib import Path

from . import alignment, probe

_PIXELS = 16 * 12
_FPS = 4
_TOLERANCE = 0.25
_AUDIO_MATCH = 0.85


def _frames(path, start, duration):
    count = int(duration * _FPS)
    command = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-threads",
        "1",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpegts,mpeg,asf,rm,flv",
        "-ss",
        str(start),
        "-t",
        str(duration),
        "-i",
        str(path),
        "-map",
        "0:V:0",
        "-an",
        "-sn",
        "-dn",
        "-filter_threads",
        "1",
        "-vf",
        f"fps={_FPS},scale=16:12:flags=area,format=gray",
        "-frames:v",
        str(count),
        "-f",
        "rawvideo",
        "pipe:1",
    ]
    frames = subprocess.run(
        command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=20
    ).stdout
    if len(frames) != count * _PIXELS:
        raise ValueError("truncated frames")
    return frames


def _moving_picture(pixels):
    frames = [pixels[i : i + _PIXELS] for i in range(0, len(pixels), _PIXELS)]
    detail = [frame for frame in frames if statistics.pstdev(frame) >= 5]
    return (
        len(detail) >= 0.75 * len(frames)
        and sum(statistics.correlation(detail[0], frame) < 0.98 for frame in detail) >= len(frames) / 4
    )


def _matched(window):
    return window["audio"] >= _AUDIO_MATCH and window["video"] >= 0.90


def _observe(shorter, longer, start, duration, short, long, reverse, previous):
    # Locate the audio first. Compare video at that same offset, without a separate best-fit search.
    begin = max(0, start - alignment._MARGIN)
    end = min(long - 0.25, start + duration + (long - short) + alignment._MARGIN)
    reference = alignment._samples(shorter, start, duration)
    search = alignment._samples(longer, begin, end - begin)
    peak, relative = alignment._correlate(reference, search)
    # alignment._correlate reports relative to the normal 5 s pre-roll, clipped here near the start.
    index = round((relative + alignment._MARGIN) * 1000)
    if peak < _AUDIO_MATCH:
        # A weak peak is not a time anchor. A different dub can still have the same picture.
        index = round((start - begin) * 1000)
    target = round(begin + index / 1000, 3)
    length = min(len(reference), len(search) - index)
    if length < duration * 1000 - 100:
        raise ValueError("truncated audio")
    envelopes = []
    for samples in (reference[:length], search[index : index + length]):
        envelope = alignment._envelope(alignment._energy(samples))
        if max(map(abs, samples)) < 64 or statistics.pstdev(envelope) < 0.1:
            return {"error": "low_information"}
        envelopes.append(envelope)
    source = _frames(shorter, start, duration)
    other = _frames(longer, target, duration)
    for frames, history in zip((source, other), previous, strict=True):
        if not _moving_picture(frames):
            return {"error": "low_information"}
        if any(statistics.correlation(prior, frames) >= 0.99 for prior in history):
            return {"error": "repeated"}
        history.append(frames)
    left, right = (target, start) if reverse else (start, target)
    return dict(
        start=left,
        duration=duration,
        offset=round(right - left, 3),
        audio=round(statistics.correlation(*envelopes), 5),
        video=round(statistics.correlation(source, other), 5),
    )


def measure(left: Path, right: Path) -> dict:
    """Sample the shorter timeline, reporting offsets as right time minus left time in seconds."""
    record = dict(seconds=[], windows=[], uncertainty="unsampled_intervals")
    try:
        info = [probe.read_sample_info(path) for path in (left, right)]
        if not all(item.get("audio") and item.get("seconds") for item in info):
            return dict(record, error="invalid_media")
        seconds = record["seconds"] = [item["seconds"] for item in info]
        short, long = sorted(seconds)
        if short < 10:
            return dict(record, error="too_short")
        if long - short > 120:
            return dict(record, error="duration_gap")
        reverse = seconds[0] > seconds[1]
        shorter, longer = (right, left) if reverse else (left, right)
        # Allow for rounded container durations at both ends. Keep all five reference windows disjoint.
        duration = min(6, (short - 1) / 5)
        previous = ([], [])
        for i in range(5):
            start = round(0.5 + i * (short - 1 - duration) / 4, 3)
            window = _observe(shorter, longer, start, duration, short, long, reverse, previous)
            if "error" in window:
                return dict(record, error=window["error"])
            record["windows"].append(window)
    except FileNotFoundError:
        return dict(record, error="tool_missing")
    except subprocess.TimeoutExpired:
        return dict(record, error="timeout")
    except (OSError, ValueError, TypeError, AttributeError, OverflowError, subprocess.SubprocessError):
        return dict(record, error="decode_failed")

    hits = [w for w in record["windows"] if _matched(w)]
    if hits:
        record["uncovered_head"] = []
        record["uncovered_tail"] = []
        for side, length in enumerate(seconds):
            positions = [w["start"] + side * w["offset"] for w in hits]
            record["uncovered_head"].append(round(min(positions), 3))
            record["uncovered_tail"].append(round(length - max(positions) - duration, 3))
    return record


def _valid(window, left, right):
    if not isinstance(window, dict) or not all(
        type(window.get(k)) in (int, float) and math.isfinite(window[k])
        for k in ("start", "duration", "offset", "audio", "video")
    ):
        return False
    start, duration = window["start"], window["duration"]
    return (
        1.8 <= duration <= 6
        and 0 <= start <= left - duration
        and 0 <= start + window["offset"] <= right - duration
        and -1 <= window["audio"] <= 1
        and -1 <= window["video"] <= 1
    )


def classify(record) -> str:
    """Replay a sampled observation without opening either file. Transcode is only a candidate."""
    if not isinstance(record, dict) or record.get("error"):
        return "uncertain"
    seconds, windows = record.get("seconds"), record.get("windows")
    if not (
        isinstance(seconds, list)
        and len(seconds) == 2
        and all(type(n) is int and n >= 10 for n in seconds)
        and abs(seconds[1] - seconds[0]) <= 120
        and isinstance(windows, list)
        and 3 <= len(windows) <= 5
        and all(_valid(w, *seconds) for w in windows)
    ):
        return "uncertain"
    gap = seconds[1] - seconds[0]
    short = min(seconds)
    starts = [w["start"] + (w["offset"] if gap < 0 else 0) for w in windows]
    ends = [t + w["duration"] for t, w in zip(starts, windows, strict=True)]
    if (
        starts[0] > 1
        or ends[-1] < short - 1
        or not any(0.25 * short <= (a + b) / 2 <= 0.75 * short for a, b in zip(starts, ends))
        or any(a > b + 0.001 for a, b in zip(ends, starts[1:]))
    ):
        return "uncertain"
    hits = [w for w in windows if _matched(w)]
    if not hits:
        if all(max(w["audio"], w["video"]) < 0.75 for w in windows):
            return "different"
        return "uncertain"
    # The shorter side was sampled disjointly. Do not reuse a matching excerpt on the other side.
    other = [w["start"] + (w["offset"] if gap >= 0 else 0) for w in hits]
    if any(a + w["duration"] > b + 0.001 for w, (a, b) in zip(hits, pairwise(other))):
        return "uncertain"
    offsets = [w["offset"] for w in hits]
    if max(offsets) - min(offsets) > _TOLERANCE:
        # A cut needs support on both sides of one transition, not arbitrary timing drift.
        if gap and hits[0] == windows[0] and hits[-1] == windows[-1]:
            for split in range(2, len(hits) - 1):
                if all(abs(o) <= _TOLERANCE for o in offsets[:split]) and all(
                    abs(o - gap) <= _TOLERANCE for o in offsets[split:]
                ):
                    return "cut"
        return "uncertain"
    if len(hits) < 3:
        return "partial"
    if hits == windows[1:] and all(abs(o - gap) <= _TOLERANCE for o in offsets):
        return "intro"
    if len(hits) != len(windows):
        return "partial"
    if all(abs(o) <= _TOLERANCE for o in offsets):
        return "tail" if gap else "transcode"
    if gap and all(abs(o - gap) <= _TOLERANCE for o in offsets):
        return "intro"
    return "uncertain"
