"""Arbitrate new movie releases only after an independent whole-disc placement succeeds."""

from collections import defaultdict

from . import disc_layout, policy_rules
from .catalog import work_key
from .signals import TYPES, eligible

_LIBRARY = {name.casefold() for name in TYPES}
_EXISTING = _LIBRARY | {"_review"}


def _claims(group, rows):
    if group.work:
        return {work_key("movie", group.work["id"])}
    # An identifier on a rejected disc can veto arbitration, never authorize it.
    return {
        work_key("movie", nfo["tmdb"])
        for path in group.members
        if (nfo := rows[path].get("nfo"))
        and nfo.get("type") == "movie"
        and type(nfo.get("tmdb")) is int
        and nfo["tmdb"] > 0
    }


def _contenders(entries, decisions, excluded, claims):
    """Include all cuts and both sides of every selection, even a withdrawn proposal."""
    videos = {}
    roots = {}
    members = defaultdict(set)
    for path, entry in entries.items():
        if path in excluded:
            continue
        media = entry.get("media")
        if not media and path in decisions:
            media = decisions[path].media
        if not media or media["kind"] != "movie":
            continue
        key = work_key("movie", media["id"])
        if key in claims:
            videos[path] = key
            members[key].add(path)
            if entry["status"] == "move":
                roots["/".join(entry["target"].split("/")[:2])] = key
    for path, entry in entries.items():
        if path in excluded:
            continue
        if entry.get("policy_work") in claims:
            members[entry["policy_work"]].add(path)
        if "related" not in entry:
            continue
        # A conventional poster or movie.nfo is bound to one verified work root.
        owner = entry["related"]
        key = videos.get(owner) if owner else roots.get("/".join(entry["target"].split("/")[:2]))
        if key:
            members[key].add(path)
    return members


def _blocked(discs, paths, rows, entries, comparisons):
    if len(discs) != 1:
        return "同一电影存在多个原盘候选，无法确认唯一原盘"
    disc = discs[0]
    if not disc.work:
        return disc.reason or "整盘身份未核实"
    if disc.anchor.partition("/")[0].casefold() in _LIBRARY:
        return "原盘已在媒体库内，不参与新片仲裁"
    for path in sorted(paths):
        selection = comparisons.get(path)
        if selection and (selection["incumbents"] or not paths.issuperset(selection["members"])):
            return "版本组含已归档成员或无法整体暂缓"
        row, entry = rows[path], entries[path]
        if entry.get("policy_block"):
            return entry["policy_block"]
        if (
            row["change"] != "new"
            or path.partition("/")[0].casefold() in _EXISTING
            or not eligible(path, row)
            or entry["status"] not in ("move", "duplicate")
        ):
            return "散片或绑定附件含已有、受保护或尚待复核的文件"
    return ""


def _hold(path, key, entry=None, decision=None):
    proof = [f"原盘优先，电影 {key} 的散片和绑定附件留在原位"]
    if entry:
        if decision and decision.reason != entry["reason"]:
            proof.append(decision.reason)
        proof.extend(entry.get("evidence", ()))
        proof.append("暂缓前的判断为" + entry["reason"])
    else:
        proof.append("此前计划已暂缓该文件，继续原位复核")
    return dict(
        kind="file",
        target=path,
        status="review",
        reason="版本暂缓，核对散片与完整光盘的剪辑和附件",
        evidence=proof,
        policy_hold=key,
    )


def place(
    groups, rows, entries, catalog, works, corrections, selections, rules, *, holds=None, decisions=None
):
    """Preserve prior holds. Only publish new ones together with the verified disc."""

    def ordinary(proposals):
        return disc_layout.place(groups, rows, proposals, catalog, works, corrections)

    if not holds and (not groups or not rules or rules["preference"] != "original"):
        return ordinary(entries)
    protected = {p for disc in groups for p in disc.members.keys() | disc.guarded}
    for path, key in (holds or {}).items():
        if path in entries and path not in protected and eligible(path, rows[path]):
            entries[path] = _hold(path, key)
    if not groups or not rules or rules["preference"] != "original":
        return ordinary(entries)

    claims = defaultdict(list)
    for disc in groups:
        for key in _claims(disc, rows):
            if policy_rules.applies(rules, key):
                claims[key].append(disc)
    if not claims:
        return ordinary(entries)

    decisions = decisions or {}
    contenders = _contenders(entries, decisions, protected.union(holds or {}), claims)
    comparisons = {p: group for group in selections.values() for p in group["members"]}
    candidates = {}
    for key, paths in contenders.items():
        if reason := _blocked(claims[key], paths, rows, entries, comparisons):
            for disc in claims[key]:
                entries[disc.anchor]["policy_block"] = reason
        else:
            candidates[key] = paths

    # The disc planner mutates only disc members. Isolate them while retaining all
    # unrelated reservations. Recheck after restoring any rejected proposals.
    while candidates:
        trial = entries.copy()
        for path in protected:
            trial[path] = entries[path].copy()
        for key, paths in candidates.items():
            for p in paths:
                trial[p] = _hold(p, key, entries[p], decisions.get(p))
        dirs = ordinary(trial)
        rejected = {}
        for key in candidates:
            anchor = trial[claims[key][0].anchor]
            info = anchor.get("disc", {})
            if anchor["status"] != "move" or not info.get("target_root"):
                rejected[key] = info.get("reason") or "原盘无法完整迁入独占的空目录"
        if not rejected:
            for key, paths in candidates.items():
                trial[claims[key][0].anchor]["policy_original"] = key
                for path in paths:
                    selections.pop(path, None)
            entries.update(trial)
            return dirs
        for key, reason in rejected.items():
            entries[claims[key][0].anchor]["policy_block"] = reason
            del candidates[key]
    return ordinary(entries)
