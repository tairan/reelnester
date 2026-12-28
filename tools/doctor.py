"""Report tool availability without exposing paths, build details or diagnostics."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

COMMANDS = (
    ("uv", "--version"),
    ("ruff", "--version"),
    ("ffmpeg", "-version"),
    ("ffprobe", "-version"),
    ("sops", "--version", "--disable-version-check"),
)


def output(command, *, timeout=5, env=None):
    return subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
        env=env,
        check=True,
    ).stdout


def version_for(command):
    name = command[0]
    media = name in ("ffmpeg", "ffprobe")
    try:
        executable = shutil.which(name)
        if not executable:
            return None
        # Running a mise shim can install a lazy tool, even for --version.
        target = Path(executable).resolve()
        if target.name == "mise":
            path = output((target, "which", name), env={**os.environ, "MISE_OFFLINE": "1"})
            executable = Path(os.fsdecode(path).strip())
            if not executable.is_absolute() or executable.resolve() == target:
                return None
        # macOS can take several seconds to verify a new FFmpeg installation.
        raw = output((executable, *command[1:]), timeout=30 if media else 5)
    except (OSError, subprocess.SubprocessError):
        return None

    prefix = name + (r" version n?" if media else " ")
    # Keep only a numeric version at the expected position. Discard all build suffixes.
    match = re.match(prefix + r"([0-9]+(?:\.[0-9]+){1,2})(?=[\s+-]|$)", raw.decode("ascii", "replace"))
    return match[1] if match else None


def main() -> int:
    version = ".".join(map(str, sys.version_info[:3]))
    failed = sys.version_info < (3, 11)
    if failed:
        print(f"python {version} unsupported - run mise install python")
    else:
        print(f"python {version}")

    for command in COMMANDS:
        name = command[0]
        version = version_for(command)
        if version:
            print(f"{name} {version}")
        elif name == "sops":
            print("sops unavailable (optional) - run mise install sops")
        else:
            package = "ffmpeg" if name == "ffprobe" else name
            print(f"{name} unavailable - run mise install {package}")
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
