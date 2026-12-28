"""Stream a local inventory, keeping only the active directory chain open."""

import os
import re
import stat
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import NamedTuple

from . import inventory
from .tree import require

_NFO_LIMIT = 1 << 20


class Node(NamedTuple):
    path: str
    kind: str
    inode: int
    size: int
    mtime: int
    ctime: int
    system: bool


def stamp(root: Path) -> tuple[int, int]:
    """Identify an available, canonical local directory and reject aliases."""
    info = root.lstat()
    require(stat.S_ISDIR(info.st_mode) and root.resolve(strict=True) == root, "invalid index root")
    return info.st_dev, info.st_ino


def check_mounts(root: Path) -> None:
    """Linux bind mounts may have the same st_dev as the containing directory."""
    if sys.platform != "linux":
        return
    prefix = os.fsencode(root).rstrip(b"/") + b"/"
    error = "index requires a readable Linux mount table"
    try:
        with open("/proc/self/mountinfo", "rb") as mounts:
            seen = False
            for line in mounts:
                fields = line.split(b" ")
                require(
                    len(fields) >= 10 and fields[4].startswith(b"/") and b"-" in fields[6:-3],
                    error,
                )
                point = re.sub(rb"\\(040|011|012|134)", lambda m: bytes([int(m[1], 8)]), fields[4])
                require(point == b"/" or not point.startswith(prefix), "nested mount in index")
                seen = True
            require(seen, error)
    except OSError:
        raise ValueError(error) from None


@contextmanager
def _directory(name, parent=None):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _node(path, info, device):
    require(info.st_dev == device, "nested mount in index")
    mode = info.st_mode
    kind = "dir" if stat.S_ISDIR(mode) else "file" if stat.S_ISREG(mode) else "special"
    return Node(
        path, kind, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, inventory.system(path)
    )


def walk(root: Path, origin: tuple[int, int], *, shallow: bool = False) -> Iterator[Node]:
    """Exhaust to validate every visited directory. A shallow walk visits only root."""
    device, _ = origin

    def visit(name, parent, expected):
        with _directory(name, parent) as fd:
            require(_node(expected.path, os.fstat(fd), device) == expected, "directory replaced")
            with os.scandir(fd) as entries:
                for entry in entries:
                    path = f"{expected.path}/{entry.name}" if expected.path else entry.name
                    node = _node(path, entry.stat(follow_symlinks=False), device)
                    yield node
                    if node.kind == "dir" and not shallow:
                        yield from visit(entry.name, fd, node)
            after = os.stat(name, dir_fd=parent, follow_symlinks=False)
            require(_node(expected.path, after, device) == expected, "directory changed")

    require(stamp(root) == origin, "index root replaced")
    yield from visit(root, None, _node("", root.lstat(), device))
    require(stamp(root) == origin, "index root replaced")


def cacheable(node: Node) -> bool:
    return (
        node.kind == "file"
        and node.path.lower().endswith(".nfo")
        and "@eadir" not in node.path.casefold().split("/")
    )


def read_nfo(root: Path, node: Node) -> dict:
    """Read a cache miss through checked directories and verify the observed file."""
    parts = node.path.split("/")
    require(cacheable(node) and not {"", ".", ".."}.intersection(parts), "invalid index NFO")
    device, _ = stamp(root)
    with ExitStack() as stack:
        parent = stack.enter_context(_directory(root))
        for part in parts[:-1]:
            parent = stack.enter_context(_directory(part, parent))
            require(os.fstat(parent).st_dev == device, "nested mount in index")

        def check(info):
            require(_node(node.path, info, device) == node, "index NFO changed")

        name = parts[-1]
        check(os.stat(name, dir_fd=parent, follow_symlinks=False))
        if node.size > _NFO_LIMIT:
            return {"error": "too_large"}
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            check(os.fstat(fd))
            data = stream.read(node.size)
            require(len(data) == node.size, "incomplete NFO read")
            result = inventory._metadata(data)
            check(os.fstat(fd))
        check(os.stat(name, dir_fd=parent, follow_symlinks=False))
        return result
