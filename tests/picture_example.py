"""Build a small local A/B development example with a detailed source and a soft enlargement."""

import argparse
import random
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from reelnester import demo
from reelnester.io import read, write, write_text
from reelnester.providers import cache_name
from reelnester.tree import require
from tests.content_samples import _second

LEFT = "_Incoming/A/Blue.Observatory.2020.mkv"
RIGHT = "_Incoming/B/Blue.Observatory.2020.mkv"


def _encode(output, *args):
    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-nostdin", "-n", "-v", "error", *args, "-threads", "1", str(output)],
        check=True,
        timeout=45,
    )


def prepare(base: Path):
    root, state = base / "library", base / "state"
    require(not base.exists() or not any(base.iterdir()), "use a fresh output directory")
    state.mkdir(parents=True)
    with TemporaryDirectory(dir=base) as tmp:
        folder = Path(tmp)
        (demo.prepare(folder / "sample").state / "cache").rename(state / "cache")
        movie = state / "cache" / cache_name(("detail", "movie", 902))
        detail = read(movie)
        detail["value"]["runtime"] = 1
        write(movie, detail)
        # Coarse motion anchors alignment. A fixed fine texture makes the lost detail observable.
        video, audio = folder / "grid.gray", folder / "sound.u8"
        units = [_second(5180 + i) for i in range(24)]
        video.write_bytes(b"".join(u[0] for u in units))
        audio.write_bytes(b"".join(u[1] for u in units))
        texture = folder / "texture.gray"
        rng = random.Random(5228)
        texture.write_bytes(bytes(40 + rng.randrange(176) for _ in range(160 * 120)))
        raw = ["-f", "rawvideo", "-pix_fmt", "gray"]
        _encode(
            root / LEFT,
            *raw,
            "-s",
            "16x12",
            "-r",
            "12",
            "-i",
            video,
            *raw,
            "-s",
            "160x120",
            "-r",
            "12",
            "-i",
            texture,
            "-f",
            "u8",
            "-ar",
            "1000",
            "-ac",
            "1",
            "-i",
            audio,
            "-filter_complex",
            "[0:v]scale=320:240:flags=bilinear[a];[1:v]scale=320:240:flags=neighbor[b];"
            "[a][b]blend=all_expr='0.75*A+0.25*B',format=yuv420p,setsar=1,setparams=color_trc=bt709[v]",
            "-map",
            "[v]",
            "-map",
            "2:a",
            "-c:v",
            "ffv1",
            "-ar",
            "8000",
            "-c:a",
            "flac",
        )
        _encode(
            root / RIGHT,
            "-i",
            root / LEFT,
            "-c:v",
            "ffv1",
            "-vf",
            "scale=64:48:flags=area,scale=640:480:flags=bilinear,setsar=1,setparams=color_trc=bt709",
            "-c:a",
            "copy",
        )
    config = base / "library.toml"
    write_text(config, 'state="state"\nroot="library"\nbest_version=true\ncompare_content=true\n')
    return config


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--out", type=Path, required=True)
    print(prepare(args.parse_args().out))
