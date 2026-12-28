"""Validate explicit episode-order references and match only their exact source folder."""

import re

from .tree import path_key, require


def _positive(value):
    return type(value) is int and value > 0


def _source(code, order):
    if not isinstance(code, str):
        return False
    if order == "absolute":
        return bool(re.fullmatch("[1-9][0-9]*", code))
    return bool(re.fullmatch("S[0-9]{2}E(?:0[1-9]|[1-9][0-9]{1,2})", code))


def check_orders(orders):
    """One release per directory, with no ambiguous source, target or episode ID."""
    require(isinstance(orders, list), "orders must be a list")
    folders = set()
    for entry in orders:
        require(
            isinstance(entry, dict) and set(entry) == {"id", "folder", "order", "source", "episodes"},
            "invalid order fields",
        )
        folder, source, items = entry["folder"], entry["source"], entry["episodes"]
        require(
            _positive(entry["id"])
            and entry["order"] in ("aired", "dvd", "absolute")
            and isinstance(source, str)
            and source.strip()
            and isinstance(folder, str)
            and folder.strip()
            and "\\" not in folder
            and "\x00" not in folder
            and all(part not in {"", ".", ".."} for part in folder.split("/"))
            and isinstance(items, list)
            and items,
            "invalid episode order",
        )
        require(path_key(folder) not in folders, "conflicting release orders")
        folders.add(path_key(folder))
        codes, targets, ids = set(), set(), set()
        for item in items:
            require(
                isinstance(item, dict)
                and set(item) == {"from", "season", "episode", "episode_id"}
                and _source(item["from"], entry["order"])
                and type(item["season"]) is int
                and item["season"] >= 0
                and _positive(item["episode"])
                and _positive(item["episode_id"]),
                "invalid episode mapping",
            )
            code, target, ident = item["from"], (item["season"], item["episode"]), item["episode_id"]
            require(
                code not in codes and target not in targets and ident not in ids, "conflicting episodes"
            )
            codes.add(code)
            targets.add(target)
            ids.add(ident)


def for_folder(folder, orders):
    return next((entry for entry in orders if entry["folder"] == folder), None)


def applies(sig, orders):
    return sig.kind == "tv" and bool(sig.order or for_folder(sig.folder, orders))


def lookup(sig, ident, orders):
    """A missing reference never grants permission to fall back to the same aired number."""
    entry = for_folder(sig.folder, orders)
    if not entry:
        return None, "缺少该目录的发行顺序表"
    if entry["id"] != ident:
        return None, "发行顺序表对应其他作品"
    order = entry["order"]
    if sig.order and sig.order != order:
        return None, "文件发行顺序与目录配置冲突"
    if sig.competing_seasons:
        return None, "原始季号与季目录冲突"
    if not sig.episode or (order == "absolute") != (sig.season is None):
        return None, "缺少与发行顺序相符的原编号"
    code = str(sig.episode) if order == "absolute" else f"S{sig.season:02}E{sig.episode:02}"
    for item in entry["episodes"]:
        if item["from"] == code:
            return dict(item, order=order, source=entry["source"], id=ident), ""
    return None, "发行顺序表缺少原编号 " + code
