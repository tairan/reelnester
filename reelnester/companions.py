"""Deterministic attachment proposals. Missing and ambiguous associations are omitted."""

import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath

from .catalog import title_key, work_titles
from .quality import DUPLICATES
from .signals import GENERIC, TYPES, VIDEO, code, context, disc_members, eligible
from .tree import parent, path_key, reserved_path

_SUBS = {".srt", ".ass", ".ssa", ".sub", ".idx", ".smi", ".vtt", ".sup"}
_IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".tbn", ".avif"}
_ART = {"poster", "fanart", "thumb", "banner", "clearart", "clearlogo", "logo", "keyart", "landscape"}
_SUBDIRS = {"sub", "subs", "subtitles"}
_LABELS = set(
    "zh zho chi chs cht cn tw hk hans hant chseng chteng chsengyy en eng english us gb ja jpn jp ko kor "
    "fr fra fre de deu ger es spa it ita ru rus pt por br ar ara nl nld th tha vi vie hi sdh default "
    "forced cc 简体 繁体 简中 繁中 简体中文 繁体中文 中文 英文 英语 双语 中英 中英双语 中英字幕 日文 韩文".split()
)
_VARIANT = re.compile(r"(?i)(.+[. _-]S\d{2}E\d{2,3})((?:[. _-].*)?[. _-]H\.264)\.1(-[a-z0-9]+)")


def release_folder(path):
    """Subtitle subfolders share the release scope of the containing season."""
    source = PurePosixPath(path)
    if source.parent.name.casefold() in _SUBDIRS:
        source = source.parent.parent / source.name
    return context(str(source))[0]


def _names(stem, ext):
    """Split only a recognized suffix, retaining the original spelling and case."""
    yield path_key(stem), ""
    if ext == ".nfo":
        return
    for i, c in enumerate(stem):
        if c not in "._-" or not i:
            continue
        tag = stem[i + 1 :]
        if ext in _SUBS and all(s in _LABELS for s in re.split(r"[._&+-]", tag.casefold())):
            yield path_key(stem[:i]), "." + tag
        elif ext in _IMAGES and tag.casefold() in _ART:
            yield path_key(stem[:i]), stem[i:]


def _owner(src, rows, entries):
    entry = entries.get(src, {})
    dst = entry.get("target", "")
    if (
        entry.get("status") not in ("move", "keep")
        or entry.get("kind") != "file"
        or rows[src].get("change") == "system"
        or dst.partition("/")[0] not in TYPES
        or (entry["status"] == "keep") != (src == dst)
    ):
        return None
    return entry


def _titles(*values):
    return {title_key(v) for v in values if v} - {""}


def _nfo_matches(meta, media, *, translated=False):
    """A shared basename only nominates an owner. Validate metadata independently."""
    if not media.get("id") or meta.get("error") or meta.get("conflicts"):
        return False
    episode = meta.get("type") == "episodedetails"
    expected = "tv" if episode or meta.get("type") == "tvshow" else "movie"
    if media.get("kind") != expected:
        return False
    ident = meta.get("tmdb")
    if ident and ident != media.get("episode_id" if episode else "id"):
        return False

    names = work_titles({"name": "", **media}) - {""}
    titles = _titles(meta.get("title"), meta.get("originaltitle"))
    if episode:
        # Episode titles describe one installment, not the series.
        if any(k in meta and meta[k] != media.get(k) for k in ("season", "episode")):
            return False
        for field in ("imdb", "tvdb", "year"):
            observed = media.get("episode_" + field)
            if observed and meta.get(field) and str(observed) != str(meta[field]):
                return False
        show = meta.get("showtitle")
        if show and title_key(show) not in names:
            return False
        episodes = _titles(media.get("episode_name"), media.get("episode_en"))
        if titles and episodes and titles.isdisjoint(episodes):
            return translated and not ident and not show
        return bool(ident or show or titles & episodes)
    if any(meta.get(k) and meta[k] != media.get(k) for k in ("imdb", "tvdb")):
        return False
    if meta.get("year") and str(meta["year"]) != str(media.get("year")):
        return False
    titles.update(_titles(meta.get("showtitle")))
    return bool(titles & names) if titles else bool(ident)


def stream_proof(meta, media):
    """Compare the NFO's exact stream attributes to a measured, unique video."""
    if any(type(media.get(k)) is not int or media[k] <= 0 for k in ("id", "episode_id")):
        return
    for field, minimum in (("season", 0), ("episode", 1)):
        if (
            type(meta.get(field)) is not int
            or type(media.get(field)) is not int
            or meta[field] < minimum
        ):
            return
    embedded, measured = meta.get("stream"), media.get("stream")
    if not isinstance(embedded, dict) or not isinstance(measured, dict):
        return
    codec = measured.get("codec")
    if not isinstance(codec, str) or not codec.strip() or embedded.get("codec") != codec:
        return
    for key, source, tolerance in (
        ("width", "width", 0),
        ("height", "height", 0),
        ("seconds", "durationinseconds", 1),
    ):
        actual, recorded = measured.get(key), embedded.get(source)
        if isinstance(recorded, str) and re.fullmatch(r"[0-9]{1,9}", recorded):
            recorded = int(recorded)
        if type(actual) is not int or type(recorded) is not int or min(actual, recorded) < 1:
            return
        if abs(actual - recorded) > tolerance:
            return
    return (
        f"分集标题不同，原始同名视频唯一，季集号 S{meta['season']:02d}E{meta['episode']:02d} 一致，"
        f"编码 {codec}、尺寸 {measured['width']}×{measured['height']} 一致，"
        f"NFO 记录 {embedded['durationinseconds']} 秒，实测 {measured['seconds']} 秒，相差不超过 1 秒"
    )


def _named(path, row, matches, rows, entries):
    ext = path.suffix.lower()
    subs = ext in _SUBS and path.parent.name.casefold() in _SUBDIRS
    folder = path.parent.parent if subs else path.parent
    candidates = []
    for base, tail in _names(path.stem, ext):
        for src, variant in matches.get((str(folder) if folder.parts else "", base), ()):
            if variant and (ext not in _SUBS or subs):
                continue
            if src is None:
                return  # Conflicting editions share the normalized subtitle stem.
            candidates.append((src, tail, variant))
    if len(candidates) != 1:
        return
    src, tail, variant = candidates[0]
    owner = _owner(src, rows, entries)
    # Only an exact file-specific association can follow a secondary copy.
    other = entries.get(src, {})
    if (
        other.get("status") == "duplicate"
        and other.get("winner")
        and other["target"].startswith(DUPLICATES + "/")
        and not variant
    ):
        owner = other
    if not owner:
        return
    target = PurePosixPath(owner["target"])
    if ext in _SUBS and not tail and path_key(target.stem) != path_key(path.stem):
        # The shared video stem itself can end in a subtitle language tag.
        tail = next((tag for _, tag in _names(path.stem, ext) if tag), "")
        if path_key(target.stem).endswith(path_key(tail)):
            tail = ""
    detail = (
        "同级片名、完整季集号和发行组一致，仅视频 H.264 后多 .1，唯一版本"
        if variant
        else "视频原名唯一匹配，保留附件类型和语言标记"
    )
    if ext == ".nfo":
        meta, media = row.get("nfo") or {}, owner.get("media") or {}
        if meta.get("type") not in ("episodedetails", "movie"):
            return
        if not _nfo_matches(meta, media):
            if path.stem != PurePosixPath(src).stem or not _nfo_matches(meta, media, translated=True):
                return
            detail = stream_proof(meta, media)
            if not detail:
                return
    dest = target.parent / path.parent.name if subs else target.parent
    name = target.stem + tail + path.suffix
    return str(dest / name), src, detail


def _group(path, row, videos, metadata, rows, entries):
    """Resolve conventional names only within a single confirmed work."""
    folder = str(path.parent)
    if not videos or path.parent.name.casefold() in GENERIC or path.parent.name in TYPES:
        return
    if re.fullmatch(r"NeedsIdentification(?:-\d+)?", path.parent.name):
        return
    roots, kinds, ids, seasons = set(), set(), set(), defaultdict(set)
    confirmed = {}
    for src in videos:
        owner = _owner(src, rows, entries)
        if not owner or (parent(src) != folder and context(src)[0] != folder):
            return
        dst, media = owner["target"], owner.get("media") or {}
        parts = dst.split("/")
        if len(parts) < 3:
            return
        roots.add("/".join(parts[:2]))
        kinds.add(media.get("kind") or TYPES[parts[0]])
        if media.get("id"):
            ids.add(media["id"])
            confirmed = media
        season = context(dst)[1]
        if season is not None:
            seasons[season].add(parent(dst))
    if len(roots) != 1 or len(kinds) != 1 or len(ids) != 1:
        return
    dest, kind = roots.pop(), kinds.pop()
    for meta in metadata:
        if meta.get("type") != ("tvshow" if kind == "tv" else "movie") or not _nfo_matches(
            meta, confirmed
        ):
            return
    name = path.name.casefold()
    season = context(str(path))[1]
    if path.suffix.lower() == ".nfo":
        meta = row.get("nfo") or {}
        if meta.get("type") != path.stem.casefold() or meta.get("conflicts") or meta.get("error"):
            return
        if name == "season.nfo":
            if meta.get("showtitle") and title_key(meta["showtitle"]) not in work_titles(
                {"name": "", **confirmed}
            ):
                return
            title = re.fullmatch(r"(?i)(?:season|季)\s*(\d{1,3})", str(meta.get("title", "")))
            values = {
                v
                for v in (season, meta.get("season"), int(title[1]) if title else None)
                if v is not None
            }
            if len(values) != 1:
                return
            season = values.pop()
        elif season is not None:
            return
    else:
        numbered = re.fullmatch(
            r"season(\d{1,3})(?:-(poster|banner|thumb|fanart))?", path.stem.casefold()
        )
        if numbered:
            # Numbered season artwork belongs beside the show, not in a
            # different season or the first folder encountered in the scan.
            if season is not None or int(numbered[1]) not in seasons or kind != "tv":
                return
        elif path.stem.casefold() not in _ART:
            return
    if season is not None:
        if kind != "tv" or len(seasons[season]) != 1:
            return
        dest = next(iter(seasons[season]))
    return f"{dest}/{path.name}", None, "标准附件名称，同一作品及目标目录，季号与范围一致"


def propose(rows, entries):
    """Return only unambiguous non-video decisions, without mutating inputs."""
    return resolve_companions(rows, entries)[0]


def resolve_companions(rows, entries, *, excluded=()):
    """Keep file-specific bindings even when their destinations are unsafe."""
    matches, groups, metadata = defaultdict(list), defaultdict(list), defaultdict(list)
    discs = disc_members(rows)
    variants, versions = [], Counter()
    files = []
    for p, row in sorted(rows.items()):
        if row["kind"] != "file" or row.get("change") == "system":
            continue
        path = PurePosixPath(p)
        if p in discs:
            continue
        if reserved_path(p):
            continue
        if path.name.casefold() in ("movie.nfo", "tvshow.nfo"):
            metadata[parent(p)].append(row.get("nfo") or {})
        ext = path.suffix.lower()
        if ext in VIDEO:
            folder = parent(p)
            matches[folder, path_key(path.stem)].append((p, False))
            for d in path.parents[:-1]:
                groups[str(d)].append(p)
            episode = re.match(r"(?i)(.+[. _-]S\d{2}E\d{2,3})(?=[. _-]|$)", path.stem)
            if episode:
                versions[folder, path_key(episode[1])] += 1
                match = _VARIANT.fullmatch(path.stem)
                if match and not code(path.stem)[3]:
                    variants.append((folder, p, match))
        elif ext in _SUBS | _IMAGES | {".nfo"} and eligible(p, row):
            files.append((p, path, row))
    for folder, p, match in variants:
        unique = versions[folder, path_key(match[1])] == 1
        matches[folder, path_key("".join(match.groups()))].append((p if unique else None, True))

    occupied = {path_key(p): p if row["kind"] == "dir" else None for p, row in rows.items()}
    # A complete plan may already contain this attachment's own proposal.
    # Existing directories remain usable and another file's target stays reserved.
    reserved = defaultdict(set)
    for src, entry in entries.items():
        if entry["kind"] != "dir":
            reserved[path_key(entry["target"])].add(src)
    results, counts, owners = {}, Counter(), {}
    for p, path, row in files:
        if p in excluded:
            continue
        folder = parent(p)
        if path.parent.name.casefold() in _SUBDIRS and folder in groups:
            continue
        if (
            path.name.casefold() in ("tvshow.nfo", "movie.nfo", "season.nfo")
            or path.suffix.lower() in _IMAGES
            and (path.stem.casefold() in _ART or re.match(r"(?i)season\d", path.stem))
        ):
            proposal = _group(path, row, groups.get(folder), metadata.get(folder, ()), rows, entries)
        else:
            proposal = _named(path, row, matches, rows, entries)
        if not proposal:
            continue
        dst, related, evidence = proposal
        if related:
            owners[p] = related
        if path_key(p) == path_key(dst) and parent(p) == parent(dst):
            dst = p
        if reserved.get(path_key(dst), set()) - {p}:
            continue
        if dst != p and (path_key(dst) in occupied or len(dst.rpartition("/")[2].encode()) > 255):
            continue
        if any(
            path_key(str(d)) in reserved or occupied.get(path_key(str(d)), str(d)) != str(d)
            for d in PurePosixPath(dst).parents[:-1]
        ):
            continue
        results[p] = {
            "kind": "file",
            "status": "keep" if dst == p else "move",
            "target": dst,
            "reason": "关联同名视频" if related else "归入唯一作品或季",
            "evidence": [evidence],
            "related": related,
        }
        if related and entries[related]["status"] == "duplicate":
            results[p].update(
                status="duplicate", winner=entries[related]["winner"], reason="随对应视频保留副本"
            )
        counts[path_key(dst)] += 1
    return {p: e for p, e in results.items() if counts[path_key(e["target"])] == 1}, owners
