"""Rebuild public artifacts and rehearse two installed versions with disposable state."""

import argparse
import hashlib
import json
import os
import platform
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
import zipfile
import zlib
from pathlib import Path

from tools import build_release as release

from . import upgrade_acceptance
from .upgrade_acceptance import Failure, check

LEGACY = "fff693ad85a82273f220458cf0befb6cf5319cd7"


def artifacts(folder):
    """Expect the entire output of one trusted build, including exactly two digest lines."""
    check(folder.is_dir() and not folder.is_symlink(), "expected a distribution directory")
    source = folder / "source"
    check(source.is_dir() and not source.is_symlink(), "missing public source")
    items = list(folder.iterdir())
    check(all(not p.is_symlink() for p in items), "unexpected link in distribution")
    wheels = [p for p in items if p.name.endswith("-py3-none-any.whl")]
    check(len(wheels) == 1, "expected one pure Python wheel")
    wheel = wheels[0]
    archive = wheel.with_name(wheel.name.removesuffix("-py3-none-any.whl") + ".tar.gz")
    manifest = folder / "SHA256SUMS"
    check(
        set(items) == {source, archive, wheel, manifest}
        and all(p.is_file() for p in (archive, wheel, manifest)),
        "unexpected distribution contents",
    )
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (archive, wheel)}
    expected = "".join(f"{digest}  {name}\n" for name, digest in hashes.items())
    check(manifest.read_bytes() == expected.encode(), "distribution checksum mismatch")
    return wheel, hashes


def command(*args, cwd, env, mask=0o077, data=None):
    """Capture build logs and path-bearing CLI output locally. Never include them in the report."""
    return subprocess.run(
        args, cwd=cwd, env=env, umask=mask, input=data, capture_output=True, timeout=180, check=True
    ).stdout


def rebuild(dist, tmp, env):
    wheel, expected = artifacts(dist)
    public = dist / "source"
    sources = release.collect(release.ROOT)
    files = {public / name for name in sources}
    # Even empty folders can disclose names. Require exactly the public files and their parents.
    paths = files | {public / p for name in sources for p in Path(name).parents if p != Path(".")}
    exported = set(public.rglob("*"))
    check(
        paths == exported
        and not any(p.is_symlink() for p in exported)
        and release.collect(public) == sources,
        "public source differs from checkout",
    )
    release.verify_wheel(wheel, sources)
    fresh = tmp / "rebuilt"
    command(
        sys.executable,
        "-I",
        "-B",
        public / "tools/build_release.py",
        "--offline",
        "--out-dir",
        fresh,
        cwd=tmp,
        env=env,
    )
    check(artifacts(fresh)[1] == expected, "rebuilding public source changed an artifact")
    # Exercise the manifest independently, before the normal export can hide a bad exclusion.
    sample = tmp / "with-overrides"
    release.write_tree(sample, sources)
    for name in (
        "demo" + ".LoCaL.toml",
        "SECRET.toml",
        "Credentials.toml",
        "Private-config.toml",
        "homelab.ENV.toml",
    ):
        (sample / "examples" / name).write_bytes(b"synthetic = true\n")
    check(release.collect(sample) == sources, "local configuration entered the public export")
    raw = tmp / "raw"
    command(
        "uv",
        "build",
        "--offline",
        "--no-config",
        "--sdist",
        "--python",
        sys.executable,
        "--out-dir",
        raw,
        cwd=sample,
        env=env,
    )
    archive = next(name for name in expected if name.endswith(".tar.gz"))
    release.normalize_sdist(raw / archive, tmp / archive, sources)
    for name in expected:
        print(f"{name}: OK")
    return wheel, expected


def historical(tmp, env):
    """Use the exact historical source. It carried its own export list and build tool."""
    tree = command("git", "archive", "--format=tar", LEGACY, cwd=release.ROOT, env=env)
    old = tmp / "historical"
    old.mkdir()
    command("tar", "-xf", "-", cwd=old, env=env, data=tree)
    output = tmp / "previous"
    command(
        sys.executable,
        "-I",
        "-B",
        old / "tools/build_release.py",
        "--offline",
        "--out-dir",
        output,
        cwd=tmp,
        env=env,
        mask=0o022,
    )
    return output


def install(wheel, folder, env):
    """Install outside the checkout and check what this interpreter actually imports."""
    run = dict(cwd=folder.parent, env=env)
    python = folder / "bin/python"
    command(sys.executable, "-I", "-B", "-m", "venv", folder, **run)
    command(
        python,
        "-I",
        "-B",
        "-m",
        "pip",
        "--isolated",
        "install",
        "--disable-pip-version-check",
        "--no-index",
        "--no-deps",
        "--no-cache-dir",
        wheel,
        **run,
    )
    module = command(python, "-I", "-B", "-c", "import reelnester; print(reelnester.__file__)", **run)
    package = Path(os.fsdecode(module).strip()).resolve().parent
    check(package.is_relative_to(folder.resolve()), "import came from outside the virtual environment")
    with zipfile.ZipFile(wheel) as source:
        for name in source.namelist():
            if name.startswith("reelnester/") or name.endswith(("/licenses/LICENSE", "/METADATA")):
                check(
                    (package.parent / name).read_bytes() == source.read(name),
                    "installed package differs from its wheel",
                )
    return python


def demo(python, tmp, env):
    state = tmp / "preview"
    exe = python.with_name("reelnester")
    first = json.loads(command(exe, "demo", "--state", state, cwd=tmp, env=env))
    live = json.loads(
        command(
            exe, "verify", "--state", state, "--root", state / "sample-media", "--live", cwd=tmp, env=env
        )
    )
    counts = first["stats"]["files_by_status"]
    check(
        counts == {"move": 3, "review": 1}
        and first["verification"]["ok"]
        and live["ok"]
        and live["live"]["ok"]
        and live["replayed"]
        and live["plan_id"] == first["plan_id"]
        and live["projected_moves"] == 0
        and live["unavailable"] == live["projected_unavailable"] == 0,
        "installed demo or live verification failed",
    )
    return counts


def run(dist, out, legacy_dist=None):
    dist, out = dist.absolute(), out.absolute()
    check(not out.exists() and not out.is_symlink(), "choose a new report directory")
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory() as scratch:
        tmp = Path(scratch).resolve()
        home = tmp / "home"
        home.mkdir()
        env = dict(PATH=os.environ["PATH"], HOME=str(home), PYTHONDONTWRITEBYTECODE="1")
        build = dict(
            env, UV_CACHE_DIR=os.fsdecode(subprocess.check_output(["uv", "cache", "dir"])).strip()
        )
        for key in ("UV_NO_INDEX", "UV_FIND_LINKS"):
            if key in os.environ:
                build[key] = os.environ[key]
        current, hashes = rebuild(dist, tmp, build)
        old, old_hashes = artifacts(legacy_dist.absolute() if legacy_dist else historical(tmp, build))
        check(old_hashes[old.name] != hashes[current.name], "the two wheels are identical")
        previous = install(old, tmp / "old-env", env)
        python = install(current, tmp / "new-env", env)
        counts = demo(python, tmp, env)
        upgrade = upgrade_acceptance.run(previous, python, out / "upgrade")
        check(upgrade["ok"], "upgrade failed")
        builder = tomllib.loads((dist / "source/pyproject.toml").read_text(encoding="utf-8"))
        result = dict(
            ok=True,
            system=platform.system(),
            machine=platform.machine(),
            python=platform.python_version(),
            uv=command("uv", "--version", cwd=tmp, env=build).decode().split()[1],
            backend=builder["build-system"]["requires"],
            zlib=zlib.ZLIB_RUNTIME_VERSION,
            rebuilt=hashes,
            legacy=old_hashes,
            legacy_source="supplied" if legacy_dist else LEGACY,
            demo=counts,
            measurements=upgrade["measurements"],
        )
    (out / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main():
    app = argparse.ArgumentParser(description=__doc__)
    app.add_argument("--dist", type=Path, default=Path("dist"), help="trusted build of this checkout")
    app.add_argument(
        "--legacy-dist", type=Path, help="trusted earlier build if Git history is unavailable"
    )
    app.add_argument("--out", type=Path, required=True, help="new private report directory")
    args = app.parse_args()
    try:
        result = run(args.dist, args.out, args.legacy_dist)
    except Failure as error:
        app.exit(1, f"Distribution check failed. {error}\n")
    except subprocess.CalledProcessError as error:
        app.exit(
            1,
            f"Distribution check failed in {Path(error.cmd[0]).name} (exit {error.returncode}). "
            "Check the Git history, cached build dependencies and installed tools.\n",
        )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        sqlite3.Error,
        subprocess.TimeoutExpired,
        zipfile.BadZipFile,
    ) as error:
        app.exit(
            1,
            f"Distribution check failed ({type(error).__name__}). "
            "Use trusted complete builds and a new output directory.\n",
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
