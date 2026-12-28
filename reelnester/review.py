"""Build a human checklist independently of target selection."""

from collections import defaultdict
from pathlib import PurePosixPath as Path

from .catalog import fingerprint
from .signals import VIDEO, code
from .tree import parent


def _nearby(entries):
    nearby = defaultdict(list)
    for p, entry in entries.items():
        if entry["status"] == "move" and entry.get("media") and not entry.get("disc"):
            nearby[parent(p)].append(entry)
    return nearby


def _candidates(src, nearby):
    folder = Path(src).parent
    if folder.name.casefold() in {"subs", "subtitles", "sub"}:
        folder = folder.parent
    siblings = nearby.get(str(folder) if folder.parts else "", ())
    season, number, _, multiple = code(Path(src).stem)
    candidates = set()
    for entry in siblings:
        media = entry["media"]
        original = media.get("source_number")
        if original and (multiple or not number):
            continue
        if number and not multiple:
            ref = original or media
            if ref["episode"] != number or (season is not None and ref["season"] != season):
                continue
        candidates.add(entry["target"])
    return sorted(candidates)


def prior_targets(plan, rows, previous):
    """Carry a whole set of suggestions only while both sides are unchanged."""
    nearby = _nearby(plan["entries"])
    hints = {}
    for src, entry in plan["entries"].items():
        if entry["status"] != "review" or Path(src).suffix.lower() in VIDEO or "原盘" in entry["reason"]:
            continue
        targets = _candidates(src, nearby) or previous.get(src, [])
        if not 0 < len(targets) <= 3:
            continue
        dst = entry["target"]
        # A pending attachment is unchanged but still held in place.
        if rows.get(dst, {}).get("change") not in {"unchanged", "pending"}:
            continue
        if all(rows.get(p, {}).get("change") == "unchanged" for p in targets):
            hints[dst] = targets
    return hints


def _manual_check(src, entry, kind, nearby, previous):
    if "素材未完成" in entry["reason"]:
        return "等待下载结束并确认文件完整，再重新扫描。", []
    if "原盘" in entry["reason"]:
        return "保留整盘结构，核对主播放列表、发行版与光盘目录。", []
    if kind:
        reason = entry["reason"]
        if kind == "tv" and reason == "分集时长不符":
            return "对比分集时长和片头片尾，核实是否包含回顾、预告或不同剪辑。", []
        # A release edition or several catalog matches can describe just one file.
        if reason.startswith(("版本", "既有版本", "同一作品或集号存在", "归档目录归属不唯一")):
            return "逐份核对音轨、分辨率和剪辑版。未确认前保留所有副本。", []
        if kind == "tv":
            return "核对片头、发行顺序和 TMDB 分集编号。不要按缺集位置补号。", []
        return "核对片头原名、年份和具体发行版，确认 TMDB 电影编号。", []
    possibilities = _candidates(src, nearby)
    if 0 < len(possibilities) <= 3:
        return "以下是同目录视频的拟定位置。需核对版本、语言和时间轴，尚未绑定。", possibilities
    if not possibilities and previous:
        return "上次计划中同目录视频的位置。需核对版本、语言和时间轴，尚未绑定。", previous
    return "核对所属视频、语言与文件类型，保留原始附件。", []


def checklist(rows, entries, signals, hints=None, *, corrections=None):
    nearby = _nearby(entries)
    hints = hints or {}
    corrections = corrections or {}
    items = {}
    for p, e in entries.items():
        if e["status"] != "review" or e.get("disc_anchor", p) != p:
            continue
        previous = hints.get(p, [])
        if any(entries.get(dst, {}).get("status") != "keep" for dst in previous):
            previous = []
        kind = corrections.get(p, {}).get("kind", signals[p].kind) if p in signals else None
        step, possibilities = _manual_check(p, e, kind, nearby, previous)
        items[p] = dict(
            target=e["target"],
            reason=e["reason"],
            fingerprint=fingerprint(rows[p]),
            evidence=e.get("evidence", []),
            check=step,
            possible_video_targets=possibilities,
        )
        if "disc" in e:
            items[p]["disc"] = e["disc"]
    return items
