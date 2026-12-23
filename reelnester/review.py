"""Build a human checklist independently of target selection."""

from collections import defaultdict
from pathlib import PurePosixPath as Path

from .catalog import fingerprint
from .signals import code
from .tree import parent


def _manual_check(src, entry, videos, nearby):
    if "原盘" in entry["reason"]:
        return "保留整盘结构，核对主播放列表、发行版与光盘目录。", []
    if src in videos:
        if "版本" in entry["reason"]:
            return "逐份核对音轨、分辨率和剪辑版。未确认前保留所有副本。", []
        if videos[src].kind == "tv":
            return "核对片头、发行顺序和 TMDB 分集编号。不要按缺集位置补号。", []
        return "核对片头原名、年份和具体发行版，确认 TMDB 电影编号。", []
    folder = Path(src).parent
    if folder.name.casefold() in {"subs", "subtitles", "sub"}:
        folder = folder.parent
    siblings = nearby.get(str(folder) if folder.parts else "", ())
    season, number, _, multiple = code(Path(src).stem)
    if number and not multiple:
        siblings = [
            e
            for e in siblings
            if e["media"]["episode"] == number and (season is None or season == e["media"]["season"])
        ]
    possibilities = sorted({e["target"] for e in siblings})
    if 0 < len(possibilities) <= 3:
        return "以下是同目录视频的拟定位置。需核对版本、语言和时间轴，尚未绑定。", possibilities
    return "核对所属视频、语言与文件类型，保留原始附件。", []


def checklist(rows, entries, signals):
    nearby = defaultdict(list)
    for p in signals:
        if entries[p]["status"] == "move":
            nearby[parent(p)].append(entries[p])
    items = {}
    for p, e in entries.items():
        if e["status"] != "review":
            continue
        step, possibilities = _manual_check(p, e, signals, nearby)
        items[p] = dict(
            target=e["target"],
            reason=e["reason"],
            fingerprint=fingerprint(rows[p]),
            evidence=e.get("evidence", []),
            check=step,
            possible_video_targets=possibilities,
        )
    return items
