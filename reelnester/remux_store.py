"""Private, restartable MKV staging. Only a verified hard link becomes a named output."""

import fcntl
import os
import re
import shutil
import stat
from contextlib import contextmanager
from uuid import uuid4

from . import filematch
from .io import read, write
from .tree import digest, require


def _sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _save(job, phase, **fields):
    receipt = dict(phase=phase, fingerprint=job.name, **fields)
    path = job / "receipt.json"
    write(path, dict(record=receipt, checksum=digest(receipt)))
    _sync(path)
    _sync(job)
    return receipt


def register(state, proposal):
    base = state / "remux"
    base.mkdir(mode=0o700, exist_ok=True)
    require(not base.is_symlink(), "invalid remux folder")
    job = base / digest(proposal)
    job.mkdir(mode=0o700)
    write(job / "proposal.json", proposal)
    _sync(job / "proposal.json")
    _save(job, "proposed")
    _sync(base)
    _sync(state)
    return job


def _regular(path, links=1):
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_nlink == links, "unexpected remux file or link")
    return list(filematch._key(st))


def _lock(fd):
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise ValueError("remux busy, wait for the previous writer") from None


@contextmanager
def locked(state, key):
    require(
        isinstance(key, str) and re.fullmatch("[0-9a-f]{64}", key), "full remux fingerprint required"
    )
    job = state / "remux" / key
    fd = os.open(job, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _lock(fd)
        for name in ("proposal.json", "receipt.json"):
            _regular(job / name)
        proposal = read(job / "proposal.json")
        require(digest(proposal) == key, "remux proposal changed")
        saved = read(job / "receipt.json")
        record = saved.get("record") if isinstance(saved, dict) else None
        require(
            isinstance(record, dict)
            and saved.get("checksum") == digest(record)
            and record.get("fingerprint") == key,
            "remux receipt changed",
        )
        yield job, proposal, record
    finally:
        os.close(fd)


def _partial(job, record):
    name = record["partial"]
    require(re.fullmatch(r"[0-9a-f]{32}\.partial", name), "invalid remux stage")
    return job / name


def _discard_incomplete(job, record):
    path = _partial(job, record)
    if os.path.lexists(path):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            # A surviving FFmpeg child inherits the staging lock through the output fd.
            _lock(fd)
            require(_regular(path)[:2] == record["inode"], "remux partial replaced")
            path.unlink()
            _sync(job)
        finally:
            os.close(fd)


def _build(job, required, build, verify):
    require(shutil.disk_usage(job).free >= required, "insufficient space for remux")
    path = job / (uuid4().hex + ".partial")
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        _lock(fd)
        inode = list(filematch._key(os.fstat(fd)))[:2]
        _save(job, "writing", partial=path.name, inode=inode)
        try:
            build(fd)
        except ValueError as exc:
            if not shutil.disk_usage(job).free:
                raise ValueError(
                    "insufficient space during remux, free space and retry --confirm"
                ) from exc
            raise
        os.fsync(fd)
        key = _regular(path)
        require(key[:2] == inode and key[2], "empty or replaced remux partial")
        media = verify(path)
        body = filematch._digest(path, tuple(key))
        require("sha256" in body and _regular(path) == key, "remux partial changed")
    finally:
        os.close(fd)
    return _save(job, "verified", partial=path.name, identity=key, sha256=body["sha256"], media=media)


def _verify(path, record, *, links=1, linking=False):
    key = _regular(path, links)
    expected = record["identity"]
    # Adding or removing the staging link changes ctime. All other identity fields must agree.
    require(key[:4] == expected[:4] and (linking or key == expected), "remux output replaced")
    require(
        filematch._digest(path, tuple(key)).get("sha256") == record["sha256"]
        and _regular(path, links) == key,
        "remux output changed",
    )
    return key


def _advance(job, record, phase, key):
    return _save(
        job,
        phase,
        partial=record["partial"],
        identity=key,
        sha256=record["sha256"],
        media=record["media"],
    )


def publish(job, record, required, build, verify, current):
    output = job / "output.mkv"
    if record["phase"] == "published":
        _verify(output, record)
        return record
    if record["phase"] in {"proposed", "writing"}:
        require(not os.path.lexists(output), "remux output already occupied")
        if record["phase"] == "writing":
            _discard_incomplete(job, record)
        record = _build(job, required, build, verify)
    require(record["phase"] in {"verified", "linked"}, "remux withdrawn, make a new proposal")
    path = _partial(job, record)
    if record["phase"] == "verified":
        linked = os.path.lexists(output)
        _verify(path, record, links=2 if linked else 1, linking=linked)
        current()
        if not linked:
            os.link(path, output, follow_symlinks=False)
        key = _regular(output, 2)
        require(_regular(path, 2) == key and key[:4] == record["identity"][:4], "unexpected remux link")
        _sync(job)
        record = _advance(job, record, "linked", key)
    if os.path.lexists(path):
        require(_regular(output, 2) == _regular(path, 2) == record["identity"], "remux link changed")
        path.unlink()
        _sync(job)
    key = _verify(output, record, linking=True)
    return _advance(job, record, "published", key)


def withdraw(job, record, originals):
    if record["phase"] == "rolled_back":
        return record
    require(record["phase"] in {"published", "withdrawing"}, "finish remux before withdrawal")
    output = job / "output.mkv"
    if record["phase"] == "published" or os.path.lexists(output):
        key = _verify(output, record)
        originals()
        if record["phase"] == "published":
            record = _advance(job, record, "withdrawing", key)
        require(_regular(output) == key, "remux output changed before withdrawal")
        output.unlink()
    _sync(job)
    return _advance(job, record, "rolled_back", record["identity"])
