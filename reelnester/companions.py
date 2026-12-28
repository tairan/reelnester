"""Deterministic attachment proposals. Missing and ambiguous associations are omitted."""

import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath

from .catalog import title_key, work_key, work_titles
from .quality import DUPLICATES
from .signals import (
    CUT,
    DVD_SUFFIX,
    EO,
    GENERIC,
    ORDER,
    SE,
    TYPES,
    VIDEO,
    YEAR_RE,
    code,
    context,
    disc_members,
    download_marker,
    eligible,
    names,
)
from .subtitle_paths import LABELS as _LABELS
from .subtitle_paths import SUBDIRS as _SUBDIRS
from .subtitle_paths import conflicting_labels, subtitle_folder
from .subtitle_paths import languages as languages
from .subtitle_paths import subtitle_tags as subtitle_tags
from .tree import parent, path_key, reserved_path
from .versions import release_text, split_edits

_SUBS = {".srt", ".ass", ".ssa", ".sub", ".idx", ".smi", ".vtt", ".sup"}
_PAIR = {".idx", ".sub"}
_IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".tbn", ".avif"}
_ART = {"poster", "fanart", "thumb", "banner", "clearart", "clearlogo", "logo", "keyart", "landscape"}
_VARIANT = re.compile(r"(?i)(.+[. _-]S\d{2}E\d{2,3})((?:[. _-].*)?[. _-]H\.264)\.1(-[a-z0-9]+)")


def _labels(text):
    return all(s in _LABELS for s in re.split(r"[ ._&+-]", text.casefold()))


def release_folder(path):
    """Subtitle subfolders share the release scope of the containing season."""
    source = PurePosixPath(subtitle_folder(path)) / PurePosixPath(path).name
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
        if ext in _SUBS and _labels(tag):
            yield path_key(stem[:i]), "." + tag
        elif ext in _IMAGES and tag.casefold() in _ART:
            yield path_key(stem[:i]), stem[i:]


def _episode_stem(stem, media):
    """An omitted title, year or season cannot distinguish two copies of one episode."""
    season, episode, cut, _ = code(stem)
    marker = SE.search(stem) or EO.search(stem)
    if not marker and (absolute := next((m for m in ORDER.finditer(stem) if m["number"]), None)):
        marker, episode, cut = absolute, int(absolute["number"]), absolute.start()
    if not marker and (number := re.match(r"^(\d{1,3})(?:$|[ ._-])", stem)):
        marker, episode, cut = number, int(number[1]), 0
    prefix = stem[:cut]
    title = title_key(" ".join(names(ORDER.sub("", prefix))))
    year = YEAR_RE.search(prefix)
    rest = stem[marker.end() :] if marker else ""
    rest = YEAR_RE.sub("", DVD_SUFFIX.sub("", ORDER.sub("", rest))).strip(" ._-()[]")
    if rest and media:
        titles = _titles(media.get("episode_name"), media.get("episode_en"))
        if any(title_key(base) in titles for base, _ in _names(rest, ".srt")):
            rest = ""
    # Existing episodes often have no decision. A free-form title after the
    # episode number does not distinguish a release without an edition marker.
    markers = {title_key(m[0]) for text in (prefix, rest) for m in CUT.finditer(text)}
    return episode, (title or None, year[0] if year else None, season), markers


def _release_markers(text):
    labels, remainder = split_edits(text)
    return labels | {title_key(m[0]) for m in CUT.finditer(remainder)}


def _shared_suffix(names, explicit, media):
    """Return the name to preserve and the independently evidenced language suffix."""
    longest = next((tag for _, tag in names if tag), "")
    if longest == explicit:
        return explicit, explicit
    if media:
        stem = names[0][0]
        marker = SE.search(stem) or EO.search(stem)
        if marker:
            start = marker.end()
            titles = _titles(media.get("episode_name"), media.get("episode_en"))
        else:
            start = 0
            titles = work_titles({"name": "", **media})
        for base, suffix in names:
            if len(suffix) >= len(explicit) and title_key(base[start:]) in titles:
                return suffix, suffix
    # An owner can supply a script or role for the file name without
    # independently establishing the language of the external dialogue.
    common = longest[: len(longest) - len(explicit)]
    labels = set(re.split(r"[ ._&+-]", common.casefold()))
    keep = labels & {"hans", "hant", "sdh", "cc", "forced", "default"}
    if common.isascii() and not keep and len(languages(common)) == 1:
        return explicit, explicit
    return longest, explicit


def subtitle_sources(rows, *, excluded=(), decisions=None):
    """Nominate an original video without depending on a planned destination or probe."""
    excluded = set(excluded)
    matches, pairs = defaultdict(list), defaultdict(list)
    branches, files, incomplete = set(), {}, set()
    editions, raw, known, verified = {}, defaultdict(list), {}, defaultdict(list)
    release_markers = {}
    for src, row in sorted(rows.items()):
        if (
            row["kind"] != "file"
            or row.get("change") == "system"
            or src in excluded
            or reserved_path(src)
        ):
            continue
        path = PurePosixPath(src)
        folder, ext = parent(src), path.suffix.lower()
        if ext in VIDEO:
            matches[folder, path_key(path.stem)].append((src, False))
            branches.update(str(d) for d in path.parents if d.name.casefold() in _SUBDIRS)
            media = decisions[src].media if decisions and src in decisions else None
            editions[src] = _episode_stem(path.stem, media)
            episode = editions[src][0]
            if episode is not None:
                raw[folder, episode].append(src)
                if (variant := _VARIANT.fullmatch(path.stem)) and not code(path.stem)[3]:
                    matches[folder, path_key("".join(variant.groups()))].append((src, True))
            if media:
                known[src] = media["kind"], media["id"], media["season"], media["episode"]
                verified[folder, known[src]].append(src)
                release = release_text(path.stem, media)
                if release != path.stem:
                    release_markers[src] = _release_markers(release)
                elif media["kind"] == "movie" and (year := YEAR_RE.search(path.stem)):
                    if year[0] == media.get("year"):
                        release_markers[src] = _release_markers(path.stem[year.end() :])
        elif ext in _SUBS:
            files[src] = path
            if ext in _PAIR:
                pairs[folder, path_key(path.stem)].append(src)
                if row.get("size") == 0:
                    incomplete.add(path_key(src))
        elif download_marker(path):
            incomplete.add(path_key(str(path.with_suffix(""))))

    def contested(video, variant):
        # Every plausible competitor must lack at least one of this video's
        # edition markers. Shared title words like "Web" cannot identify a cut.
        folder = parent(video)
        number, fields, markers = editions[video]

        def ambiguous(other):
            if other == video:
                return False
            # Only count markers outside verified titles on both sides.
            if not variant and video in release_markers:
                alternate = release_markers.get(other)
                if alternate is None:
                    alternate = _release_markers(PurePosixPath(other).stem)
                return release_markers[video] <= alternate
            return variant or markers <= editions[other][2]

        if video in known and any(ambiguous(p) for p in verified[folder, known[video]]):
            return True
        for other in raw.get((folder, number), ()):
            if (video in known and other in known) or not ambiguous(other):
                continue
            if all(a is None or b is None or a == b for a, b in zip(fields, editions[other][1])):
                return True
        return False

    sources = {}
    for src, path in files.items():
        folder = subtitle_folder(path)
        ext = path.suffix.lower()
        names = list(_names(path.stem, ext))
        candidates = [
            (video, variant, tag)
            for name, tag in names
            for video, variant in matches.get((folder, name), ())
            if not variant or parent(src) == folder
        ]
        if len(candidates) == 1:
            video, variant, suffix = candidates[0]
            media = decisions[video].media if decisions and video in decisions else None
            suffix, language_suffix = _shared_suffix(names, suffix, media)
        else:
            suffix = next((tag for _, tag in names if tag), "")
            language_suffix = ""
        owner, pair = "", ""
        if any(str(d) in branches for d in path.parents):
            reason = "字幕子目录包含视频，无法确定归属"
        elif conflicting_labels(path, suffix):
            reason = "字幕目录与文件语言或简繁标记冲突"
        elif len(candidates) != 1:
            reason = "字幕对应多个视频" if candidates else "未找到同主干视频"
        else:
            if contested(video, variant):
                reason = "同集多个版本，字幕缺少唯一版本标记"
            else:
                owner = video
                reason = (
                    "同级片名、完整季集号和发行组一致，仅视频 H.264 后多 .1，唯一版本"
                    if variant
                    else "视频原名唯一匹配，保留附件类型和语言标记"
                )
        if ext in _PAIR:
            siblings = pairs[parent(src), path_key(path.stem)]
            if len(siblings) == 2 and all(path_key(p) not in incomplete for p in siblings):
                other = next(p for p in siblings if p != src)
                if files[other].suffix.lower() != ext and files[other].stem == path.stem:
                    pair = other
            if not pair:
                reason = "IDX/SUB 缺少唯一且完整的同名配对文件"
        sources[src] = dict(
            owner=owner, suffix=suffix, language_suffix=language_suffix, pair=pair, reason=reason
        )
    return sources


def complete_pairs(proposals, sources):
    """Keep VobSub files together after all destination and policy checks."""
    bad = set()
    for p, entry in proposals.items():
        if PurePosixPath(p).suffix.lower() not in _PAIR:
            continue
        partner = sources[p]["pair"]
        other = proposals.get(partner)
        if (
            not other
            or other["status"] != entry["status"]
            or other["related"] != entry["related"]
            or PurePosixPath(other["target"]).with_suffix("")
            != PurePosixPath(entry["target"]).with_suffix("")
        ):
            bad.update((p, partner))
    return {p: e for p, e in proposals.items() if p not in bad}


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


def _named(path, row, matches, rows, entries, caption=None):
    ext = path.suffix.lower()
    variant = False
    detail = "视频原名唯一匹配，保留附件类型和语言标记"
    if ext in _SUBS:
        if not caption or not caption["owner"]:
            return
        src, tail, detail = caption["owner"], caption["suffix"], caption["reason"]
        stem = path_key(PurePosixPath(src).stem)
        variant = not any(key == stem for key, _ in _names(path.stem, ext))
    else:
        candidates = [
            (src, tail)
            for base, tail in _names(path.stem, ext)
            for src in matches.get((parent(str(path)), base), ())
        ]
        if len(candidates) != 1:
            return
        src, tail = candidates[0]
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
    if ext in _SUBS and path_key(target.stem) == stem:
        # A retained video stem can already include one or more language tags.
        tail = next((suffix for base, suffix in _names(path.stem, ext) if base == stem), tail)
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
    dest = target.parent / path.parent.relative_to(PurePosixPath(src).parent)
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
    return f"{dest}/{path.name}", work_key(kind, confirmed["id"])


def propose(rows, entries):
    """Return only unambiguous non-video decisions, without mutating inputs."""
    return resolve_companions(rows, entries)[0]


def resolve_companions(rows, entries, *, excluded=(), sources=None, blocked=(), shared=None):
    """Keep verified file and optional work bindings before rejecting unsafe destinations."""
    matches, groups, metadata = defaultdict(list), defaultdict(list), defaultdict(list)
    discs = disc_members(rows)
    if sources is None:
        sources = subtitle_sources(rows, excluded=discs)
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
            matches[folder, path_key(path.stem)].append(p)
            for d in path.parents[:-1]:
                groups[str(d)].append(p)
        elif ext in _SUBS | _IMAGES | {".nfo"} and eligible(p, row):
            files.append((p, path, row))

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
            group = _group(path, row, groups.get(folder), metadata.get(folder, ()), rows, entries)
            if not group:
                continue
            target, key = group
            if shared is not None:
                shared[p] = key
            proposal = target, None, "标准附件名称，同一作品及目标目录，季号与范围一致"
        else:
            proposal = _named(path, row, matches, rows, entries, sources.get(p))
        if not proposal:
            continue
        dst, related, evidence = proposal
        if related:
            owners[p] = related
        if p in blocked:
            continue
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
    unique = {p: e for p, e in results.items() if counts[path_key(e["target"])] == 1}
    return complete_pairs(unique, sources), owners
