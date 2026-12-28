"""Build a public source tree, sdist and wheel from an isolated allowlist."""

import argparse
import gzip
import hashlib
import io
import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from email.parser import BytesHeaderParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXED = {
    ".github/workflows/ci.yml",
    ".gitignore",
    "CONTRIBUTING.md",
    "LICENSE",
    "MANIFEST.in",
    "README.md",
    "SECURITY.md",
    "mise.toml",
    "pyproject.toml",
    "reelnester/tmdb.svg",
    "tools/build_release.py",
    "tools/doctor.py",
}
PATTERNS = {"reelnester": "*.py", "tests": "*.py", "docs": "*.md", "examples": "*.toml"}
REQUIRED = {"reelnester/__init__.py", "reelnester/cli.py", "reelnester/demo.py", "tests/test_release.py"}
PRIVATE_NAME = re.compile(
    r"(?:^|[._-])(?:secrets?|private|credentials?|env)(?:$|[._-])|\.local\.toml\Z", re.I
)
# These signatures catch common mistakes. Review the exported source before publishing.
PRIVATE_CONTENT = re.compile(
    r"/(?:Users|home|Volumes|volume(?:usb)?\d+)/|[a-z]:[\\/]+Users[\\/]"
    r"|\b(?:10\.\d+|172\.(?:1[6-9]|2\d|3[01])|192\.168)\.\d+\.\d+\b"
    r"|\b[\w-]+(?:\.(?:lan|local|internal|home\.arpa)|-nas)\b"
    r"|-----BEGIN (?:[a-z\d]+ )?PRIVATE KEY-----|ENC\[AES\d+|\beyJ[\w-]{8,}\.[\w-]+\.[\w-]+"
    r"|\bBearer\s+[\w.+/-]{16,}|(?:access_token|api_key|password)['\"]?\s*[:=]\s*['\"]?[\w.+/-]{16,}",
    re.I,
)
EPOCH = 946684800  # Setuptools honors SOURCE_DATE_EPOCH for wheel metadata.


def check_content(name: str, data: bytes) -> None:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"non-text release file {name}") from None
    if "\0" in text or PRIVATE_CONTENT.search(text):
        raise ValueError(f"possible private data in {name}")


def check_metadata(name: str, data: bytes, sources: dict[str, bytes]) -> None:
    project = tomllib.loads(sources["pyproject.toml"].decode())["project"]
    expected = {
        "Name": "reelnester",
        "Version": project["version"],
        "Requires-Python": project["requires-python"],
        "License-Expression": "MIT",
        "License-File": "LICENSE",
    }
    headers = BytesHeaderParser().parsebytes(data)
    if headers.defects or any(headers.get_all(key) != [value] for key, value in expected.items()):
        raise ValueError(f"invalid distribution metadata in {name}")


def checked_path(root: Path, name: str) -> Path:
    path = root
    for part in Path(name).parts:
        path /= part
        if path.is_symlink():
            raise ValueError(f"symlink in public path {name}")
    return path


def collect(root: Path) -> dict[str, bytes]:
    names = set(FIXED)
    for folder, pattern in PATTERNS.items():
        files = {
            f"{folder}/{file.name}"
            for file in checked_path(root, folder).glob(pattern)
            if re.fullmatch(r"[\w-][\w.-]*", file.name) and not PRIVATE_NAME.search(file.name)
        }
        if not files:
            raise ValueError(f"missing public files for {folder}/{pattern}")
        names.update(files)
    if missing := REQUIRED - names:
        raise ValueError(f"missing required files {sorted(missing)}")
    sources = {}
    for name in sorted(names):
        file = checked_path(root, name)
        if not file.is_file():
            raise ValueError(f"missing regular file {name}")
        data = file.read_bytes()
        check_content(name, data)
        sources[name] = data
    return sources


def write_tree(directory: Path, sources: dict[str, bytes]) -> None:
    for name, data in sources.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def normalize_sdist(archive: Path, target: Path, sources: dict[str, bytes]) -> None:
    """Keep the verified source and PKG-INFO, stripping local owners, timestamps and build files."""
    prefix = archive.name.removesuffix(".tar.gz") + "/"
    contents = {}
    with tarfile.open(archive) as src:
        for member in src:
            if member.isdir():
                continue
            name = member.name.removeprefix(prefix)
            if not member.isfile() or name == member.name or name in contents:
                raise ValueError("invalid sdist member")
            if name in {"setup.cfg", "reelnester.egg-info/SOURCES.txt"}:
                continue
            if name not in sources and name != "PKG-INFO":
                raise ValueError("unexpected sdist member")
            contents[name] = src.extractfile(member).read()
    if "PKG-INFO" not in contents or contents != {**sources, "PKG-INFO": contents["PKG-INFO"]}:
        raise ValueError("sdist does not match the source tree")
    check_content("PKG-INFO", contents["PKG-INFO"])
    check_metadata("PKG-INFO", contents["PKG-INFO"], sources)
    with target.open("wb") as stream, gzip.GzipFile("", "wb", fileobj=stream, mtime=EPOCH) as gz:
        with tarfile.open(fileobj=gz, mode="w") as dst:
            for name, data in sorted(contents.items()):
                info = tarfile.TarInfo(prefix + name)
                info.size = len(data)
                info.mtime = EPOCH
                dst.addfile(info, io.BytesIO(data))


def verify_wheel(wheel: Path, sources: dict[str, bytes]) -> None:
    metadata = wheel.name.removesuffix("-py3-none-any.whl") + ".dist-info/"
    files = {name: data for name, data in sources.items() if name.startswith("reelnester/")}
    files[metadata + "licenses/LICENSE"] = sources["LICENSE"]
    expected = set(files) | {
        metadata + name for name in ("METADATA", "WHEEL", "RECORD", "entry_points.txt", "top_level.txt")
    }
    with zipfile.ZipFile(wheel) as archive:
        if sorted(archive.namelist()) != sorted(expected):
            raise ValueError("unexpected wheel contents")
        for member in archive.infolist():
            name = member.filename
            data = archive.read(member)
            if stat.S_ISLNK(member.external_attr >> 16) or (name in files and files[name] != data):
                raise ValueError("wheel does not match the source tree")
            check_content(name, data)
            if name == metadata + "METADATA":
                check_metadata(name, data, sources)


def build(root: Path, output: Path, offline: bool = False) -> None:
    if output.is_symlink() or (output.exists() and (not output.is_dir() or any(output.iterdir()))):
        raise ValueError("choose a new or empty output directory")
    sources = collect(root)
    project = tomllib.loads(sources["pyproject.toml"].decode())["project"]
    stem = f"reelnester-{project['version']}"
    command = [
        "uv",
        "build",
        "--no-config",
        "--no-create-gitignore",
        "--no-build-logs",
        "--no-python-downloads",
        "--python",
        sys.executable,
    ]
    if offline:
        command.append("--offline")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        work = Path(tmp).resolve()
        release = work / "release"
        write_tree(work / "project", sources)
        env = dict(os.environ, SOURCE_DATE_EPOCH=str(EPOCH))
        subprocess.run(command + ["--sdist"], cwd=work / "project", check=True, env=env)
        write_tree(release / "source", sources)
        sdist = release / f"{stem}.tar.gz"
        normalize_sdist(work / "project/dist" / sdist.name, sdist, sources)
        # Setuptools records the builder's file modes in the ZIP. Keep the caller's
        # permissions on the delivered wheel by writing it outside that subprocess.
        wheel_dir = work / "wheel"
        subprocess.run(
            command + ["--wheel", str(sdist), "--out-dir", str(wheel_dir)],
            cwd=work,
            check=True,
            env=env,
            umask=0o022,
        )
        wheel = release / f"{stem}-py3-none-any.whl"
        built = wheel_dir / wheel.name
        if set(wheel_dir.iterdir()) != {built} or set(release.iterdir()) != {sdist, release / "source"}:
            raise ValueError("unexpected release files")
        verify_wheel(built, sources)
        wheel.write_bytes(built.read_bytes())
        checksums = "".join(
            f"{hashlib.sha256(item.read_bytes()).hexdigest()}  {item.name}\n" for item in (sdist, wheel)
        )
        (release / "SHA256SUMS").write_text(checksums, encoding="ascii")
        if output.exists():
            # Replacing an empty directory must not widen its existing permissions.
            release.chmod(stat.S_IMODE(release.stat().st_mode & output.stat().st_mode))
        release.rename(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=ROOT / "dist", help="empty or absent directory")
    parser.add_argument(
        "--offline", action="store_true", help="use only locally cached build dependencies"
    )
    args = parser.parse_args()
    try:
        build(ROOT, args.out_dir, args.offline)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"release failed: {exc}\n")
    print(f"Verified release in {args.out_dir}")


if __name__ == "__main__":
    main()
