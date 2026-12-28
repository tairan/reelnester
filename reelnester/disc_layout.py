"""Reserve a whole movie root or leave every disc member where it is."""

from collections import Counter, defaultdict
from pathlib import PurePosixPath as Path

from .catalog import work_key, work_titles
from .layout import component, download_marker, unfinished_stem
from .signals import VIDEO
from .tree import path_key, reserved_path

ROOT_MISMATCH = "已有作品目录不唯一或与整盘目标不符"
ROOT_OCCUPIED = "整盘目标或上级目录已占用，无法独占作品目录"


def target_root(work):
    return f"Movies/{component(work['name'])} ({work['year']})"


def _conflict(disc, rows, catalog, works, corrections):
    work = disc.work
    if not work:
        return disc.reason or "缺少可核验的整盘电影信息"
    for path in disc.members:
        row = rows[path]
        # A neighboring video can move away between previews. This alone cannot release a held disc.
        if row["kind"] != "file" or row["change"] not in {"new", "modified", "moved"}:
            return "原盘含已有、待复核或特殊成员，需核对整盘"
        item = Path(path)
        if (
            download_marker(item)
            or unfinished_stem(item)
            or (item.suffix.casefold() in VIDEO and not row.get("size"))
        ):
            return "原盘含未完成下载，需等待全部成员写入完毕"
        ref = corrections.get(path)
        if ref and (ref.get("hold") or (ref.get("kind"), ref.get("id")) != ("movie", work["id"])):
            return "原盘成员有暂缓指令或人工校正与整盘不符"
    key = work_key("movie", work["id"])
    if key in catalog.roots and catalog.usable_root(key) != target_root(work):
        return ROOT_MISMATCH
    for other in (catalog.works.get(key), works.get(key)):
        if other and (
            other.get("kind") != "movie"
            or other.get("id") != work["id"]
            or str(other.get("year")) != str(work["year"])
            or work_titles(other).isdisjoint(work_titles(work))
            or any(other.get(k) and work.get(k) and other[k] != work[k] for k in ("imdb", "tvdb"))
        ):
            return "原盘 NFO 与已核验的作品信息不符"
    return ""


def destinations(disc, target):
    """Translate only the disc root, retaining all original file and directory names."""
    prefix = disc.root + "/" if disc.root else ""
    paths = sorted(disc.members.keys() | disc.dirs)
    return {p: target + "/" + p.removeprefix(prefix) for p in paths}


def _safe(path):
    return (
        not reserved_path(path)
        and "\\" not in path
        and not any(ord(c) < 32 or ord(c) == 127 for c in path)
        and all(len(part.encode()) <= 255 for part in path.split("/"))
    )


def place(groups, rows, entries, catalog, works, corrections):
    """Annotate the existing in-place reviews only after ordinary paths have been assigned."""
    if not groups:
        return {}
    claims = Counter(path_key(target_root(group.work)) for group in groups if group.work)
    # A second disc with an unusable label may still name the same film.
    # Such an identifier can block a split, never authorize a move.
    ids = Counter()
    for group in groups:
        if group.work:
            ids[group.work["id"]] += 1
        else:
            ids.update(
                {
                    nfo["tmdb"]
                    for p in group.members
                    if (nfo := rows[p].get("nfo"))
                    and nfo.get("type") == "movie"
                    and type(nfo.get("tmdb")) is int
                    and nfo["tmdb"] > 0
                }
            )
    existing = defaultdict(set)
    reserved = set()
    for src, entry in entries.items():
        key = path_key("/".join(src.split("/", 2)[:2]))
        if key in claims or key == "movies":
            existing[key].add(src)
        if entry["target"] != src:
            reserved.add(path_key("/".join(entry["target"].split("/", 2)[:2])))
        media = entry.get("media")
        if media and media["kind"] == "movie" and entry["status"] in {"move", "keep"}:
            ids[media["id"]] += 1
    parents = existing["movies"]
    blocked = bool(parents) and (parents != {"Movies"} or rows["Movies"]["kind"] != "dir")
    owners = defaultdict(set)
    for key, folders in catalog.roots.items():
        for folder in folders:
            owners[path_key(folder)].add(key)
    for key, work in works.items():
        if work and work.get("kind") == "movie" and work.get("name") and work.get("year"):
            owners[path_key(target_root(work))].add(key)
    dirs = {}
    for group in groups:
        anchor = entries[group.anchor]
        if anchor["status"] != "review":
            continue
        for path in group.members:
            if entries[path]["status"] == "review":
                entries[path]["disc_anchor"] = group.anchor
        reason = _conflict(group, rows, catalog, works, corrections)
        info = anchor["disc"] = dict(
            root=group.root, anchor=group.anchor, members=group.members, reason=reason
        )
        if reason:
            continue
        work = group.work
        target = target_root(work)
        key = path_key(target)
        paths = destinations(group, target)
        same = group.root == target
        if (
            blocked
            or claims[key] > 1
            or ids[work["id"]] > 1
            or key in reserved
            or owners[key] - {work_key("movie", work["id"])}
            or (existing[key] and (not same or existing[key] - {target, *paths}))
        ):
            info["reason"] = ROOT_OCCUPIED
            continue
        if (
            any(entries[p]["status"] != "review" for p in group.members)
            or any(rows[p]["change"] == "system" for p in group.dirs)
            or not all(_safe(dst) for dst in paths.values())
            or len({path_key(dst) for dst in paths.values()}) != len(paths)
        ):
            info["reason"] = "原盘含受保护成员或相对路径无法完整保留"
            continue
        reason = "同盘 NFO 确认电影，完整保留播放结构和相对路径"
        info.update(work=work, target_root=target, reason=reason)
        anchor["media"] = dict(work, season=None, episode=None)
        anchor["evidence"] = [f"同盘电影 NFO 记录 TMDB 编号 {work['id']}，片名和年份与盘名一致"]
        for p in group.members:
            entries[p].update(status="keep" if same else "move", target=paths[p], reason=reason)
        if not same:
            dirs.update((p, paths[p]) for p in sorted(group.dirs))
    return dirs
