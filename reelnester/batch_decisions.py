"""Bind group decisions to a frozen proposal. Never accept destinations from a report."""

import re

from .signals import eligible
from .tree import require


def validate_actions(actions):
    require(
        isinstance(actions, dict)
        and all(
            isinstance(key, str) and re.fullmatch("[a-f0-9]{64}", key) and choice in ("hold", "confirm")
            for key, choice in actions.items()
        ),
        "expected review group IDs with confirm or hold",
    )


def expand(groups, actions):
    """Trust membership only as derived by the planner, never as supplied by a file."""
    validate_actions(actions)
    offered = {group["id"]: group["members"] for group in groups}
    require(len(offered) == len(groups) and actions.keys() <= offered.keys(), "unknown review group")
    choices = {}
    for key, choice in actions.items():
        for member in offered[key]:
            path = member["source"]
            require(path not in choices, "overlapping review groups")
            choices[path] = {"group": key, "action": choice}
    return choices


def apply_choices(rows, entries, selections, discs, disc_dirs, choices):
    """Run before directory allocation and validation, including on a projected rerun."""
    held = {p for p, item in choices.items() if item["action"] == "hold"}
    for primary, group in list(selections.items()):
        members = set(group["members"])
        if members & held:
            require(members <= held, "cannot split a version group")
            del selections[primary]
    for disc in discs:
        if held.intersection(disc.members):
            active = {p for p in disc.members if rows[p]["kind"] == "file" and eligible(p, rows[p])}
            require(active <= held, "cannot split a disc")
            for directory in disc.dirs:
                disc_dirs.pop(directory, None)
    for path, entry in entries.items():
        if owner := entry.get("related"):
            require((path in held) == (owner in held), "cannot split a video and its attachments")
    for path, choice in choices.items():
        entry = entries[path]
        require(entry["kind"] == "file" and entry["status"] != "system", "invalid review member")
        entry["review_action"] = choice
        proof = entry.setdefault("evidence", [])
        if path not in held:
            proof.append("批量复核确认原计划去向，未改变识别结论")
            continue
        proof.extend([entry["reason"], "批量暂缓，原计划去向 " + entry["target"]])
        active = eligible(path, rows[path])
        reason = "整组暂缓，原位复核" if active else "整组暂缓，保留已有版本"
        entry.update(target=path, status="review" if active else "keep", reason=reason)
        for key in ("winner", "media", "related"):
            entry.pop(key, None)
        if info := entry.get("disc"):
            entry.pop("policy_original", None)
            info.pop("target_root", None)
            info.pop("work", None)
            info["reason"] = "原盘整组暂缓，原位复核"
