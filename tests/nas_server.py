"""Disposable, key-only OpenSSH storage fixture. No host mounts or existing SSH profile."""

import json
import os
import shlex
import shutil
import subprocess
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch
from uuid import uuid4

from reelnester.tree import digest, require

IMAGE = r"""
FROM python:3.13-slim@sha256:7249d5587b78209a006dc4a3b5340678f84ea729239193aa559962cd8c1fce50
RUN apt-get -o Acquire::Retries=2 update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get install -qy --no-install-recommends openssh-server && \
    rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_* && mkdir -p /run/sshd && \
    useradd -u 12001 -d /srv/fixture/account -s /bin/sh -p '*' runner
"""
SETUP = """
umask 077
chown runner /srv/fixture
install -d -m 700 -o runner /srv/fixture/account /srv/fixture/media
cat > /etc/ssh/fixture.pub
chmod 644 /etc/ssh/fixture.pub
ssh-keygen -q -t ed25519 -N '' -f /run/host
cat /run/host.pub
/usr/sbin/sshd -f /dev/null -h /run/host -o PermitRootLogin=no -o AllowUsers=runner \
    -o DisableForwarding=yes -o PermitTTY=no -o AuthenticationMethods=publickey \
    -o AuthorizedKeysFile=/etc/ssh/fixture.pub
"""
ROOT = "/srv/fixture/media"
HOST = "fixture"


def _run(*args, data=None):
    return subprocess.run(
        args, input=data, text=True, capture_output=True, check=True, timeout=240
    ).stdout.strip()


class Storage:
    ssh = ["ssh", "-T", "-o", "BatchMode=yes", "--", HOST, "python3 -B -"]

    def remote(self, code, **values):
        script = f"""
import hashlib, json, os, sqlite3
from pathlib import Path
root = Path({ROOT!r})
journal = Path.home() / ".local/state/reelnester" / {digest(ROOT)[:24]!r} / "runs.sqlite"
globals().update(json.loads({json.dumps(values)!r}))
{dedent(code)}
"""
        result = subprocess.run(
            self.ssh, input=script, text=True, capture_output=True, timeout=45, check=True
        )
        return json.loads(result.stdout) if result.stdout.strip() else None

    def snapshot(self):
        return self.remote("""
            rows = {}
            for p in root.rglob("*"):
                s = p.lstat()
                if p.is_symlink() or not (p.is_dir() or p.is_file()):
                    raise ValueError("unexpected object")
                rows[p.relative_to(root).as_posix()] = (
                    ["dir", s.st_ino] if p.is_dir() else
                    ["file", s.st_ino, s.st_size, s.st_mtime_ns,
                     hashlib.sha256(p.read_bytes()).hexdigest(), s.st_nlink]
                )
            print(json.dumps(rows))
        """)

    def events(self, run_id):
        return self.remote(
            """
            with sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True) as db:
                print(json.dumps(db.execute(
                    "SELECT pos,state FROM events WHERE run=? ORDER BY rowid", (run,)
                ).fetchall()))
            """,
            run=run_id,
        )


@contextmanager
def server():
    """Use a fresh anonymous volume and separate tmpfs for the cross-device check."""
    ssh = shutil.which("ssh")
    require(ssh and shutil.which("ssh-keygen") and shutil.which("docker"), "need OpenSSH and Docker")
    endpoint = os.environ.get("DOCKER_HOST") or _run(
        "docker", "context", "inspect", "--format", '{{(index .Endpoints "docker").Host}}'
    )
    require(endpoint.startswith("unix://"), "local Docker socket required")
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        folder = Path(tmp).resolve()
        key = folder / "id"
        _run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key))
        tag = "rn-fixture-" + uuid4().hex
        _run("docker", "build", "-q", "-t", tag, "-", data=IMAGE)
        stack.callback(_run, "docker", "image", "rm", tag)
        cid = _run(
            "docker",
            "run",
            "-d",
            "--rm",
            "-p",
            "127.0.0.1::22",
            "-v",
            "/srv/fixture",
            "--tmpfs",
            "/srv/fixture/other:uid=12001,gid=12001,mode=0700",
            tag,
            "sleep",
            "infinity",
        )
        stack.callback(_run, "docker", "rm", "-f", "-v", cid)
        pub = _run(
            "docker", "exec", "-i", cid, "sh", "-ec", SETUP, data=key.with_suffix(".pub").read_text()
        )
        addr, port = _run("docker", "port", cid, "22/tcp").rsplit(":", 1)
        require(addr == "127.0.0.1" and port.isdigit(), "loopback SSH binding required")
        known = folder / "known_hosts"
        known.write_text(f"{HOST} {pub}\n")
        config = folder / "config"
        config.write_text(
            f"""Host {HOST}
    HostName 127.0.0.1
    Port {port}
    User runner
    IdentityFile "{key}"
    IdentityAgent none
    IdentitiesOnly yes
    HostKeyAlias {HOST}
    StrictHostKeyChecking yes
    UserKnownHostsFile "{known}"
    GlobalKnownHostsFile none
    ConnectTimeout 5
"""
        )
        wrapper = folder / "ssh"
        command = shlex.join([ssh, "-F", str(config)])
        wrapper.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
        wrapper.chmod(0o700)
        with patch.dict(os.environ, PATH=str(folder) + os.pathsep + os.environ["PATH"]):
            yield Storage()
