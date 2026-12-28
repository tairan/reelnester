"""Offer scoped #16 rules for local review without publishing a plan or an approval."""

import json
import os
import re
from collections import Counter
from pathlib import Path

from . import policy, policy_rules
from .catalog import work_key
from .config import Settings
from .quality import POLICY
from .tree import digest, require


def select(index, plan, bundle, works: list[str]) -> list[dict]:
    """Export only work keys and video counts from a checked, published baseline."""
    require(
        isinstance(works, list)
        and works
        and all(isinstance(key, str) for key in works)
        and len(set(works)) == len(works),
        "select each work explicitly and only once",
    )
    require(
        all(isinstance(record, dict) for record in (index, plan, bundle))
        and isinstance(index.get("scan_id"), str)
        and index["scan_id"] == plan.get("scan_id") == bundle.get("scan_id")
        and isinstance(plan.get("plan_id"), str)
        and isinstance(plan.get("evidence_id"), str)
        and isinstance(plan.get("entries"), dict),
        "expected a matching published preview",
    )
    require(
        not ({"batch_review", "policy", "feedback"} & (plan.keys() | bundle.keys())),
        "use the original preview before batch review, policy or feedback",
    )
    quality = bundle.get("quality")
    require(
        isinstance(quality, dict)
        and quality.keys() == {"policy", "probes", "alignments"}
        and quality["policy"] == POLICY
        and isinstance(quality["probes"], dict)
        and isinstance(quality["alignments"], list)
        and isinstance(plan.get("selections"), dict),
        "run all with best_version=true before testing preferences",
    )
    counts = Counter()
    for entry in plan["entries"].values():
        require(isinstance(entry, dict), "invalid plan entry")
        # A confirmed disc has just one media identity, on its anchor.
        if not (media := entry.get("media")):
            continue
        require(
            isinstance(media, dict)
            and media.get("kind") in ("movie", "tv")
            and type(media.get("id")) is int
            and media["id"] > 0,
            "invalid work identity",
        )
        if entry.get("kind") == "file" and entry.get("status") in ("move", "keep", "duplicate"):
            counts[work_key(media["kind"], media["id"])] += 1
    require(all(key in counts for key in works), "select confirmed movie/ID or tv/ID works")
    return [dict(work=key, members=counts[key]) for key in sorted(works)]


def _check_cache(state):
    require(isinstance(state, Path) and not state.is_symlink() and state.is_dir(), "invalid state")
    cache = state / "cache"
    require(not cache.is_symlink(), "unsafe policy cache directory")
    # Projection may query additional keys beyond the original acquisition.
    if cache.exists():
        with os.scandir(cache) as entries:
            for item in entries:
                if re.fullmatch(r"[0-9a-f]{64}\.json", item.name.casefold()):
                    require(item.is_file(follow_symlinks=False), "unsafe policy cache entry")


def _details(report, scope):
    """Do not expose other works through collisions or a replay exception."""
    changes, visible = [], set()
    for path, change in sorted(report["changes"].items()):
        before, after = change["before"], change["after"]
        works = {before.get("work"), after.get("work")} - {None}
        if works and works <= scope:
            visible.add(path)
            changes.append(
                dict(source=path, before=before["target"], after=after["target"], reason=after["reason"])
            )
    blockers = []
    for block in report["blockers"]:
        code, source, reason = block["code"], block["source"], block["reason"]
        if code == "validation":
            source, reason = "", "离线证据或计划未通过重放校验"
        elif source and source not in visible:
            source, reason = "", "无法在授权作品范围内完成试算"
        blockers.append(dict(code=code, source=source, reason=reason))
    return changes, blockers


def evaluate(state: Path, index, plan, bundle, items: list[dict], rules: dict) -> dict:
    """Run the native trial in memory. No activation fingerprint crosses this interface."""
    policy_rules.validate(rules)
    require(
        rules["scope"] != ["*"]
        and isinstance(items, list)
        and all(isinstance(item, dict) and type(item.get("members")) is int for item in items)
        and items == select(index, plan, bundle, rules["scope"]),
        "policy scope must match the selected works",
    )
    audit = digest(dict(controls=[plan["plan_id"]], labels={}, rules=rules))
    try:
        _check_cache(state)
        report, _, _ = policy._snapshot(Settings(state=state), index, plan, bundle, rules, audit, {})
    except (OSError, LookupError, TypeError, AttributeError) as exc:
        raise ValueError("invalid policy evidence or cache") from exc
    changes, blockers = _details(report, set(rules["scope"]))
    # Only integers, strings and string lists survive canonical v1 validation.
    toml = "".join(f"{k} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in sorted(rules.items()))
    return dict(
        rules=rules,
        toml=toml,
        changes=changes,
        blockers=blockers,
        replayed=report["checks"].get("replayed", False),
    )
