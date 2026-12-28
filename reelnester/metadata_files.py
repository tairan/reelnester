"""Resolve an explicit local mapping. Only publish complete trees in private state."""

import hashlib
import os
import re
import stat
import tempfile
from pathlib import Path

from . import companions
from .signals import EXTRA_EPISODE, VIDEO, _explicit_episode
from .tree import digest, path_key, require, reserved_path

NAMES = {"movie": "movie.nfo", "tvshow": "tvshow.nfo", "season": "season.nfo", "collection": "set.nfo"}
_IMAGES = companions._IMAGES | {".bmp", ".gif", ".tif", ".tiff", ".jpe"}


def unique_keys(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result), "duplicate metadata key")
    return result


def relative(name):
    require(
        isinstance(name, str)
        and name
        and len(name.encode()) <= 2048
        and not reserved_path(name)
        and not re.search(r'[\x00-\x1f\\:*?"<>|]', name)
        and all(
            part and len(part.encode()) <= 255 and part == part.strip(" .") for part in name.split("/")
        ),
        "expected a visible relative library directory",
    )
    return name


def regular(path, limit):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_size <= limit, "expected a bounded regular file")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        data = stream.read(limit + 1)
    current = path.lstat()
    require(
        len(data) == info.st_size
        and os.path.samestat(info, current)
        and current.st_mtime_ns == info.st_mtime_ns,
        "file changed while reading",
    )
    return data


def _existing(directory, names):
    """Reject ambiguous portable names even on case-sensitive filesystems."""
    keys = {path_key(name) for name in names}
    require(len(keys) == len(names), "ambiguous sibling paths")
    return sorted((directory / name for name in names), key=lambda p: p.name)


_ROLE = r"(?:poster|folder|cover|front)[0-9]*(?:[ ._-].*)?"
_SEASON = re.compile(
    rf"(?:^|[ ._-])(?:season[ ._-]*(0*[0-9]{{1,3}}|specials)|s(0*[0-9]{{1,3}}))(?:[ ._-]+{_ROLE})?$"
)
_ART = re.compile(rf"(?:^|[ ._-]){_ROLE}$")


def _season(stem):
    if match := _SEASON.search(stem):
        tag = match[1] or match[2]
        return 0 if tag == "specials" else int(tag)


def _episode_image(stem, episodes):
    # Split only at a complete video stem. A title can contain "Cover" or end in "Season 1".
    if stem in episodes:
        return True
    return any(
        stem[:i].rstrip(" ._-") in episodes
        and (
            re.fullmatch(_ROLE, stem[i + 1 :])
            or re.split(r"[ ._-]", stem[i + 1 :], maxsplit=1)[0].rstrip("0123456789") in companions._ART
        )
        for i, sep in enumerate(stem)
        if sep in " ._-"
    )


def _poster(stem, folder, videos):
    return (
        stem in videos
        or stem == path_key(folder.name)
        or _ART.search(stem)
        or stem in {"movie", "tvshow", "set", "collection"}
    )


def _nfo(kind, directory, stem):
    # A season inherits every series-level conflict, even with no series target.
    return (
        kind == "movie"
        or stem in {"movie", "tvshow", "set", "collection"}
        or stem == Path(NAMES[kind]).stem
        or stem == path_key(directory.name)
    )


def inspect(root, item):
    kind, number = item["kind"], item["season"]
    directory = root
    device = root.stat().st_dev
    for part in item["directory"].split("/"):
        matches = [p for p in os.listdir(directory) if path_key(p) == path_key(part)]
        require(matches == [part], "missing, ambiguous or inexact directory spelling")
        directory /= part
        info = directory.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_dev == device, "unsafe metadata directory")
    fingerprint = {"directory": info.st_ino, "files": {}}
    nfos, posters, parents = [], [], []
    local = _existing(directory, os.listdir(directory))

    def remember(path, limit):
        data = regular(path, limit)
        key = str(path.relative_to(root))
        fingerprint["files"][key] = hashlib.sha256(data).hexdigest()
        return key, data

    def scan(paths, parent=False):
        videos = {path_key(p.stem) for p in paths if p.suffix.lower() in VIDEO}
        episodes = set()
        if kind in ("tvshow", "season"):
            episodes = {
                v
                for v in videos
                if _explicit_episode(v)
                or EXTRA_EPISODE.search(v)
                or re.match(r"^[0-9]{1,3}(?:$|[ ._-])", v)
            }
        for path in paths:
            stem = path_key(path.stem)
            ext = path.suffix.lower()
            if ext in _IMAGES and episodes and _episode_image(stem, episodes):
                continue
            scope = _season(stem) if kind in ("season", "tvshow") else None
            seasonal = scope is not None and scope == number and stem not in episodes
            if ext == ".nfo":
                if parent and _nfo("tvshow", directory.parent, stem):
                    parents.append(remember(path, 1048576))
                elif seasonal or (not parent and _nfo(kind, directory, stem)):
                    nfos.append(remember(path, 1048576))
            elif ext in _IMAGES and (
                seasonal or (not parent and scope is None and _poster(stem, directory, videos))
            ):
                posters.append(remember(path, 16 * 1024 * 1024)[0])

    scan(local)
    if kind == "season":
        scan(_existing(directory.parent, os.listdir(directory.parent)), True)
    return digest(fingerprint), nfos, posters, parents


def private(directory):
    require(not directory.is_symlink(), "symbolic link in metadata state")
    directory.mkdir(exist_ok=True, mode=0o700)
    return directory


def verify(folder, files):
    """An existing export belongs to the user. Accept only the complete original tree."""
    require(not folder.is_symlink() and folder.is_dir(), "missing or unsafe metadata export")
    expected = {str(p) for name in files for p in Path(name).parents if p != Path(".")}
    seen = set()
    for path in folder.rglob("*"):
        name = str(path.relative_to(folder))
        require(not path.is_symlink(), "link in metadata export")
        if path.is_dir():
            require(name in expected, "unexpected directory in metadata export")
        else:
            require(
                name in files and regular(path, len(files[name])) == files[name],
                "changed metadata export",
            )
            seen.add(name)
    require(seen == files.keys(), "incomplete metadata export")


def publish(folder, files):
    if folder.exists() or folder.is_symlink():
        verify(folder, files)
        return False
    with tempfile.TemporaryDirectory(dir=folder.parent) as temporary:
        stage = Path(temporary) / "ready"
        for name, data in files.items():
            path = stage / name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(data)
        verify(stage, files)
        require(not folder.exists() and not folder.is_symlink(), "occupied metadata export")
        stage.rename(folder)
    return True
