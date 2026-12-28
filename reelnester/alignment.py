"""Corroborate a small runtime discrepancy in two verified episodes, offline."""

import array
import math
import statistics
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .probe import _matches

_WINDOWS = (0.18, 0.50, 0.82)
_STEP = 50  # 1 kHz mono, one energy value per 50 ms
_MARGIN = 5


def needs_alignment(short, long):
    return max(30, short / 100) < long - short <= min(120, short * 0.04)


def _samples(path, start, duration):
    # Neither decoded samples nor per-window envelopes leave memory.
    command = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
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
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        "1000",
        "-f",
        "s16le",
        "pipe:1",
    ]
    output = subprocess.run(
        command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=60
    )
    data = array.array("h", output.stdout)
    if data.itemsize != 2 or len(data) < duration * 1000 - 100:
        raise ValueError("truncated audio window")
    return data


def _energy(samples):
    total = 0
    values = [total]
    for value in samples:
        total += value * value
        values.append(total)
    return values


def _envelope(energy, start=0, end=None):
    return [
        math.log1p((energy[i + _STEP] - energy[i]) / _STEP)
        for i in range(start, (end or len(energy) - 1) - _STEP + 1, _STEP)
    ]


def _correlate(reference, search):
    """Locate the energy pattern, then refine the start within one coarse step."""
    a = _envelope(_energy(reference))
    energy = _energy(search)
    b = _envelope(energy)
    n = len(a)

    def similarity(other):
        try:
            return statistics.correlation(a, other)
        except statistics.StatisticsError:
            return -1.0

    _, coarse = max((similarity(b[i : i + n]), i * _STEP) for i in range(len(b) - n + 1))
    low = max(0, coarse - _STEP)
    high = min(len(search) - n * _STEP, coarse + _STEP)
    value, offset = max(
        (similarity(_envelope(energy, i, i + n * _STEP)), i) for i in range(low, high + 1)
    )
    return round(value, 5), round(offset / 1000 - _MARGIN, 3)


def _identity(root, relative, row, native):
    item = root / relative
    if item.is_symlink() or not item.resolve().is_relative_to(root.resolve()):
        raise ValueError("invalid audio source")
    st = item.stat()
    if not _matches(st, row, native):
        raise ValueError("audio source changed")
    return st.st_ino, st.st_size, st.st_mtime_ns


def measure(rows, groups, probes, root: Path, *, native):
    """Only compare two same-episode copies with a small but material time gap."""

    def compare(pair):
        if len(pair) != 2 or not all(
            isinstance(probes.get(p), dict)
            and type(probes[p].get("seconds")) is int
            and probes[p]["seconds"] > 0
            for p in pair
        ):
            return
        shorter, longer = sorted(pair, key=lambda p: probes[p]["seconds"])
        short, long = (probes[p]["seconds"] for p in (shorter, longer))
        if not needs_alignment(short, long):
            return

        def identities():
            return [_identity(root, p, rows[p], native) for p in pair]

        try:
            before = identities()
            values = []
            for part in _WINDOWS:
                start = int(short * part)
                samples = _samples(root / shorter, start, 24)
                search = _samples(root / longer, start - _MARGIN, 24 + long - short + 2 * _MARGIN)
                values.append(_correlate(samples, search))
            if identities() != before:
                return
        except (OSError, ValueError, subprocess.SubprocessError):
            return
        return dict(
            shorter=shorter,
            longer=longer,
            offsets=[o for _, o in values],
            correlations=[c for c, _ in values],
        )

    with ThreadPoolExecutor(2) as pool:
        return [x for x in pool.map(compare, groups) if x]


def supported(shorter, longer, probes, checks):
    a, b = probes[shorter]["seconds"], probes[longer]["seconds"]
    if not needs_alignment(a, b):
        return False
    for check in checks:
        if not isinstance(check, dict) or (check.get("shorter"), check.get("longer")) != (
            shorter,
            longer,
        ):
            continue
        offsets, correlations = check.get("offsets"), check.get("correlations")
        return (
            isinstance(offsets, list)
            and isinstance(correlations, list)
            and len(offsets) == len(correlations) == 3
            and all(type(value) in (int, float) for value in offsets + correlations)
            and all(0.85 <= c <= 1 for c in correlations)
            and max(offsets) - min(offsets) <= 2
            and all(min(abs(o), abs(b - a - o)) <= 2 for o in offsets)
        )
    return False
