"""Derive optical volumes from inventory paths and local NFOs, without opening files."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath as Path

from .catalog import title_key, work_titles
from .companions import _ART, _IMAGES, _PAIR, _SUBDIRS, _SUBS, _names
from .disc_subtitles import LABEL, NUMBER, subtitles
from .layout import download_marker
from .signals import GENERIC, REVIEW_DIR, VIDEO, eligible
from .tree import parent, path_key, reserved_path

_MARKER = re.compile(r"(?i)(?:^|/)(?:bdmv|video_ts)/")
_POSSIBLE_VOLUME = re.compile(r"(?i)(?:disc|disk|dvd|bd)(?:[ ._-]+.+|\d.*)")
_IMAGE_NUMBER = re.compile(r"(.+?)[ ._-]+(?:disc|disk|dvd|bd|cd|d)[ ._-]*[0-9]{1,3}(?:[ ._-].*)?")
_STRUCTURE = {"bdmv", "video_ts", "certificate", "audio_ts", "uhd!", "aacs"}
_ENTRY = {"bdmv/index.bdmv", "video_ts/video_ts.ifo"}
_BONUS = {
    "extras": "extra",
    "extra": "extra",
    "featurettes": "extra",
    "bonus": "extra",
    "花絮": "extra",
    "samples": "sample",
    "sample": "sample",
    "样片": "sample",
    "trailers": "trailer",
    "trailer": "trailer",
    "预告片": "trailer",
}


@dataclass(frozen=True)
class Disc:
    root: str
    anchor: str
    members: dict[str, str]
    dirs: set[str]
    work: dict | None
    reason: str
    guarded: frozenset[str] = frozenset()


def _role(relative):
    parts = relative.casefold().split("/")
    if len(parts) == 1 and parts[0].endswith(".iso"):
        return "main"
    if _POSSIBLE_VOLUME.fullmatch(parts[0]) and len(parts) > 1:
        parts = parts[1:]
    if "/".join(parts) in _ENTRY:
        return "main"
    if parts[0] in _STRUCTURE:
        return "structure"
    suffix = Path(parts[-1]).suffix
    if suffix == ".nfo":
        return "metadata"
    if suffix in _SUBS:
        return "subtitle"
    if suffix in _IMAGES:
        return "artwork"
    if parts[0] in _BONUS:
        return _BONUS[parts[0]]
    return _BONUS.get(re.split(r"[._ -]", Path(parts[-1]).stem)[-1], "structure")


def _movie(info, label):
    if (
        not isinstance(info, dict)
        or info.get("type") != "movie"
        or info.get("error")
        or info.get("conflicts")
    ):
        return
    ident, year = info.get("tmdb"), str(info.get("year", ""))
    name = info.get("title")
    if type(ident) is not int or ident <= 0 or not isinstance(name, str) or not title_key(name):
        return
    match = LABEL.fullmatch(label)
    if not match or year != (match[2] or match[3]) or title_key(match[1]) != title_key(name):
        return
    return dict(
        kind="movie",
        id=ident,
        name=name,
        year=year,
        original=info.get("originaltitle", ""),
        season=None,
        episode=None,
    )


def _complete(paths):
    """Check navigation and payload together. A stream's size never identifies the main feature."""
    if "bdmv/index.bdmv" in paths:
        return (
            not any(p.startswith("video_ts/") for p in paths)
            and any(re.fullmatch(r"bdmv/playlist/[0-9]{5}\.mpls", p) for p in paths)
            and any(re.fullmatch(r"bdmv/stream/[0-9]{5}\.m2ts", p) for p in paths)
        )
    if "video_ts/video_ts.ifo" in paths:
        return not any(p.startswith("bdmv/") for p in paths) and any(
            re.fullmatch(r"video_ts/vts_(?!00)[0-9]{2}_1\.vob", p) and p[:-5] + "0.ifo" in paths
            for p in paths
        )
    return False


def _identity(rows, members, root, image, volumes, mixed):
    if any(
        rows[p]["kind"] != "file" or reserved_path(p) or rows[p].get("change") == "system"
        for p in members
    ):
        return None, "原盘含特殊节点或受保护路径"
    if any(rows[p].get("size", 0) <= 0 for p in members if members[p] in {"main", "structure"}):
        return None, "原盘含空文件或缺少大小记录"
    pairs = defaultdict(list)
    for p, role in members.items():
        item = Path(p)
        if role == "subtitle" and item.suffix.casefold() in _PAIR:
            if not rows[p].get("size"):
                return None, "原盘 IDX/SUB 字幕含空文件"
            pairs[item.with_suffix("")].append(item.suffix.casefold())
    if any(len(exts) != 2 or set(exts) != _PAIR for exts in pairs.values()):
        return None, "原盘 IDX/SUB 字幕缺少唯一的同名配对文件"
    label = Path(image).stem if image else Path(root).name
    if mixed:
        return None, "同目录存在其他作品或疑似多盘，附件归属尚未确认，整组原位保留"
    for p in members:
        relative = p.removeprefix(root + "/" if root else "")
        first, _, nested = relative.partition("/")
        if NUMBER.fullmatch(first):
            nested = nested.partition("/")[2]
        if (p != image and p.casefold().endswith(".iso")) or _MARKER.search(nested):
            return None, "原盘内还有其他镜像或光盘结构"

    def sources(base):
        names = {"movie", path_key(label), path_key(Path(base).name)}
        return [
            p
            for p, role in members.items()
            if role == "metadata" and parent(p) == base and path_key(Path(p).stem) in names
        ]

    metadata = sources(root)
    if image:
        if not any(path_key(Path(p).stem) == path_key(label) for p in metadata):
            return None, "ISO 镜像需要同名电影 NFO"
    else:
        if any(v and not NUMBER.fullmatch(v) for v in volumes):
            return None, "同级目录疑似多盘套装，碟号不明确"
        numbers = sorted(int(NUMBER.fullmatch(v)[1]) for v in volumes if v)
        if numbers and numbers != list(range(1, len(volumes) + 1)):
            return None, "多盘编号不连续或重复"
        top = bool(metadata)
        formats = set()
        for volume in sorted(volumes):
            base = f"{root}/{volume}".strip("/")
            paths = {path_key(p.removeprefix(base + "/" if base else "")) for p in members}
            if not _complete(paths):
                return None, "原盘导航文件、播放列表或媒体不完整"
            formats.add("BD" if "bdmv/index.bdmv" in paths else "DVD")
            if len(formats) > 1:
                return None, "套装混有蓝光与 DVD，需核对发行版本"
            if volume:
                local = sources(base)
                if not local and not top:
                    return None, "多盘缺少统一或逐盘电影 NFO"
                metadata.extend(local)
    works = [_movie(rows[p].get("nfo"), label) for p in metadata]
    if not works or not works[0] or any(w != works[0] for w in works):
        return None, "需要同盘电影 NFO 的 TMDB 编号、片名和年份与目录或镜像名一致"
    work = works[0]
    for provider in ("imdb", "tvdb"):
        values = {
            value
            for p, role in members.items()
            if role == "metadata" and (value := rows[p].get("nfo", {}).get(provider))
        }
        if len(values) > 1:
            return None, f"同盘 NFO 的 {provider.upper()} 编号不一致"
        recorded = next(
            (rows[p]["nfo"][provider] for p in metadata if rows[p]["nfo"].get(provider)), None
        )
        if recorded:
            work[provider] = recorded
    for p, role in members.items():
        if role != "metadata" or p in metadata:
            continue
        info = rows[p].get("nfo", {})
        if (
            info.get("conflicts")
            or info.get("type") in ("tvshow", "episodedetails", "season")
            or info.get("tmdb")
            and info["tmdb"] != work["id"]
            or info.get("type") == "movie"
            and info.get("title")
            and info.get("year")
            and (title_key(info["title"]) not in work_titles(work) or str(info["year"]) != work["year"])
        ):
            return None, "随盘资源的 NFO 指向其他作品"
    return work, ""


def _group(rows, root, paths, controls, *, image="", volumes=(), mixed=False, guarded=()):
    # A download marker belongs to the complete filename, including the extension.
    markers = {c for p in paths for c in controls.get(path_key(p), ())}
    paths = paths | markers
    dirs = {p for p in paths if rows[p]["kind"] == "dir"}
    members = {p: _role(p.removeprefix(root + "/" if root else "")) for p in sorted(paths - dirs)}
    active = [p for p in members if rows[p]["kind"] == "file" and eligible(p, rows[p])]
    anchor = min(active or members, key=lambda p: (members[p] != "main", p != image, p))
    work, reason = _identity(rows, members, root, image, volumes, mixed)
    return Disc(root, anchor, members, dirs, work, reason, frozenset(guarded))


def _standard(item):
    if download_marker(item):
        item = item.with_suffix("")
    return item.name.casefold() == "movie.nfo" or (
        item.suffix.casefold() in _IMAGES and item.stem.casefold() in _ART
    )


def _sidecar_stems(item):
    if download_marker(item):
        item = item.with_suffix("")
        if item.suffix.casefold() == ".iso":
            return {path_key(item.stem)}
    ext = item.suffix.casefold()
    if ext in _SUBS | _IMAGES | {".nfo"}:
        return {stem for stem, _ in _names(item.stem, ext)}
    return set()


def protected_members(rows, groups):
    """Keep ambiguous image sidecars and generic artwork out of ordinary video matching."""
    members = {p for group in groups for p in group.members.keys() | group.guarded}
    images = defaultdict(set)
    for p in members:
        if p.casefold().endswith(".iso"):
            images[parent(p)].add(path_key(Path(p).stem))
    roots = {group.root for group in groups}
    roots.update(
        parent(p)
        for p, row in rows.items()
        if row["kind"] == "dir" and p.rpartition("/")[2].casefold() in {"bdmv", "video_ts"}
    )
    if roots:
        for p in rows:
            folder = parent(p)
            if folder not in roots or p in members:
                continue
            item = Path(p)
            if _standard(item) or images[folder] & _sidecar_stems(item):
                members.add(p)
    return members


def _bonus_stem(item):
    """Use explicit bonus names, including incomplete trailers without the final file."""
    video = item.with_suffix("") if download_marker(item) else item
    if video.suffix.casefold() in VIDEO - {".iso"} and _role(video.name) in {
        "sample",
        "trailer",
        "extra",
    }:
        return path_key(video.stem)
    return ""


def _bonus_prefix(stem):
    return title_key("".join(re.split(r"[._ -]+", stem)[:-1]))


def _paired_resources(rows, root, paths, volumes, label):
    """Gather bonus stems and control files before linking their companions."""
    mixed_set = False
    local_images = defaultdict(set)
    clips = defaultdict(set)
    controls = defaultdict(set)
    for p in paths:
        if rows[p]["kind"] == "dir":
            continue
        folder = parent(p)
        if folder != root and not (parent(folder) == root and Path(folder).name in volumes):
            continue
        item = Path(p)
        if download_marker(item):
            controls[path_key(str(item.with_suffix("")))].add(p)
        if p.casefold().endswith(".iso"):
            local_images[folder].add(path_key(item.stem))
        if stem := _bonus_stem(item):
            clips[folder].add(stem)
            prefix = _bonus_prefix(stem)
            if prefix and prefix != title_key(label):
                mixed_set = True
    return controls, clips, local_images, mixed_set


def _groups_at(rows, root, paths, volumes, images):
    """Assign only recognized branches to a disc. ISO sidecars require a unique matching stem."""
    dedicated = bool(
        root and Path(root).name.casefold() not in GENERIC and not REVIEW_DIR.fullmatch(root)
    )
    tree, extras = set(), set()
    named = defaultdict(set)
    videos = set()
    numbered = any(volumes)
    subfolders = defaultdict(set)
    bonus_files = defaultdict(set)
    observed_volumes = set(volumes)
    label = path_key(Path(root).name)
    controls, clips, local_images, mixed_set = _paired_resources(rows, root, paths, volumes, label)
    for p in paths:
        rel = p.removeprefix(root + "/" if root else "")
        first, _, tail = rel.partition("/")
        key = first.casefold()
        if numbered and (
            first in volumes or _POSSIBLE_VOLUME.fullmatch(first) and not LABEL.fullmatch(first)
        ):
            volumes.add(first)
            if first not in observed_volumes:
                # It may be an unfinished volume. Its files cannot leave independently.
                tree.add(p)
                mixed_set = True
                continue
            branch = tail.partition("/")[0].casefold()
            local = Path(tail)
            if branch in _SUBDIRS:
                subfolders[first].add(p)
            elif not tail or branch in _STRUCTURE | _BONUS.keys():
                tree.add(p)
            elif "/" not in tail and (
                _standard(local)
                or local.suffix.casefold() == ".iso"
                or _bonus_stem(local)
                or _sidecar_stems(local) & (local_images[parent(p)] | clips[parent(p)] | {label, key})
            ):
                tree.add(p)
            else:
                mixed_set = True
                if title_key(label) and title_key(local.stem).startswith(title_key(label)):
                    tree.add(p)
            continue
        if volumes and key in _STRUCTURE:
            tree.add(p)
            continue
        item = Path(p)
        if key in _SUBDIRS:
            subfolders[""].add(p)
            continue
        if key in _BONUS or _standard(item) and parent(p) == root:
            extras.add(p)
            continue
        if parent(p) != root or rows[p]["kind"] == "dir":
            continue
        ext = item.suffix.casefold()
        if stem := _bonus_stem(item):
            bonus_files[_bonus_prefix(stem)].add(p)
            extras.add(p)
        elif ext in VIDEO and ext != ".iso":
            videos.add(path_key(item.stem))
        for stem in _sidecar_stems(item):
            named[stem].add(p)
    for stem in clips[root]:
        extras.update(named[stem])
        bonus_files[_bonus_prefix(stem)].update(named[stem])
    owners = {path_key(Path(p).stem) for p in images}
    if volumes and dedicated:
        owners.add(label)
    linked, held, guarded = subtitles(rows, root, subfolders[""], owners, videos)
    sets = defaultdict(list)
    sidecars = defaultdict(set)
    for p in sorted(images):
        stem = path_key(Path(p).stem)
        number = _IMAGE_NUMBER.fullmatch(stem)
        key = number[1] if number else stem
        sets[key].append(p)
        sidecars[key].update(named[stem])
        sidecars[key].update(bonus_files[title_key(stem)])
        sidecars[key].update(linked[stem])
        if stem in held:
            held.add(key)
    claims = Counter(p for paths in sidecars.values() for p in paths)
    guarded.update(p for p, count in claims.items() if count > 1)
    contested = {p for stem in videos for p in named[stem]}
    # An explicit image attachment cannot also be a generic extra of the parent
    # movie. Disputed names stay outside every group and are held in place.
    extras.difference_update(claims)
    if volumes:
        for volume, contents in subfolders.items():
            if not volume:
                continue
            # A numbered disc directory must be copied completely or not at all.
            base = f"{root}/{volume}".strip("/")
            volume_links, conflicts, unbound = subtitles(
                rows, base, contents, {label, path_key(volume)}, set()
            )
            owned = set().union(*volume_links.values())
            tree.update(owned)
            guarded.update(unbound)
            mixed_set |= bool(conflicts or contents != owned)
        if dedicated:
            tree.update(extras)
            tree.update(linked[label])
            mixed_set |= label in held
            tree.update(named[label])
        yield _group(
            rows,
            root,
            tree,
            controls,
            volumes=volumes,
            guarded=guarded,
            mixed=bool(images or videos or mixed_set or not dedicated),
        )
    for key, family in sets.items():
        companions = {p for p in sidecars[key] if claims[p] == 1 and p not in tree}
        files = set(family) | companions
        mixed = bool(
            len(family) > 1
            or key in held
            or key in videos
            or companions != sidecars[key]
            or contested & companions
        )
        if dedicated and not volumes and label == key:
            # Keep shared resources on hold with this image, even after another movie leaves.
            files.update(extras)
            mixed |= bool(extras and (videos or len(images) > 1 or mixed_set))
        image = min(family, key=lambda p: path_key(Path(p).stem) != key)
        yield _group(rows, root, files, controls, image=image, mixed=mixed, guarded=guarded)


def discover(rows) -> list[Disc]:
    """Index only volumes with physical members. Empty source directories survive successful moves."""
    bases, independent = set(), set()
    volumes, images = defaultdict(set), defaultdict(set)
    for path, row in rows.items():
        if row["kind"] == "dir":
            continue
        if match := _MARKER.search(path):
            bases.add(path[: match.start()])
        elif path.lower().endswith(".iso"):
            base = parent(path)
            if NUMBER.fullmatch(Path(base).name):
                bases.add(base)
            else:
                images[base].add(path)
        elif path.lower().endswith(".nfo") and row.get("nfo"):
            base = parent(path)
            label = Path(base).name
            if path_key(Path(path).stem) in {"movie", path_key(label)} and _movie(row["nfo"], label):
                independent.add(base)
    # Only a movie-specific folder can group differently named sibling volumes. A collector
    # such as Movies or _Incoming can also contain independent, fully identified discs.
    numbered = {b for b in bases if NUMBER.fullmatch(Path(b).name)}
    sets = {parent(b) for b in numbered if LABEL.fullmatch(Path(parent(b)).name)}
    for base in bases:
        if base in numbered or parent(base) in sets and base not in independent:
            volumes[parent(base)].add(Path(base).name)
        else:
            volumes[base].add("")
    roots = volumes.keys() | images.keys()
    if not roots:
        return []
    nearby = defaultdict(list)
    for path in rows:
        base = parent(path)
        while True:
            if base in roots:
                nearby[base].append(path)
            if not base:
                break
            base = parent(base)
    groups = []
    claimed = set()
    for root in sorted(roots):
        if root in claimed:
            continue
        for group in _groups_at(rows, root, nearby[root], volumes[root], images[root]):
            if group.anchor in claimed:
                continue
            groups.append(group)
            claimed.update(group.dirs)
            claimed.update(group.members)
    return groups
