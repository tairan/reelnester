"""Validate frozen inventories and inspect published previews without replaying them."""

import re
from copy import deepcopy
from pathlib import Path, PurePosixPath

from . import (
    companions,
    content,
    contract_io,
    inventory,
    policy_rules,
    projection,
    quality,
    repository,
    subtitles,
)
from .signals import VIDEO
from .tree import digest, parent, path_key, require

_FORMAT = "reelnester.snapshot"
_INDEX = {"root", "root_inode", "rows", "missing", "baseline_run", "baseline_fingerprint", "scan_id"}
_ROW = {"kind", "inode", "size", "mtime", "change", "baseline_path", "previous"}


def _sha(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value)


def _integer(value, minimum=0):
    return type(value) is int and minimum <= value < 2**63


def _metadata(meta):
    """The persisted subset of inventory._metadata, excluding audit-only fields."""
    require(isinstance(meta, dict), "invalid NFO")
    if "error" in meta:
        require(
            meta.keys() == {"error"}
            and meta["error"] in ("invalid_xml", "unsupported_nfo", "too_large"),
            "invalid NFO error",
        )
        return
    require(meta.get("type") in ("movie", "tvshow", "season", "episodedetails"), "invalid NFO type")
    for key, value in meta.items():
        if key in ("type", "title", "originaltitle", "showtitle", "imdb"):
            require(isinstance(value, str) and value, "invalid NFO text")
        elif key in ("year", "season", "episode", "runtime"):
            require(_integer(value) or (isinstance(value, str) and value), "invalid NFO number")
        elif key in ("tmdb", "tvdb"):
            require(_integer(value, 1), "invalid NFO ID")
        elif key == "stream":
            require(
                isinstance(value, dict)
                and value.keys() <= {"codec", "width", "height", "durationinseconds", "aspect"}
                and all(isinstance(text, str) for text in value.values()),
                "invalid NFO stream",
            )
        elif key == "conflicts":
            require(
                isinstance(value, dict)
                and value.keys() <= {"season", "episode", "tmdb", "imdb", "tvdb"}
                and value.keys().isdisjoint(meta)
                and all(
                    isinstance(items, list)
                    and items
                    and all(isinstance(item, str) and item for item in items)
                    and items == sorted(set(items))
                    for items in value.values()
                ),
                "invalid NFO conflicts",
            )
        else:
            raise ValueError("unknown NFO field")


def _entry(path, row):
    require(isinstance(row, dict) and _ROW <= row.keys(), "incomplete inventory entry")
    kind, change = row["kind"], row["change"]
    require(kind in ("file", "dir", "special"), "invalid inventory kind")
    require(
        _integer(row["inode"]) and _integer(row["size"]) and _integer(row["mtime"], -(2**63)),
        "invalid inventory identity",
    )
    fields = _ROW
    if kind == "file" and path.lower().endswith(".nfo") and "@eadir" not in path.casefold().split("/"):
        fields = fields | {"nfo"}
        meta = row.get("nfo")
        _metadata(meta)
        if meta.get("type") in ("movie", "tvshow") and "tmdb" in meta:
            fields |= {"type", "tmdb"}
            require(
                row.get("type") == meta["type"]
                and _integer(row.get("tmdb"), 1)
                and row["tmdb"] == meta["tmdb"],
                "inconsistent NFO identity",
            )
    require(row.keys() == fields, "unknown inventory field")
    require((change == "system") == inventory.system(path), "invalid system entry")
    base = row["baseline_path"]
    if change == "new":
        require(base is None, "new entry has a baseline")
    elif change == "moved":
        require(base is not None and base != path, "invalid move history")
    elif change != "system":
        require(
            change in ("unchanged", "pending", "modified") and base == path, "invalid change history"
        )


def _reserve(seen, path):
    projection._path(path, new=False)
    key = path_key(path)
    require(key not in seen, "ambiguous inventory path")
    seen.add(key)


def _validate(index):
    require(
        isinstance(index, dict) and index.keys() in (_INDEX, _INDEX | {"archive_sha256"}),
        "unknown inventory format",
    )
    root = index["root"]
    require(isinstance(root, str) and "\0" not in root and root.startswith("/"), "invalid root")
    root.encode("utf-8")
    source = PurePosixPath(root)
    require(
        str(source) == root and ".." not in source.parts and _integer(index["root_inode"]),
        "invalid root",
    )
    run = index["baseline_run"]
    require(_sha(index["baseline_fingerprint"]), "invalid baseline fingerprint")
    archive = "archive_sha256" in index
    if archive:
        require(
            _sha(index["archive_sha256"]) and isinstance(run, str) and re.fullmatch("[a-f0-9]+", run),
            "invalid archived baseline",
        )
    else:
        require(run == "" or _sha(run), "invalid baseline scan")

    rows, missing = index["rows"], index["missing"]
    require(isinstance(rows, dict) and isinstance(missing, list), "invalid inventory")
    # Names may legitimately recur across generations, e.g. a case-only rename.
    current, baseline, previous = set(), set(), set()
    for path in missing:
        _reserve(baseline, path)
        require(path not in rows, "missing entry still present")
    require(missing == sorted(missing), "unordered missing entries")
    for path, row in rows.items():
        _reserve(current, path)
        _entry(path, row)
        base, original = row["baseline_path"], row["previous"]
        if base is not None:
            _reserve(baseline, base)
            require(base == path or base not in rows, "moved source still present")
        if not archive:
            require(original == base, "inconsistent baseline path")
        elif original is not None:
            _reserve(previous, original)
            require(base is not None, "unexpected original path")
    require(run or not baseline, "missing baseline scan")
    require(all(not parent(p) or parent(p) in baseline for p in baseline), "invalid baseline parent")
    for path in rows:
        folder = parent(path)
        require(
            not folder or (folder in rows and rows[folder]["kind"] == "dir"), "invalid source parent"
        )
    require(
        digest({k: v for k, v in index.items() if k != "scan_id"}) == index["scan_id"],
        "damaged inventory",
    )


def migrate(value: dict) -> dict:
    """Wrap a validated, unversioned index without changing its scan identity."""
    require(isinstance(value, dict), "invalid snapshot")
    wrapped = "format" in value
    if wrapped:
        require(
            value.keys() == {"format", "version", "inventory", "snapshot_id"}
            and value["format"] == _FORMAT
            and type(value["version"]) is int
            and value["version"] == 1,
            "unknown snapshot format or version",
        )
    index = value["inventory"] if wrapped else value
    _validate(index)
    result = dict(format=_FORMAT, version=1, inventory=deepcopy(index))
    result["snapshot_id"] = digest(result)
    require(not wrapped or value["snapshot_id"] == result["snapshot_id"], "damaged snapshot")
    return result


def _versions(plan, bundle):
    """Check the formats we describe without recalculating historical decisions."""
    for key, version in (
        ("quality", quality.POLICY),
        ("content", content.POLICY),
        ("subtitles", subtitles._POLICY),
    ):
        if key in bundle:
            item = bundle[key]
            require(isinstance(item, dict) and item.get("policy") == version, f"unknown {key} policy")
    if "content" in plan:
        require(plan["content"].get("policy") == content.POLICY, "unknown content policy")
    if "subtitles" in plan:
        repository.check_schema(plan["subtitles"], "subtitles")
    for key in ("policy", "feedback"):
        if key in plan or key in bundle:
            require(
                isinstance(plan.get(key), dict) and digest(plan[key]) == digest(bundle.get(key)),
                f"{key} differs from evidence",
            )
    if "policy" in plan:
        policy_rules.validate(plan["policy"].get("rules"))
    if "feedback" in plan:
        from .feedback_rules import VERSION

        require(plan["feedback"]["rule"]["version"] == VERSION, "unknown feedback version")


def _decisions(entries):
    for path, entry in entries.items():
        if (media := entry.get("media")) is not None:
            require(
                isinstance(media, dict)
                and media.get("kind") in ("movie", "tv")
                and type(media.get("id")) is int
                and media["id"] > 0
                and all(media.get(k) is None or _integer(media[k]) for k in ("season", "episode")),
                "invalid decision identity",
            )
        if "policy_hold" in entry:
            key = entry["policy_hold"]
            require(isinstance(key, str) and re.fullmatch("movie/[1-9][0-9]*", key), "invalid held work")
        # Only artwork and NFOs can be shared. Projection checks disc anchors separately.
        owner = entry.get("related")
        if "related" in entry:
            suffix = PurePosixPath(path).suffix.lower()
            require(
                entry["kind"] == "file"
                and "disc_anchor" not in entry
                and (
                    suffix == ".nfo"
                    or suffix in companions._IMAGES
                    or (suffix in companions._SUBS and owner is not None)
                ),
                "invalid companion type",
            )
        if owner is not None:
            require(
                isinstance(owner, str)
                and owner != path
                and owner in entries
                and entries[owner]["kind"] == "file"
                and PurePosixPath(owner).suffix.lower() in VIDEO,
                "invalid companion owner",
            )
        if "winner" in entry:
            require(entry["status"] == "duplicate", "unexpected primary video")
        reason = entry.get("disc", {}).get("reason")
        require(reason is None or isinstance(reason, str), "invalid disc reason")


def published(state: Path) -> tuple[dict, dict, dict]:
    """Inspect the frozen data only. Legacy evidence need not replay under current algorithms."""
    require(not state.is_symlink(), "linked snapshot state")
    with repository.readonly_catalog(state) as db:
        plan = contract_io.load(state / "plan.json")
        repository.check_schema(plan, "plan")
        pid = plan.get("plan_id")
        # Compare the digests as well as the records. Python considers True and 1 equal.
        require(
            plan.get("mode") == "dry-run"
            and digest({k: v for k, v in plan.items() if k != "plan_id"}) == pid,
            "invalid published plan",
        )
        require(plan == repository.load_plan(db, pid), "published plan differs from catalog")
        index = contract_io.load(state / "index.json")
        _validate(index)
        require(index == inventory.load(db, plan["scan_id"]), "published index differs from catalog")
        bundle = contract_io.load(state / "evidence.json")
        repository.check_evidence_version(bundle)
        eid, stored = repository.evidence(db, index["scan_id"], plan["evidence_id"])
        require(
            digest(bundle) == eid == plan["evidence_id"] and bundle == stored,
            "published evidence differs from catalog",
        )
    _versions(plan, bundle)
    projection.validate(index, plan)
    _decisions(plan["entries"])
    return index, plan, bundle
