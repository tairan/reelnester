"""Local, no-clobber transfers. The caller serializes jobs and commits each save."""

import errno
import hashlib
import os
import shutil
import stat
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

from .index_walk import check_mounts, stamp
from .signals import TYPES
from .tree import path_key, require
from .worker import _mutable

_LINK_UNAVAILABLE = {
    errno.EXDEV,
    errno.ENOTSUP,
    errno.EOPNOTSUPP,
    errno.ENOSYS,
    errno.EPERM,
    errno.EACCES,
    errno.EMLINK,
}
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE = os.O_NOFOLLOW | os.O_NONBLOCK
_CHUNK = 1024 * 1024


def _identity(info):
    return [info.st_dev, info.st_ino]


def check_group_read(options):
    if "copy_read_gid" in options:
        gid = options["copy_read_gid"]
        require(
            options["strategy"] == "copy" and type(gid) is int and 0 <= gid < 2**32 - 1,
            "copy_read_gid requires copy strategy and a numeric group ID",
        )


def _reader(job, item):
    if item["dst"].partition("/")[0] in TYPES:
        return job.get("copy_read_gid")
    return None


def _directory(fd, gid, *, created=False):
    if gid is None:
        return
    info = os.fstat(fd)
    require(info.st_gid == gid, "library directory must inherit copy_read_gid")
    if created:
        require(stat.S_IMODE(info.st_mode) & ~stat.S_ISGID == 0o750, "unexpected library mode")
        os.fsync(fd)
    require(info.st_mode & 0o050 == 0o050, "library group needs directory read and search")


def _shared_mkdir(fd, part):
    """A single mkdir must be resumable even if the caller's umask is 077."""
    # Isolate the umask from other threads. Keep the name out of the process list
    # and operate relative to the pinned parent, never chmod an existing directory.
    script = "import os, sys\nos.mkdir(sys.stdin.buffer.read(), 0o750, dir_fd=int(sys.argv[1]))"
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", script, str(fd)],
        pass_fds=(fd,),
        input=os.fsencode(part),
        umask=0o027,
        env={},
        stderr=subprocess.DEVNULL,
    )
    if result.returncode:
        raise OSError("could not create library directory")


def _validate(job):
    root, target = Path(job["root"]), Path(job["target"])
    left, right = Path(path_key(str(root))), Path(path_key(str(target)))
    require(
        job["origin"] != job["destination"]
        and left != right
        and left not in right.parents
        and right not in left.parents,
        "overlapping roots",
    )
    for path, binding in ((root, job["origin"]), (target, job["destination"])):
        require(list(stamp(path)) == binding, "arrival root replaced")
        check_mounts(path)
    require(job["phase"] in ("ready", "transferring", "removing", "done"), "invalid transfer phase")
    strategy = job["strategy"]
    check_group_read(job)
    require(
        strategy in ("auto", "copy", "hardlink", "move") and type(job["seeding"]) is bool,
        "invalid strategy",
    )
    require(strategy != "move" or not job["seeding"], "move would remove a seeding source")
    same = job["origin"][0] == job["destination"][0]
    require(strategy != "hardlink" or same, "hard links require the same volume")
    items = job["items"]
    require(
        items and len({item["inode"] for item in items}) == len(items), "empty group or aliased sources"
    )
    reserved = {}
    for item in items:
        src, dst = item["src"], item["dst"]
        _mutable(src)
        _mutable(dst, new=True)
        require((src.split("/")[0] if "/" in src else ".") == job["group"], "source outside group")
        require(Path(src).suffix.casefold() == Path(dst).suffix.casefold(), "changed file extension")
        for parent in Path(dst).parents:
            key = path_key(str(parent))
            require(reserved.setdefault(key, parent) == parent, "ambiguous destination directory")
        require(path_key(dst) not in reserved, "conflicting destinations")
        reserved[path_key(dst)] = None
    return "hardlink" if same and strategy != "copy" else "copy"


def _writable(fd):
    require(os.access(".", os.W_OK | os.X_OK, dir_fd=fd), "directory not writable")


@contextmanager
def _parent(job, item, key, *, create=False, preview=False):
    """Walk components without following links. Pin the parent for the operation."""
    root, binding = ("root", "origin") if key == "src" else ("target", "destination")
    device, inode = job[binding]
    folder = os.open(job[root], _DIRECTORY)
    try:
        require(_identity(os.fstat(folder)) == [device, inode], "arrival root changed")
        gid = _reader(job, item) if key == "dst" else None
        _directory(folder, gid)
        parts = item[key].split("/")
        for index, part in enumerate(parts):
            aliases = [entry for entry in os.listdir(folder) if path_key(entry) == path_key(part)]
            require(not aliases or aliases == [part], "case or Unicode path conflict")
            # Check the actual parent of every new object, including a file
            # whose entire directory chain already existed at preflight.
            if not aliases and gid is not None and (preview or create) and sys.platform == "linux":
                require(
                    gid == os.getegid() or os.fstat(folder).st_mode & stat.S_ISGID,
                    "use copy_read_gid as the primary group or setgid on the library directory",
                )
            if index == len(parts) - 1:
                yield folder, part
                return
            if not aliases and preview:
                _writable(folder)
                yield None, None
                return
            if not aliases and create:
                if gid is not None:
                    _shared_mkdir(folder, part)
                else:
                    os.mkdir(part, 0o700 if "copy_read_gid" in job else 0o777, dir_fd=folder)
                os.fsync(folder)
            child = os.open(part, _DIRECTORY, dir_fd=folder)
            os.close(folder)
            folder = child
            require(os.fstat(folder).st_dev == device, "nested transfer volume")
            _directory(folder, gid, created=not aliases and create)
    finally:
        os.close(folder)


def _stat(fd, name):
    try:
        result = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    require(stat.S_ISREG(result.st_mode), "symlink or special file")
    return result


def _source(job, item, info, *, initial=False):
    require(
        info is not None
        and _identity(info) == [job["origin"][0], item["inode"]]
        and info.st_size == item["size"]
        and info.st_mtime_ns == item["mtime"]
        and (not initial or info.st_ctime_ns == item["ctime"]),
        "arrival source changed",
    )


def preflight(job):
    """Check the whole group without creating directories or probing by writing."""
    try:
        preferred = _validate(job)
        for item in job["items"]:
            with _parent(job, item, "src") as (fd, name):
                _source(job, item, _stat(fd, name), initial=True)
                require(os.access(name, os.R_OK, dir_fd=fd), "source not readable")
                if job["strategy"] == "move":
                    _writable(fd)
            with _parent(job, item, "dst", preview=True) as (fd, name):
                if fd is not None:
                    require(_stat(fd, name) is None, "occupied destination")
                    _writable(fd)
        return preferred
    except OSError as error:
        raise ValueError("unavailable or unsafe transfer path") from error


def _read(fd, name, info, *, full=True):
    with os.fdopen(os.open(name, os.O_RDONLY | _FILE, dir_fd=fd), "rb") as stream:
        require(_identity(os.fstat(stream.fileno())) == _identity(info), "file replaced before read")
        digest = hashlib.file_digest(stream, "sha256").hexdigest() if full else None
    current = _stat(fd, name)
    require(
        current is not None
        and _identity(current) == _identity(info)
        and current.st_ctime_ns == info.st_ctime_ns,
        "file changed during read",
    )
    return digest


def _copy(job, item, save, src, name, dst, out):
    """Only append to our own exclusive copy after proving its existing prefix."""
    flags = os.O_RDWR | os.O_APPEND | _FILE
    if "output" not in item:
        flags |= os.O_CREAT | os.O_EXCL
    with os.fdopen(os.open(out, flags, 0o600, dir_fd=dst), "r+b") as target:
        fd = target.fileno()
        if "output" not in item:
            os.fsync(dst)
            item["output"] = _identity(os.fstat(fd))
            save(job)
        info = os.fstat(fd)
        require(
            _identity(info) == item["output"]
            and stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_size <= item["size"],
            "partial copy changed",
        )
        with os.fdopen(os.open(name, os.O_RDONLY | _FILE, dir_fd=src), "rb") as source:
            _source(job, item, os.fstat(source.fileno()))
            target.seek(0)
            while block := target.read(_CHUNK):
                require(source.read(len(block)) == block, "partial copy differs from source")
            shutil.copyfileobj(source, target, _CHUNK)
            target.flush()
            if (gid := _reader(job, item)) is not None:
                info = os.fstat(fd)
                require(
                    _identity(info) == item["output"]
                    and info.st_gid == gid
                    and info.st_nlink == 1
                    and info.st_size == item["size"],
                    "check completed copy identity and copy_read_gid",
                )
                os.fchmod(fd, 0o640)
            os.fsync(fd)


def _publish(job, item, method, save):
    with _parent(job, item, "src") as (src, name):
        info = _stat(src, name)
        fresh = "method" not in item
        _source(job, item, info, initial=fresh)
        if fresh:
            item.update(method=method, sha256=_read(src, name, info))
            save(job)
        elif item["method"] == "copy":
            require(_read(src, name, info) == item["sha256"], "source changed during interruption")
        with _parent(job, item, "dst", create=True) as (dst, out):
            existing = _stat(dst, out)
            if item["method"] == "hardlink":
                if existing is None:
                    _source(job, item, _stat(src, name), initial=True)
                    try:
                        os.link(name, out, src_dir_fd=src, dst_dir_fd=dst, follow_symlinks=False)
                    except OSError as error:
                        if job["strategy"] == "hardlink" or error.errno not in _LINK_UNAVAILABLE:
                            raise
                        item["method"] = "copy"
                        save(job)
                else:
                    # A crash between link and save leaves a provable second name.
                    require(not fresh and _identity(existing) == _identity(info), "occupied destination")
            if item["method"] == "copy":
                require((existing is not None) == ("output" in item), "unrecorded or missing copy")
                _copy(job, item, save, src, name, dst, out)
            else:
                item["output"] = _identity(info)
            os.fsync(dst)
            result = _stat(dst, out)
            require(
                result is not None
                and _identity(result) == item["output"]
                and result.st_size == item["size"],
                "unexpected transfer output",
            )
            item.update(published=True, output_mtime=result.st_mtime_ns)
            save(job)


def _verify_files(job, *, full=True):
    """Reopen each original and output independently, including hard links."""
    checked = {}
    for item in job["items"]:
        with _parent(job, item, "dst") as (fd, name):
            output = _stat(fd, name)
            require(
                item.get("published")
                and output is not None
                and _identity(output) == item["output"]
                and output.st_size == item["size"]
                and output.st_mtime_ns == item["output_mtime"],
                "published file changed",
            )
            if (gid := _reader(job, item)) is not None:
                require(
                    output.st_gid == gid and stat.S_IMODE(output.st_mode) == 0o640,
                    "unexpected shared copy permissions",
                )
            digest = _read(fd, name, output, full=full)
            require(not full or digest == item["sha256"], "destination checksum mismatch")
            times = checked[item["src"]] = dict(output_ctime=output.st_ctime_ns)
        if item.get("removed"):
            require(job["strategy"] == "move", "missing retained original")
            continue
        with _parent(job, item, "src") as (fd, name):
            source = _stat(fd, name)
            if source is None and job["phase"] == "removing" and item.get("removing"):
                continue
            _source(job, item, source)
            digest = _read(fd, name, source, full=full)
            require(not full or digest == item["sha256"], "source checksum mismatch")
            times["source_ctime"] = source.st_ctime_ns
    return checked


def verify(job, *, full=True):
    """Recheck a receipt. Repeated triggers may omit hashing unchanged, readable files."""
    _validate(job)
    require(job["phase"] == "done", "incomplete transfer")
    checked = _verify_files(job, full=full)
    for item in job["items"]:
        require(
            all(item.get(key) == value for key, value in checked[item["src"]].items()),
            "file changed since delivery",
        )


def _remove(job, save, check_ready):
    checked = _verify_files(job)
    for item in job["items"]:
        if item.get("removed"):
            continue
        if not item.get("removing"):
            item["removing"] = True
            save(job)
        times = checked[item["src"]]
        if item is job["items"][0] and "source_ctime" in times:
            check_ready()
        with _parent(job, item, "src") as (src, name), _parent(job, item, "dst") as (dst, out):
            source, output = _stat(src, name), _stat(dst, out)
            if "source_ctime" in times:
                _source(job, item, source)
                require(
                    output is not None
                    and _identity(output) == item["output"]
                    and source.st_ctime_ns == times["source_ctime"]
                    and output.st_ctime_ns == times["output_ctime"],
                    "files changed after verification",
                )
                os.unlink(name, dir_fd=src)
            else:
                require(source is None, "unexpected source after interrupted removal")
            os.fsync(src)
        item["removed"] = True
        save(job)


def advance(job, save, check_ready):
    """Continue from a committed intent. Only move may release original names."""
    if job["phase"] == "done":
        return verify(job)
    if job["phase"] == "ready":
        preflight(job)
        job["phase"] = "transferring"
        save(job)
    method = _validate(job)
    if job["phase"] == "transferring":
        check_ready()
        for item in job["items"]:
            if not item.get("published"):
                _publish(job, item, method, save)
        if job["strategy"] == "move":
            job["phase"] = "removing"
            save(job)
        else:
            check_ready()
    if job["phase"] == "removing":
        require(job["strategy"] == "move", "removal forbidden by policy")
        _remove(job, save, check_ready)
    checked = _verify_files(job)
    for item in job["items"]:
        item.update(checked[item["src"]])
    job["phase"] = "done"
    save(job)
