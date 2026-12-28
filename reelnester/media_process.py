"""Bounded POSIX media tool reads. With -v error, stderr invalidates the result."""

import os
import selectors
import subprocess
import time
from contextlib import closing

from .tree import require


def chunks(args, *, timeout, pass_fds=()):
    """Stream stdout until success. Use closing() to reap the tool on early exit."""
    deadline = time.monotonic() + timeout
    with (
        selectors.DefaultSelector() as pipes,
        subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            pass_fds=pass_fds,
        ) as proc,
    ):
        try:
            pipes.register(proc.stdout, selectors.EVENT_READ)
            pipes.register(proc.stderr, selectors.EVENT_READ)
            while pipes.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(args[0], timeout)
                for key, _ in pipes.select(remaining):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        pipes.unregister(key.fileobj)
                        continue
                    require(key.fileobj is proc.stdout, "media tool reported errors")
                    yield chunk
            require(proc.wait(timeout=max(0, deadline - time.monotonic())) == 0, "media tool failed")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def capture(args, *, limit, timeout, pass_fds=()):
    """Collect a bounded header or subtitle, or require no stdout for a write."""
    data = bytearray()
    with closing(chunks(args, timeout=timeout, pass_fds=pass_fds)) as output:
        for chunk in output:
            require(len(data) + len(chunk) <= limit, "media output exceeded limit")
            data.extend(chunk)
    return bytes(data)
