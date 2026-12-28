"""Measure three pre-aligned SDR windows. This module never selects or moves files."""

import math
import subprocess
from itertools import pairwise
from pathlib import Path

from . import picture_metrics, probe

METHOD = "无参考 SDR 局部诊断。两侧缩至共同灰度网格（上限 640×360），比较边缘能量比与细节量，检查噪声、过冲、截幅和原生 8 像素块边界。不能证明母版、放大或重编码历史。"
POLICY = "picture-sdr-v1"
BUDGET = "最多 3 窗，每侧每窗居中取 1.5–2 秒、每秒 2 帧，共至多 24 帧。最多 6 次 FFmpeg，解码、滤镜、编码线程各限 1，每次超时 20 秒，另有定位和预读开销。"
_NAMES = ("左版", "右版")


def _frames(path, start, duration, width, height, info, result):
    extra = 0
    filters = "fps=2,format=gray"
    if (info["width"], info["height"]) == (width, height):
        filters += f",scale={width}:{height}:flags=area"
    else:
        # Keep an unscaled centre strip alongside the comparison grid to preserve the block phase.
        extra = min(height, 128)
        filters += (
            f",split[g][n];[g]scale={width}:{height}:flags=area[grid];"
            f"[n]crop={width}:{extra}:floor((iw-ow)/16)*8:floor((ih-oh)/16)*8[native];"
            "[grid][native]vstack"
        )
    count = int(duration * 2)
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-err_detect",
        "explode",
        "-threads",
        "1",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        probe.FORMATS,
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
        filters,
        "-frames:v",
        str(count),
        "-threads",
        "1",
        "-pix_fmt",
        "gray",
        "-f",
        "rawvideo",
        "pipe:1",
    ]
    result["attempts"] += 1
    data = subprocess.run(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=20
    ).stdout
    stride = width * (height + extra)
    result["decoded_frames"] += len(data) // stride
    if len(data) != count * stride:
        raise ValueError("incomplete frames")
    return [data[i : i + stride] for i in range(0, len(data), stride)]


def _observe(result, paths, probes, history):
    width = min(640, *(p["width"] for p in probes))
    height = min(360, *(p["height"] for p in probes))
    if width < 64 or height < 36:
        return "画面分辨率不足"
    clips = []
    for side, (path, info) in enumerate(zip(paths, probes, strict=True)):
        start = round(result["start"] + side * result["offset"], 3)
        clips.append(_frames(path, start, result["duration"], width, height, info, result))
    result["frames"] = len(clips[0])
    scenes = [[picture_metrics.sketch(f, width, height) for f in clip] for clip in clips]
    if reason := picture_metrics.check(scenes, history):
        return reason
    values = [picture_metrics.describe(clip, width, height) for clip in clips]
    result["metrics"] = values
    result["detail"] = f"{width}×{height}，边缘比 / 细节量 / 噪声 / 块边界比，" + "，".join(
        f"{name} {v['focus']:.3f} / {v['texture']:.3f} / {v['noise']:.2f} / {v['block']:.2f}"
        for name, v in zip(_NAMES, values)
    )
    result["ok"] = True
    return "画面和运动已复核"


def measure(left: Path, right: Path, windows: list[dict], probes: list[dict]) -> list[dict]:
    """Use the supplied alignment without independently searching for better-looking frames."""
    if len(windows) > 3:
        raise ValueError("too many windows")
    history = ([], [])
    observed = []
    for window in windows:
        duration = min(2, int(window["duration"] * 2) / 2)
        start = round(window["start"] + (window["duration"] - duration) / 2, 3)
        row = dict(
            start=start,
            duration=duration,
            offset=window["offset"],
            ok=False,
            attempts=0,
            decoded_frames=0,
            frames=0,
            detail="",
        )
        try:
            row["reason"] = _observe(row, (left, right), probes, history)
        except FileNotFoundError:
            row["reason"] = "缺少 FFmpeg"
        except subprocess.TimeoutExpired:
            row["reason"] = "抽帧超时"
        except (OSError, ValueError, subprocess.SubprocessError):
            row["reason"] = "解码失败或抽帧不完整"
        observed.append(row)
    return observed


def _vote(metrics):
    a, b = metrics
    side = int(b["focus"] > a["focus"])
    high, low = metrics[side], metrics[1 - side]
    # Repeating patterns also occur in natural images. Never decide from blocking alone.
    if high["block"] > 2.6 and high["block"] > low["block"] + 0.7:
        return None, "conflict"
    if high["focus"] < low["focus"] * 1.2 + 0.005 or high["texture"] < low["texture"] * 1.18 + 0.02:
        return None, "weak"
    if (
        high["noise"] > low["noise"] + 1.3
        or high["clipped"] > low["clipped"] + 0.002
        or (
            high["halo"] > low["halo"] + 1
            and high["focus"] < 2.8 * low["focus"]
            and high["texture"] < 2.3 * low["texture"]
        )
    ):
        return None, "artifact"
    return side, "detail"


def _valid(measured, probes):
    if len(measured) != 3 or len(probes) != 2:
        return False
    for row in measured:
        if row["ok"] is not True or row["frames"] not in (3, 4) or row["duration"] * 2 != row["frames"]:
            return False
        if len(row["metrics"]) != 2:
            return False
        for v in row["metrics"]:
            for key in ("focus", "texture", "noise", "block", "halo", "clipped"):
                x = v[key]
                if type(x) not in (float, int) or not math.isfinite(x) or x < 0:
                    return False
    for side, info in enumerate(probes):
        starts = [w["start"] + side * w["offset"] for w in measured]
        if starts[-1] - starts[0] < info["seconds"] * 0.25:
            return False
        if not (0 <= starts[0] and starts[-1] + measured[-1]["duration"] <= info["seconds"]):
            return False
        if not all(x + w["duration"] <= y + 0.001 for (x, y), w in zip(pairwise(starts), measured)):
            return False
    return True


def judge(measured: list[dict], probes: list[dict]) -> dict:
    """Replay numeric evidence only. The three independent windows must agree."""
    try:
        if not _valid(measured, probes):
            return dict(side=None, reason="有效且互不重叠的对齐窗口不足三个", notes=[])
        votes = [_vote(w["metrics"]) for w in measured]
        notes = []
        for i, name in enumerate(_NAMES):
            if all(
                w["metrics"][i]["block"] > max(2.6, w["metrics"][1 - i]["block"] + 0.7) for w in measured
            ):
                notes.append(f"{name}有周期性块边界，疑似压缩或像素化损伤，规则图案也可能触发。")
        side = votes[0][0]
        if side is None or any(v[0] != side for v in votes):
            if any(v[1] == "artifact" for v in votes):
                notes.append("局部高频增加伴随噪声、截幅或疑似锐化过冲，无法确认真实细节优势。")
            return dict(side=None, reason="窗口证据不足或存在冲突", notes=notes)
        name = _NAMES[1 - side]
        notes.append(f"{name}相对模糊或细节损失较多。")
        pixels = [p["width"] * p["height"] for p in probes]
        if pixels[1 - side] > pixels[side]:
            notes.append(f"{name}标称像素更多但可辨细节较少，疑似放大。")
        return dict(side=side, reason=f"三个对齐窗口均支持{_NAMES[side]}", notes=notes)
    except (KeyError, TypeError, IndexError, ValueError, OverflowError):
        return dict(side=None, reason="画质量测记录不完整", notes=[])
