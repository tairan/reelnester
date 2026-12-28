"""Short encodes with the expected episode runtime, no external media."""

import subprocess


def render_versions(root, winner, loser):
    """Render 40 minutes as sparse black frames with silent mono audio."""
    for path, size in [(winner, "320x180"), (loser, "160x90")]:
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=size={size}:rate=1/10",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=8000:cl=mono",
                "-t",
                "2400",
                "-c:v",
                "ffv1",
                "-c:a",
                "flac",
                "-threads",
                "1",
                str(root / path),
            ],
            check=True,
            timeout=60,
        )
