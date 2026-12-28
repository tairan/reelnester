"""Run python -m tests.jellyfin_acceptance with FFmpeg and a local Linux Docker engine."""

import argparse
import json
import os
import shutil
import subprocess
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from reelnester.metadata_xml import render
from tests.player_acceptance import stage

# Multi-architecture indexes for jellyfin/jellyfin:12.4 and python:3.13-slim.
JELLYFIN = "jellyfin/jellyfin@sha256:fea863d0cd9ec445985d9c75fc6ed64e38a1d2766cf0c250a33d553f4fc1b771"
PYTHON = "python@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f"


def scan(base: Path, *, with_nfo=False):
    media = stage(base / "sample", "jellyfin-v1")
    endpoint = subprocess.check_output(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
        stderr=subprocess.PIPE,
        text=True,
        timeout=15,
    ).strip()
    if not endpoint.startswith("unix://"):
        raise SystemExit("Use a local Docker engine with a Unix socket.")

    # Pull anonymously. An empty auth record also disables automatic credential helpers.
    config = base / "docker"
    config.mkdir()
    (config / "config.json").write_text('{"auths":{"https://index.docker.io/v1/":{}}}', encoding="utf-8")
    env = dict(PATH=os.environ["PATH"], HOME=str(base), DOCKER_HOST=endpoint, DOCKER_CONFIG=str(config))

    def docker(*args, timeout=60):
        return subprocess.check_output(
            ["docker", *args], env=env, stderr=subprocess.PIPE, text=True, timeout=timeout
        ).strip()

    for image in (JELLYFIN, PYTHON):
        try:
            docker("image", "inspect", "--format", "{{.Id}}", image)
        except subprocess.CalledProcessError:
            docker("pull", "--quiet", image, timeout=1200)

    # Copy only the probe, refresh adapter and synthetic media. Keep the verified tree intact.
    export = base / "export"
    library = shutil.copytree(media, export / "media")
    if with_nfo:
        data, _ = render("movie", 902, None, {"title": "Blue Observatory", "year": "2020"}, [], [], None)
        (library / "Movies" / "Blue Observatory (2020) [tmdbid-902]" / "movie.nfo").write_bytes(data)
    code = export / "probe"
    package = code / "reelnester"
    package.mkdir(parents=True)
    tests = Path(__file__).resolve().parent
    shutil.copy(tests / "jellyfin_probe.py", code)
    for module in ("__init__.py", "tree.py", "server_protocol.py"):
        shutil.copy(tests.parent / "reelnester" / module, package)
    # docker cp preserves modes but assigns root ownership. Even with umask 077 the isolated
    # reader needs access to these copies. Their parent TemporaryDirectory stays private.
    for entry in export.rglob("*"):
        entry.chmod(0o755 if entry.is_dir() else 0o644)

    with ExitStack() as cleanup:

        def create(*args):
            container = docker(
                "create",
                "--pull=never",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--user=65534:65534",
                "--cpus=1",
                *args,
            )
            cleanup.callback(docker, "rm", "-fv", container)
            return container

        server = create(
            "--network=none",
            "--tmpfs=/config:uid=65534,gid=65534,mode=0700",
            "--tmpfs=/cache:uid=65534,gid=65534,mode=0700",
            JELLYFIN,
        )
        docker("cp", f"{library}/.", f"{server}:/media")
        docker("start", server)
        client = create(
            f"--network=container:{server}",
            "--workdir=/tmp/probe",
            PYTHON,
            "python",
            "-B",
            "-c",
            f"import jellyfin_probe; jellyfin_probe.run(with_nfo={with_nfo})",
        )
        docker("cp", str(code), f"{client}:/tmp")
        return json.loads(docker("start", "--attach", client, timeout=180))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--with-nfo", action="store_true", help="add a generated movie.nfo to the disposable copy only"
    )
    options = parser.parse_args()
    try:
        with TemporaryDirectory() as folder:
            result = scan(Path(folder).resolve(), with_nfo=options.with_nfo)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # Docker/FFmpeg errors can contain private paths or engine configuration.
        raise SystemExit(
            f"Jellyfin setup failed ({type(exc).__name__}). Check local Docker and FFmpeg."
        ) from None
    report = dict(
        sample="player-1", naming="jellyfin-v1", with_nfo=options.with_nfo, images=[JELLYFIN, PYTHON]
    )
    print(json.dumps({**report, **result}, indent=2))
    if not result["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
