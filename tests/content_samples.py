"""Small, reproducible audiovisual fixtures for offline comparison and CLI demos."""

import random
import subprocess
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory


def _second(seed):
    """Crossfade random textures and vary a noise envelope every 50 ms."""
    rng = random.Random(seed)
    frames = [rng.randbytes(16 * 12) for _ in range(3)]
    video = bytes(
        (a * (6 - step) + b * step) // 6
        for first, last in pairwise(frames)
        for step in range(6)
        for a, b in zip(first, last, strict=True)
    )
    audio = bytes(
        128 + rng.randint(-level, level)
        for level in rng.choices((5, 15, 35, 75, 110), k=20)
        for _ in range(50)
    )
    return video, audio


def _encode(output, *args):
    subprocess.run(
        ["ffmpeg", "-nostdin", "-n", "-v", "error", *args, "-threads", "1", str(output)],
        check=True,
        timeout=30,
    )


def generate(folder: Path) -> dict[str, Path]:
    """Write disposable files to a fresh directory. Each timeline unit is one second."""
    folder.mkdir(parents=True, exist_ok=True)
    base = [_second(i) for i in range(36)]
    other = [_second(100 + i) for i in range(36)]
    timelines = {
        "base": base,
        "intro": other[:3] + base,
        "cut": base[:18] + other[:3] + base[18:],
        "tail": base[:-3],
        "partial": other[:14] + base[14:22] + other[22:],
        "different": other,
        "mismatch": [(video, audio) for (video, _), (_, audio) in zip(other, base, strict=True)],
        "black": [(bytes(16 * 12 * 12), b"\x80" * 1000)] * 36,
    }
    paths = {}
    with TemporaryDirectory() as tmp:
        video, audio = Path(tmp) / "video.gray", Path(tmp) / "noise.u8"
        for name, sequence in timelines.items():
            video.write_bytes(b"".join(v for v, _ in sequence))
            audio.write_bytes(b"".join(a for _, a in sequence))
            paths[name] = folder / f"{name}.mkv"
            _encode(
                paths[name],
                "-f",
                "rawvideo",
                "-pix_fmt",
                "gray",
                "-s",
                "16x12",
                "-r",
                "12",
                "-i",
                str(video),
                "-f",
                "u8",
                "-ar",
                "1000",
                "-ac",
                "1",
                "-i",
                str(audio),
                "-vf",
                "scale=128:96:flags=bilinear,format=yuv420p",
                "-c:v",
                "ffv1",
                "-ar",
                "8000",
                "-c:a",
                "flac",
            )
    for source, name in (("base", "transcode"), ("black", "uncertain")):
        paths[name] = folder / f"{name}.mp4"
        _encode(
            paths[name],
            "-i",
            str(paths[source]),
            "-c:v",
            "mpeg4",
            "-q:v",
            "2",
            "-c:a",
            "aac",
            "-b:a",
            "32k",
        )
    return paths
