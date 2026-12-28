"""Read-only, snapshot-bound file comparisons for preselected candidates."""

import hashlib
import os
import re
from pathlib import Path

from .probe import _matches
from .tree import require


def _key(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _valid(row, native):
    return (
        isinstance(row, dict)
        and row.get("kind", "file") == "file"
        and row.get("change") != "system"
        and type(row.get("size")) is int
        and type(row.get("mtime")) is int
        and (not native or type(row.get("inode")) is int)
    )


def identity(root, path, row, *, native):
    """Return the reader's identity, even when the inventory uses remote inode numbers."""
    require(isinstance(path, (str, Path)), "invalid comparison path")
    relative = Path(path)
    require(
        _valid(row, native)
        and relative.parts
        and not relative.is_absolute()
        and ".." not in relative.parts
        and str(relative) == str(path)
        and not any((root / d).is_symlink() for d in reversed(relative.parents)),
        "invalid comparison source",
    )
    st = (root / relative).lstat()
    require(_matches(st, row, native), "comparison source changed")
    require(not native or st.st_dev == root.stat().st_dev, "unexpected media device")
    return _key(st)


def _observe(root, path, row, native):
    try:
        key = identity(root, path, row, native=native)
    except OSError:
        return {"state": "unreadable"}
    except ValueError:
        return {"state": "mismatch"}
    if not key[2]:
        return {"state": "empty"}
    return {"state": "ok", "native": native, "identity": list(key)}


def _digest(path, expected):
    """Bind the actual open file to the checked name before reading any bytes."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if _key(os.fstat(fd)) != expected:
                return {"state": "mismatch"}
            value = hashlib.file_digest(stream, "sha256").hexdigest()
            if _key(os.fstat(fd)) != expected:
                return {"state": "mismatch"}
        return {"sha256": value}
    except OSError:
        return {"state": "unreadable"}


def measure(rows, pairs, root: Path, *, native):
    """Read one body per independent file, and only for pairs of equal positive size."""
    pairs = tuple(pairs)
    paths = sorted({p for pair in pairs for p in pair})
    observations = {p: _observe(root, p, rows.get(p), native) for p in paths}
    keys = {p: tuple(o["identity"]) for p, o in observations.items() if o["state"] == "ok"}
    needed = {}
    for left, right in pairs:
        a, b = keys.get(left), keys.get(right)
        if a and b and a[2] == b[2] and a[:2] != b[:2]:
            needed.setdefault(a, left)
            needed.setdefault(b, right)
    digests = {key: _digest(root / p, key) for key, p in needed.items()}
    # A name may have been replaced while a different candidate was being read.
    for p, key in keys.items():
        if _observe(root, p, rows[p], native) != observations[p]:
            observations[p] = {"state": "mismatch"}
        elif key in digests:
            result = digests[key]
            if "sha256" in result:
                observations[p].update(result)
            else:
                observations[p] = result
    return observations


def relation(rows, left, right, observations, *, native):
    """Interpret frozen evidence without accessing the media or choosing a version."""
    if left == right or not isinstance(observations, dict):
        return "unknown"
    for p in (left, right):
        row, record = rows.get(p), observations.get(p)
        if not _valid(row, native) or not isinstance(record, dict):
            return "unknown"
        key = record.get("identity")
        if not (
            record.get("state") == "ok"
            and record.get("native") is native
            and isinstance(key, list)
            and len(key) == 5
            and all(type(n) is int for n in key)
            and key[2] == row["size"] > 0
        ):
            return "unknown"
        if native:
            if key[1] != row["inode"] or key[3] != row["mtime"]:
                return "unknown"
        elif key[3] // 100 != row["mtime"] // 100:
            return "unknown"
    a, b = (observations[p]["identity"] for p in (left, right))
    if native and a[0] != b[0]:
        return "unknown"
    if a[:2] == b[:2]:
        return "hardlink" if native and a == b else "unknown"
    if a[2] != b[2]:
        return "different"
    hashes = [observations[p].get("sha256") for p in (left, right)]
    if not all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in hashes):
        return "unknown"
    if hashes[0] != hashes[1]:
        return "different"
    return "identical" if native else "same_digest"
