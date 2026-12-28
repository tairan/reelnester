"""Resolve library roots and versions globally before formatting any video path."""

import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import count
from pathlib import PurePosixPath as Path

from .catalog import work_key
from .companions import _IMAGES, _SUBDIRS, _SUBS, _names
from .quality import DUPLICATES, choose, summary
from .signals import TYPES, VIDEO, code, disc_members
from .tree import digest, norm, parent, path_key, reserved_path


def component(text, limit=180):
    """Make one portable component, counting UTF-8 bytes instead of characters."""
    text = norm(text).translate(str.maketrans(':/\\*?"<>|', "：／＼＊？＂＜＞｜"))
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text).strip(" .")
    if not text:
        return "untitled-" + digest(text)[:10]
    if len(text.encode()) <= limit:
        return text
    return text.encode()[: limit - 11].decode(errors="ignore") + "-" + digest(text)[:10]


def _resolution(signal):
    w, h = (signal.stream.get(k, 0) for k in ("width", "height"))
    for width, height in ((3840, 2160), (1920, 1080), (1280, 720)):
        tagged = re.search(rf"(?i)(?<!\d){height}p(?!\d)", Path(signal.path).stem)
        if (
            (w == width and 0 < h <= height)
            or (h == height and 0 < w <= width)
            or (tagged and width - 16 <= w <= width and 0 < h <= height)
        ):
            return f"{height}p"
    return ""


VERSION_MARKERS = (
    (r"DV|DOVI|Dolby[ .-]?Vision", "DV"),
    (r"HDR10\+", "HDR10+"),
    (r"HDR10(?!\+)", "HDR10"),
    (r"HDR", "HDR"),
    (r"SDR", "SDR"),
    (r"DVDScr", "DVDScr"),
    (r"EXTENDED|加长版", "Extended"),
    (r"Director(?:['’]?s)?[ .-]?Cut|导演剪辑版", "Director Cut"),
    (r"UNCUT", "Uncut"),
    (r"THEATRICAL|院线版", "Theatrical"),
    (r"FINAL[ .-]?CUT|终极剪辑版", "Final Cut"),
    (r"NC-17", "NC-17"),
    (r"HQCAM|CAMRip", "CAM"),
    (r"REMUX", "REMUX"),
    (r"国粤双语", "国粤双语"),
    (r"国语", "国语"),
)


def _markers(path):
    stem = Path(path).stem
    return [
        label
        for pattern, label in VERSION_MARKERS
        if re.search(rf"(?i)(?<![a-z0-9])(?:{pattern})(?![a-z0-9])", stem)
    ]


def _labelled_resolution(path):
    matches = set(re.findall(r"(?i)\[(720p|1080p|2160p)(?=\]| )", Path(path).stem.lower()))
    return next(iter(matches)) if len(matches) == 1 else ""


def _identity(m):
    return work_key(m["kind"], m["id"])


def _slot(m):
    return _identity(m), m["season"], m["episode"]


def _default_root(media, paths):
    category = "TV Shows" if media["kind"] == "tv" else "Movies"
    if all("Anime & Variety" in Path(p).parts[:-1] for p in paths):
        category = "Anime & Variety"
    return f"{category}/{component(media['name'])} ({media['year']})"


def _select_roots(rows, catalog, decisions):
    by_work = defaultdict(list)
    for p, d in decisions.items():
        if d.media:
            by_work[_identity(d.media)].append(p)
    active = defaultdict(set)
    for p, row in rows.items():
        if row["kind"] == "file" and row.get("change") != "system" and Path(p).suffix.lower() in VIDEO:
            active["/".join(p.split("/")[:2])].add(p)
    roots = {}
    owners = defaultdict(set)
    for key, dirs in catalog.roots.items():
        for folder in dirs:
            owners[path_key(folder)].add(key)
    for key, paths in by_work.items():
        root = (
            catalog.usable_root(key)
            if key in catalog.roots
            else _default_root(decisions[paths[0]].media, paths)
        )
        if root and key not in catalog.roots and root in rows:
            # An unverified same-named folder must not absorb unrelated files.
            if not active[root] or not active[root].issubset(paths):
                continue
        if root:
            roots[key] = root
            owners[path_key(root)].add(key)
    return {key: path for key, path in roots.items() if len(owners[path_key(path)]) == 1}


def _occupied(rows, roots, decisions):
    """Reserve the entire logical episode, even when the container extension differs."""
    reserved = defaultdict(list)
    reverse = {path_key(folder): key for key, folder in roots.items()}
    for path, row in rows.items():
        if (
            row["kind"] != "file"
            or row.get("change") == "system"
            or Path(path).suffix.lower() not in VIDEO
        ):
            continue
        parts = path.split("/")
        if len(parts) < 3 or parts[0] not in TYPES:
            continue
        key = reverse.get(path_key("/".join(parts[:2])))
        if not key:
            continue
        if path in decisions and decisions[path].media and _identity(decisions[path].media) == key:
            continue
        if key.startswith("tv/"):
            season, number, _, multiple = code(Path(path).stem)
            if multiple or season is None or not number:
                reserved[key, "unknown", None].append(path)
                continue
        else:
            season = number = None
        reserved[key, season, number].append(path)
    return reserved


def _destination(root, media, version, suffix):
    stem = Path(root).name
    if media["kind"] == "tv":
        season = media["season"]
        root += f"/Season {season:02}"
        stem += f" - S{season:02}E{media['episode']:02}"
    if version:
        stem += f" [{version}]"
    return f"{root}/{component(stem, 255 - len(suffix.encode()))}{suffix}"


_EDITS = {"Extended", "Director Cut", "Uncut", "NC-17", "Theatrical", "Final Cut"}
_LABELS = [
    (re.compile(rf"(?:{pattern}|{re.escape(name)})(?:\s+|$)", re.I), name)
    for pattern, name in VERSION_MARKERS
]
_TECH = re.compile(
    r"(?:\d{3,4}p|[248]k|uhd|fhd|avc|hevc|[hx]\.?26[45]|(?:8|10|12)[ .-]?bit|"
    r"blu[ .-]?ray|web[ .-]?(?:dl|rip))(?:\s+|$)",
    re.I,
)


def _reviewed_edition(value):
    value = norm(value).strip()
    for pattern, name in _LABELS:
        if name in _EDITS and pattern.fullmatch(value):
            return name.casefold()
    return value.casefold()


def edition(path, media):
    if media.get("edition"):
        return _reviewed_edition(media["edition"])
    return " ".join(m.casefold() for m in _markers(path) if m in _EDITS)


def _read_labels(labels):
    """Accept legacy labels in any order and keep a reviewed custom suffix intact."""
    cuts, custom = set(), []
    for label in labels:
        text = norm(label).strip().casefold()
        if re.fullmatch(r"main-[0-9a-f]{10}(?:-\d+)?", text):
            continue
        while text:
            if text.startswith("edition="):
                return _reviewed_edition(text.removeprefix("edition="))
            if match := _TECH.match(text):
                text = text[match.end() :]
                continue
            for pattern, name in _LABELS:
                if match := pattern.match(text):
                    if name in _EDITS:
                        cuts.add(name)
                    text = text[match.end() :]
                    break
            else:
                custom.append(text)
                break
    return " ".join(custom) or " ".join(name.casefold() for _, name in _LABELS if name in cuts)


def archived_edition(path):
    """Read only the trailing version labels of a canonical library name."""
    suffix = re.search(r"(?: \[[^\[\]]+\])+$", Path(path).stem)
    if not suffix:
        return ""
    return _read_labels(re.findall(r"\[([^\[\]]+)\]", suffix[0]))


@dataclass(frozen=True)
class Group:
    root: str
    slot: tuple
    edition: str
    incoming: tuple
    incumbents: tuple
    blocked: bool

    @property
    def members(self):
        return tuple(sorted(self.incoming + self.incumbents))


def canonical_incumbent(path, root, season, number):
    """Only an actual library feature or season file may yield its spot."""
    folder = Path(root)
    stem = folder.name
    if season is not None:
        folder /= f"Season {season:02}"
        stem += f" - S{season:02}E{number:02}"
    item = Path(path)
    return (
        item.parent == folder
        and not reserved_path(path)
        and bool(re.fullmatch(re.escape(stem) + r"(?: \[[^\[\]]+\])*", item.stem, re.IGNORECASE))
    )


_UNFINISHED = re.compile(r"(?i)[._ -](?:partial|incomplete|truncated|downloading|下载中|未完成)$")
_DOWNLOAD_SUFFIXES = {".aria2", ".!qb", ".part", ".crdownload", ".xltd"}


def download_marker(item):
    """Recognize downloader sidecars and temporary extensions after a complete filename."""
    return item.suffix.casefold() in _DOWNLOAD_SUFFIXES or bool(_UNFINISHED.fullmatch(item.suffix))


def unfinished_stem(item):
    return bool(_UNFINISHED.search(item.stem))


def incomplete_members(rows):
    """Exclude partial downloads and keep matching file-specific companions in place."""
    held = set()
    stems = set()
    marked = set()
    for p, row in rows.items():
        if row["kind"] != "file" or row["change"] == "system":
            continue
        item = Path(p)
        marker = download_marker(item)
        video = item.with_suffix("") if marker else item
        if video.suffix.casefold() not in VIDEO:
            continue
        if marker or row.get("size") == 0 or unfinished_stem(video):
            held.add(p)
            if marker:
                marked.add(path_key(str(video)))
            stems.add((path_key(parent(str(video))), path_key(video.stem)))
    if stems:
        for p, row in rows.items():
            if row["kind"] != "file":
                continue
            if marked and path_key(p) in marked:
                held.add(p)
                continue
            item = Path(p)
            ext = item.suffix.casefold()
            if ext not in _SUBS and ext not in _IMAGES and ext != ".nfo":
                continue
            folder = parent(p)
            if ext in _SUBS and item.parent.name.casefold() in _SUBDIRS:
                folder = parent(folder)
            if any((path_key(folder), base) in stems for base, _ in _names(item.stem, ext)):
                held.add(p)
    return held


def groups(rows, decisions, catalog, *, best, compare_cuts=False):
    """Keep editions separate for selection. Only advisory comparison may span cuts."""
    incomplete = incomplete_members(rows) if best else set()
    if incomplete:
        decisions = {p: d for p, d in decisions.items() if p not in incomplete}
    roots = _select_roots(rows, catalog, decisions)
    reserved = _occupied(rows, roots, decisions)
    discs = disc_members(rows)
    pending = defaultdict(list)
    for p, d in sorted(decisions.items()):
        if d.media and p not in discs:
            pending[_slot(d.media), edition(p, d.media) if best and not compare_cuts else ""].append(p)
    for (slot, cut), paths in pending.items():
        key, season, number = slot
        root = roots.get(key)
        blocked = not root or bool(reserved[key, "unknown", None])
        previous = []
        for p in reserved[slot]:
            if best:
                if (
                    not root
                    or catalog.usable_root(key) != root
                    or rows[p]["change"] != "unchanged"
                    or p in decisions
                    or p in discs
                    or p in incomplete
                    or not canonical_incumbent(p, root, season, number)
                ):
                    blocked = True
                    continue
                if not compare_cuts and archived_edition(p) != cut:
                    continue
            previous.append(p)
        yield Group(root, slot, cut, tuple(paths), tuple(sorted(previous)), blocked)


def _proposal(p, signal, decision, root, prior):
    markers = _markers(p)
    override = (decision.media.get("edition") or "").strip()
    if override and override not in markers:
        markers.append(override)
    resolution = _resolution(signal)
    version = " ".join(filter(None, [resolution, *markers]))
    if override and _read_labels([version]) != edition(p, decision.media):
        # Only disambiguate custom cuts that look like technical release tags.
        markers = [*_markers(p), "Edition=" + override]
        version = " ".join(filter(None, [resolution, *markers]))
    media = dict(decision.media, version=version, stream=signal.stream)
    if signal.order:
        # Unbound source attachments still use the release's original numbering.
        media["source_number"] = dict(order=signal.order, season=signal.season, episode=signal.episode)
    target = _destination(root, media, version, Path(p).suffix)
    proof = list(decision.evidence)
    if markers:
        proof.append("片源版本标记 " + " ".join(markers))
    if resolution:
        info = signal.stream
        proof.append(f"实测 {info['width']}×{info['height']} ，分辨率标记 {resolution}")
    if prior:
        proof.append("既有版本独立保留 " + "、".join(prior))
    return dict(
        kind="file",
        status="keep" if p == target else "move",
        target=target,
        reason=decision.reason,
        media=media,
        evidence=proof,
    )


def _reserved_tags(rows):
    """Reserve generated stems across containers and corresponding sidecars."""
    reserved = set()
    for p in rows:
        if "[" not in p:
            continue
        item = Path(path_key(p))
        match = re.match(r"(.+ \[(?:main|copy)-[0-9a-f]{10}(?:-\d+)?\])(?:$|[._-])", item.name)
        if match:
            reserved.add(str(item.parent / match[1]))
            if item.parent.name in _SUBDIRS:
                reserved.add(str(item.parent.parent / match[1]))
    return reserved


def _tagged(path, tag, reserved):
    item = Path(path)
    for number in count(1):
        label = tag if number == 1 else f"{tag}-{number}"
        # Keep the distinguishing label even for titles at the byte limit.
        end = f" [{label}]{item.suffix}"
        target = item.with_name(component(item.stem, 255 - len(end.encode())) + end)
        key = path_key(str(target.with_suffix("")))
        if key not in reserved:
            reserved.add(key)
            return str(target)


def _has_companions(path, rows):
    """Only exclude subtitles proven to belong to a different archived episode."""
    folder = parent(path)
    videos = defaultdict(list)
    sides = []
    for p, row in rows.items():
        if not p.startswith(folder + "/") or row["kind"] != "file" or row["change"] == "system":
            continue
        item = Path(p)
        if item.suffix.casefold() not in VIDEO:
            sides.append(item)
        elif parent(p) == folder:
            videos[path_key(item.stem)].append(p)
    season, episode, _, multi = code(Path(path).stem)
    for side in sides:
        ext = side.suffix.casefold()
        if multi or season is None or not episode or ext not in _SUBS or str(side.parent) != folder:
            return True
        matches = [p for base, _ in _names(side.stem, ext) for p in videos.get(base, ())]
        if len(matches) != 1:
            return True
        owner = matches[0]
        other_season, other, _, ambiguous = code(Path(owner).stem)
        if (
            ambiguous
            or not other
            or season != other_season
            or episode == other
            or rows[owner]["change"] != "unchanged"
            or not canonical_incumbent(owner, parent(folder), season, other)
        ):
            return True
    return False


def _select(group, rows, signals, decisions, quality, proposals, selections, reserved):
    """Do not publish any part of an unresolved comparison."""
    probes = quality["probes"]
    checks = quality.get("alignments", ()) if group.slot[1] is not None else ()
    choice = choose(group.members, group.incumbents, probes, signals, checks)
    winner = choice.winner
    if not winner:
        return choice.reason
    if any(_has_companions(p, rows) for p in group.incumbents if p != winner):
        return "既有版本带有附件，需先核实归属"
    sample = decisions[group.incoming[0]].media
    for path in group.members:
        probe = probes[path]
        if path in group.incumbents:
            item = dict(
                kind="file",
                status="keep",
                target=path,
                media=dict(sample, version=_labelled_resolution(path), stream=probe),
                evidence=["原生索引中未变化的已归档作品与集号"],
            )
        else:
            item = _proposal(path, signals[path], decisions[path], group.root, ())
        if path == winner:
            item["reason"] = "保留主版，" + choice.reason
            if path not in group.incumbents and any(
                path_key(item["target"]) == path_key(p) for p in group.incumbents
            ):
                item["target"] = _tagged(item["target"], "main-" + digest(path)[:10], reserved)
        else:
            item.update(
                status="duplicate",
                winner=winner,
                reason="保留副本，主版按" + choice.reason,
                target=_tagged(DUPLICATES + "/" + item["target"], "copy-" + digest(path)[:10], reserved),
            )
        item["evidence"].extend((summary(probe), choice.reason))
        proposals[path] = item
    selections[winner] = dict(
        primary_target=proposals[winner]["target"],
        members=list(group.members),
        incumbents=list(group.incumbents),
        edition=group.edition,
        reason=choice.reason,
    )


def videos(rows, signals, decisions, catalog, *, quality=None):
    """Produce proposals for the requested version policy, without touching files."""
    held = {p: d.reason for p, d in decisions.items() if not d.media}
    proposals = {}
    selections = {}
    reserved = _reserved_tags(rows) if quality is not None else set()
    for group in groups(rows, decisions, catalog, best=quality is not None):
        if group.blocked:
            held.update(dict.fromkeys(group.incoming, "归档目录归属不唯一或含无法排除的既有版本"))
            continue
        if len(group.members) > 1:
            if quality is not None:
                reason = _select(
                    group, rows, signals, decisions, quality, proposals, selections, reserved
                )
                if reason:
                    held.update(dict.fromkeys(group.incoming, reason))
                continue
            versions = [_resolution(signals[p]) for p in group.incoming]
            versions.extend(_labelled_resolution(p) for p in group.incumbents)
            if not all(versions) or len(set(versions)) < len(versions):
                held.update(dict.fromkeys(group.incoming, "同一作品或集号存在无法区分的版本"))
                continue
        for p in group.incoming:
            proposals[p] = _proposal(p, signals[p], decisions[p], group.root, group.incumbents)
    return proposals, held, selections
