"""Validate a complete plan and project its result without filesystem access."""

from copy import deepcopy
from pathlib import PurePosixPath

from . import disc_layout
from .discs import discover
from .layout import archived_edition, canonical_incumbent, edition
from .naming import check_naming
from .policy_rules import naming_for
from .quality import DUPLICATES
from .signals import AREA, TYPES, VIDEO, eligible, in_review
from .tree import digest, parent, path_key, require, reserved_path


def _path(path, *, new=True):
    require(isinstance(path, str) and "\x00" not in path, "invalid path")
    for part in path.split("/"):
        length = len(part.encode("utf-8"))
        require(part not in ("", ".", "..") and (not new or length <= 255), "unsafe path")


def _selections(rows, entries, selections, naming, rules=None):
    """Only a corroborated, whole comparison can replace an archived member."""
    require(
        isinstance(selections, dict) and all(isinstance(e, dict) for e in entries.values()),
        "invalid decisions or version groups",
    )
    participants = set()
    displaced = set()
    for winner, group in selections.items():
        require(
            isinstance(group, dict)
            and winner in entries
            and isinstance(group.get("members"), list)
            and isinstance(group.get("incumbents"), list)
            and isinstance(group.get("edition"), str),
            "invalid group",
        )
        members = group["members"]
        require(
            all(isinstance(p, str) and p in entries for p in members + group["incumbents"]),
            "unknown member",
        )
        incumbents = set(group["incumbents"])
        require(
            len(members) >= 2 and members == sorted(set(members)) and winner in members,
            "invalid comparison members",
        )
        require(
            incumbents < set(members) and not participants.intersection(members),
            "overlapping or all-archived selection",
        )
        participants.update(members)
        primary = entries[winner]
        if "primary_target" in group:  # Plans predating this field still carry the entry target.
            require(group["primary_target"] == primary["target"], "primary target mismatch")
        require(
            primary["status"] in {"keep", "move"} and primary["target"].split("/")[0] in TYPES,
            "primary must remain in the library",
        )
        root = "/".join(primary["target"].split("/")[:2])
        identity = None
        for p in members:
            e = entries[p]
            m = e.get("media") or {}
            require(
                m.get("kind") in ("movie", "tv") and type(m.get("id")) is int, "missing version identity"
            )
            key = (m["kind"], m["id"], m.get("season"), m.get("episode"))
            require(m["id"] and (identity is None or key == identity), "unrelated version group")
            identity = key
            require(
                rows[p]["kind"] == "file" and PurePosixPath(p).suffix.lower() in VIDEO,
                "not a video version",
            )
            preset = naming_for(naming, rules, f"{key[0]}/{key[1]}")
            cut = archived_edition(p, preset) if p in incumbents else edition(p, m)
            require(cut == group["edition"], "different cut")
            if p in incumbents:
                require(
                    rows[p]["change"] == "unchanged"
                    and canonical_incumbent(p, root, key[2], key[3], naming=preset),
                    "invalid incumbent",
                )
                if p != winner:
                    displaced.add(p)
            else:
                require(eligible(p, rows[p]), "protected version")
            if p != winner:
                require(e["status"] == "duplicate" and e.get("winner") == winner, "unbound duplicate")
    for p, e in entries.items():
        if e.get("status") != "duplicate" or p in participants:
            continue
        owner = e.get("related")
        require(
            owner in participants
            and entries[owner]["status"] == "duplicate"
            and e.get("winner") == entries[owner]["winner"]
            and PurePosixPath(p).suffix.lower() not in VIDEO,
            "unverified duplicate or companion",
        )
    return displaced


def _entry(src, row, entry, displaced):
    require(isinstance(entry, dict), "invalid plan entry")
    kind, status, dst = entry.get("kind"), entry.get("status"), entry.get("target")
    require(kind == row["kind"], "entry type differs from source")
    require(status in ("keep", "move", "duplicate", "review", "system"), "unknown status")
    require((status == "system") == (row["change"] == "system"), "system status mismatch")
    _path(dst, new=dst != src)
    if status in ("review", "move", "duplicate"):
        require(
            isinstance(entry.get("reason"), str) and entry["reason"].strip(), "missing decision reason"
        )
    if src == dst:
        require(status not in ("move", "duplicate"), "move needs a different target")
        require(status != "review" or kind == "file", "only regular files can enter review")
        if kind == "file" and in_review(src) and eligible(src, row):
            require(
                status == "review" or PurePosixPath(src).suffix.lower() not in VIDEO,
                "review video needs an explicit decision",
            )
        return

    require(kind == "file" and (eligible(src, row) or src in displaced), "protected source")
    require(not reserved_path(dst), "protected destination")
    require("\\" not in dst and not any(ord(c) < 32 or ord(c) == 127 for c in dst), "unsafe new name")
    require(
        PurePosixPath(src).suffix.casefold() == PurePosixPath(dst).suffix.casefold(),
        "file extension changed",
    )
    if status == "duplicate":
        require(dst.startswith(DUPLICATES + "/"), "duplicate must be preserved separately")
    elif status == "review":
        require(dst.startswith(AREA + "/") and not src.startswith("_Review/"), "invalid review move")
    else:
        top, separator, _ = dst.partition("/")
        require(status == "move" and separator and top in TYPES, "invalid media move")


def _disc_dirs(rows, entries, copies):
    """Reconcile claims with the observed disc, never with a plan-supplied member list alone."""
    expected = {}
    anchors = {}
    destinations = {}
    claimed = set()
    for disc in discover(rows):
        require(claimed.isdisjoint(disc.members), "overlapping disc membership")
        claimed.update(disc.members)
        active = {p for p in disc.members if rows[p]["kind"] == "file" and eligible(p, rows[p])}
        anchor = disc.anchor
        if not active:
            require(all(entries[p]["target"] == p for p in disc.members), "protected disc")
            continue
        group = entries[anchor].get("disc")
        require(
            anchor in active
            and isinstance(group, dict)
            and group.get("anchor") == anchor
            and group.get("root") == disc.root
            and group.get("members") == disc.members,
            "unverified disc membership",
        )
        anchors.update(dict.fromkeys(active, anchor))
        if "target_root" not in group:
            require(
                "work" not in group
                and all(entries[p]["target"] == p for p in disc.members)
                and all(entries[p]["status"] == "review" for p in active),
                "partial disc review",
            )
            continue

        target = group["target_root"]
        require(
            disc.work
            and group.get("work") == disc.work
            and entries[anchor].get("media") == dict(disc.work, season=None, episode=None)
            and target == disc_layout.target_root(disc.work)
            and target not in destinations
            and (target == disc.root or target not in rows),
            "invalid disc destination",
        )
        destinations[target] = anchor
        paths = disc_layout.destinations(disc, target)
        require(
            active == disc.members.keys()
            and all(
                entries[p]["target"] == paths[p]
                and entries[p]["status"] == ("keep" if target == disc.root else "move")
                for p in active
            ),
            "partial disc move",
        )
        if target != disc.root:
            expected.update((p, paths[p]) for p in disc.dirs)

    for p, entry in entries.items():
        require(
            entry.get("disc_anchor") == anchors.get(p) and ("disc" in entry) == (anchors.get(p) == p),
            "invalid disc anchor",
        )
        target = entry["target"]
        if p != target:
            owner = destinations.get("/".join(target.split("/", 2)[:2]))
            require(not owner or anchors.get(p) == owner, "unrelated file in disc destination")
    require(copies == expected, "incomplete or unrelated disc directories")
    return set(expected.values())


def validate(index, plan):
    """Reject unsafe or incomplete plans before building any projected rows."""
    require(isinstance(index, dict) and isinstance(plan, dict), "invalid snapshot or plan")
    rows, entries, dirs = index.get("rows"), plan.get("entries"), plan.get("create_dirs")
    require(isinstance(rows, dict) and isinstance(entries, dict), "missing rows or entries")
    require(rows.keys() == entries.keys(), "source coverage mismatch")
    require(isinstance(dirs, list), "invalid create_dirs")
    if "scan_id" in plan:
        require(plan["scan_id"] == index.get("scan_id"), "plan refers to another scan")

    # Reserve even outgoing sources. This rules out swaps, rename chains and
    # case-only replacements on filesystems that fold case or Unicode.
    occupied = set()
    existing = set()
    for src, row in rows.items():
        _path(src, new=False)
        require(isinstance(row, dict) and row.get("kind") in ("file", "dir", "special"), "invalid type")
        require(
            row.get("change") in ("new", "unchanged", "modified", "moved", "system", "pending"),
            "invalid change",
        )
        key = path_key(src)
        require(key not in occupied, "ambiguous source path")
        occupied.add(key)
        if row["kind"] == "dir":
            existing.add(src)

    naming = plan.get("naming", "")
    check_naming(naming)
    rules = plan.get("policy", {}).get("rules")
    displaced = _selections(rows, entries, plan.get("selections", {}), naming, rules)
    required = set()
    for src, row in rows.items():
        require(not parent(src) or parent(src) in existing, "invalid source parent")
        _entry(src, row, entries[src], displaced)
        dst = entries[src]["target"]
        if dst == src:
            continue
        key = path_key(dst)
        require(key not in occupied, "destination collision")
        occupied.add(key)
        p = parent(dst)
        while p and p not in existing and p not in required:
            required.add(p)
            p = parent(p)

    required.update(_disc_dirs(rows, entries, plan.get("disc_dirs", {})))

    # A missing parent that aliases any directory, file, link or other
    # proposed file is not a free location for a new directory.
    for p in dirs:
        _path(p)
        key = path_key(p)
        require(key not in occupied, "directory collision")
        require(not parent(p) or parent(p) in existing, "missing or unordered parent")
        require(not reserved_path(p), "protected directory")
        existing.add(p)
        occupied.add(key)
    require(set(dirs) == required, "missing or redundant directories")


def project(index, plan):
    """Return an independent virtual inventory with no baseline promotion."""
    validate(index, plan)
    result = deepcopy({k: v for k, v in index.items() if k not in ("scan_id", "rows", "missing")})
    rows = result["rows"] = {}
    result["missing"] = []
    for src, row in index["rows"].items():
        dst = plan["entries"][src]["target"]
        change = "system" if row["change"] == "system" else "unchanged"
        # Match the next baseline scan: unchanged files held outside the
        # review area remain eligible for review, including disc members.
        if src == dst and plan["entries"][src]["status"] == "review" and not in_review(src):
            change = "pending"
        rows[dst] = dict(deepcopy(row), change=change, previous=src, baseline_path=dst)
    for path in plan["create_dirs"]:
        rows[path] = {
            "kind": "dir",
            "inode": 0,
            "size": 0,
            "mtime": 0,
            "change": "unchanged",
            "previous": None,
            "baseline_path": path,
        }
    require(len(rows) == len(index["rows"]) + len(plan["create_dirs"]), "entry count changed")
    result["scan_id"] = digest(result)
    return result
