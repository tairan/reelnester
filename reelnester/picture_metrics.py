"""No-reference luminance measurements. Samples and scene sketches stay in memory."""

import statistics
from itertools import combinations, pairwise


def sketch(frame, width, height):
    """Average 32 x 18 cells before testing motion, so grain alone is not movement."""
    xs = [i * width // 32 for i in range(33)]
    ys = [i * height // 18 for i in range(19)]
    return [
        sum(sum(frame[t * width + x : t * width + x2]) for t in range(y, y2)) / ((x2 - x) * (y2 - y))
        for y, y2 in pairwise(ys)
        for x, x2 in pairwise(xs)
    ]


def check(scenes, history):
    changes, clips = [], []
    for frames, previous in zip(scenes, history, strict=True):
        if any(statistics.mean(f) < 15 or statistics.pstdev(f) < 8 for f in frames):
            return "黑场或画面变化范围过小"
        if any(statistics.correlation(a, b) >= 0.999 for a, b in combinations(frames, 2)):
            return "静帧或重复画面"
        movement = []
        for a, b in pairwise(frames):
            delta = [y - x for x, y in zip(a, b)]
            if statistics.mean(map(abs, delta)) < 1.5:
                return "静帧或活动不足"
            movement.extend(delta)
        clip = sum(frames, [])
        for prior in previous:
            n = min(len(clip), len(prior))
            if statistics.correlation(clip[:n], prior[:n]) >= 0.995:
                return "与已采窗口画面重复"
        changes.append(movement)
        clips.append(clip)
    if (
        min(statistics.correlation(a, b) for a, b in zip(*scenes)) < 0.96
        or statistics.correlation(*changes) < 0.75
    ):
        return "画面或运动未对齐"
    for previous, clip in zip(history, clips, strict=True):
        previous.append(clip)
    return ""


def _lines(data, width):
    """Sample both axes, keeping the native pixel step along each line."""
    height = len(data) // width
    for y in range(0, height, max(1, height // 40)):
        yield data[y * width : y * width + width]
    for x in range(0, width, max(1, width // 40)):
        yield data[x::width]


def _blocks(native, width):
    # A regular excess at 8-pixel boundaries can indicate blocking. Limit the weight of strong edges.
    phases = [0] * 8
    count = 0
    for line in _lines(native, width):
        count += len(line) - 1
        for i, (a, b) in enumerate(pairwise(line), 1):
            phases[i % 8] += min(abs(a - b), 20)
    # A few aligned bars in a flat crop should not count as dense block boundaries.
    return 8 * phases[0] / max(sum(phases), 0.75 * count)


def _metrics(frame, width, height):
    grid, native = frame[: width * height], frame[width * height :]
    power = coarse = texture = noise = quiet = halo = strong = clipped = count = 0
    for row in _lines(grid, width):
        for a, b, c, d, e, f in zip(row, row[1:], row[2:], row[3:], row[4:], row[5:]):
            count += 1
            clipped += c <= 1 or c >= 254
            # Compare energy at distances 1 and 5, and separately count above-floor detail.
            step = d - c
            if abs(step) > 12:
                texture += abs(step) - 12
                power += (abs(step) - 12) ** 2
            if abs(a - f) > 12:
                coarse += (abs(a - f) - 12) ** 2
            # Opposite slopes around strong edges can indicate sharpening.
            if abs(step) >= 24:
                strong += 1
                for slope in (c - a, f - d):
                    if step * slope < 0:
                        halo += min(abs(slope), 24)
            if abs(a - f) <= 8 and abs(b - e) <= 8:
                quiet += 1
                noise += min(12, abs(c - b), abs(c - d))
    return dict(
        focus=power / max(coarse, 1),
        texture=texture / count,
        noise=noise / max(quiet, 1),
        halo=halo / max(strong, 1),
        clipped=clipped / count,
        block=_blocks(native or grid, width),
    )


def describe(frames, width, height):
    rows = [_metrics(frame, width, height) for frame in frames]
    return {k: round(statistics.median(row[k] for row in rows), 5) for k in rows[0]}
