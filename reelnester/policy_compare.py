"""Explain scoped plan changes. Keep reviewed facts separate from the control plan."""

import json
import re

from . import disc_layout, layout, policy_rules
from .catalog import Catalog, work_key
from .discs import discover
from .resolve import resolve
from .signals import extract
from .tree import require


def _unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate policy label")
    return result


def labels(path, plans):
    """A label names a source in one immutable plan, never an arbitrary destination."""
    if path is None:
        return {}
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    require(
        isinstance(data, dict)
        and data.keys() == {"schema", "plans"}
        and type(data["schema"]) is int
        and data["schema"] == 1
        and isinstance(data["plans"], dict)
        and data["plans"]
        and data["plans"].keys() <= plans.keys(),
        "invalid truth file or wrong plan ID",
    )
    for pid, items in data["plans"].items():
        entries = plans[pid]["entries"]
        require(isinstance(items, dict) and items, "expected labels by source")
        for p, ref in items.items():
            require(
                p in entries and entries[p]["kind"] == "file" and isinstance(ref, dict),
                "invalid labeled source",
            )
            if ref.keys() == {"status"}:
                require(ref["status"] in ("review", "move", "keep", "duplicate"), "invalid status")
            elif ref.keys() == {"related"}:
                owner = ref["related"]
                require(
                    isinstance(owner, str)
                    and owner in entries
                    and owner != p
                    and entries[owner]["kind"] == "file",
                    "invalid attachment owner",
                )
            else:
                work = ref.get("work")
                season, episode = ref.get("season"), ref.get("episode")
                require(
                    ref.keys() - {"primary"} == {"work", "season", "episode", "edition"}
                    and isinstance(work, str)
                    and re.fullmatch(r"(movie|tv)/[1-9][0-9]*", work)
                    and isinstance(ref["edition"], str)
                    and type(ref.get("primary", False)) is bool
                    and (
                        season is None and episode is None
                        if work.startswith("movie/")
                        else type(season) is int and season >= 0 and type(episode) is int and episode > 0
                    ),
                    "invalid expected identity",
                )
    return data["plans"]


def _decisions(plan):
    """Compare group membership and actual ownership, independently of filenames."""
    selections = {
        p: group["edition"] for group in plan.get("selections", {}).values() for p in group["members"]
    }
    paths = {}
    roots = {}
    for path, e in plan["entries"].items():
        if e["kind"] != "file":
            continue
        item = {k: e[k] for k in ("status", "target", "reason", "winner", "related") if k in e}
        if media := e.get("media"):
            key = work_key(media["kind"], media["id"])
            item.update(
                work=key,
                season=media.get("season"),
                episode=media.get("episode"),
                edition=selections.get(path, "" if e.get("disc") else layout.edition(path, media)),
                primary=e["status"] in ("move", "keep"),
            )
            if item["primary"]:
                roots["/".join(e["target"].split("/")[:2])] = key
        if "policy_hold" in e:
            item["work"] = e["policy_hold"]
        paths[path] = item
    for path, item in paths.items():
        entry = plan["entries"][path]
        if owner := entry.get("related") or entry.get("disc_anchor"):
            if work := paths.get(owner, {}).get("work"):
                item["work"] = work
        elif "related" in entry:
            if work := roots.get("/".join(entry["target"].split("/")[:2])):
                item["work"] = work
    return paths


def _check_groups(index, bundle, rules):
    """A planner may already have downgraded a conflicting destination to review."""
    facts = bundle["facts"]
    signals = extract(index["rows"], bundle["streams"], orders=facts.get("orders", ()))
    decisions = resolve(signals, facts)
    for path in bundle.get("policy_holds", {}):
        decisions.pop(path, None)
    groups = layout.groups(
        index["rows"],
        decisions,
        Catalog.from_records(bundle["catalog"]),
        best=True,
        naming=bundle.get("naming", ""),
        rules=rules,
    )
    for group in groups:
        if group.blocked and policy_rules.applies(rules, group.slot[0]):
            yield group.incoming[0], "作品目录已占用、归属不唯一或已有版本无法核实"


def _matches(actual, expected):
    return all(k in actual and actual[k] == v for k, v in expected.items())


def compare(index, bundle, base, candidate, truth):
    rules = candidate["policy"]["rules"]
    before, after = _decisions(base), _decisions(candidate)
    changes, blockers, checked = {}, {}, {}
    entries = candidate["entries"]
    originals = {e["policy_original"] for e in entries.values() if "policy_original" in e}
    allowed_disc = {p for e in entries.values() if "policy_original" in e for p in e["disc"]["members"]}

    def block(code, path, reason):
        blockers.setdefault((code, path), dict(code=code, source=path, reason=reason))

    for path, reason in _check_groups(index, bundle, rules):
        block("destination", path, reason)
    for disc in discover(index["rows"]):
        anchor = entries[disc.anchor]
        if (
            disc.work
            and policy_rules.applies(rules, work_key("movie", disc.work["id"]))
            and anchor["status"] == "review"
        ):
            reason = anchor.get("policy_block") or anchor["disc"]["reason"]
            if rules["preference"] == "original" or reason in (
                disc_layout.ROOT_MISMATCH,
                disc_layout.ROOT_OCCUPIED,
            ):
                block("destination", disc.anchor, reason)
    for path, old in before.items():
        new = after[path]
        entry = entries[path]
        if reason := entry.get("policy_block"):
            block("destination", path, reason)
        if path in truth:
            ref = truth[path]
            checked[path] = dict(before=_matches(old, ref), after=_matches(new, ref), expected=ref)
            if not checked[path]["after"]:
                block(
                    "truth",
                    path,
                    "候选违背独立标注" if checked[path]["before"] else "既有标注错误仍未修正",
                )
        if old == new:
            continue
        changes[path] = dict(before=old, after=new)
        work = old.get("work") or new.get("work")
        if not policy_rules.applies(rules, work):
            block("scope", path, "策略改变了授权作品之外的处置")
        if path in allowed_disc:
            continue
        if entry.get("policy_hold") in originals and new["target"] == path and new["status"] == "review":
            continue
        if old["status"] == "review" and new["status"] != "review":
            block("promotion", path, "未核实的对象被自动归档")
            continue
        if old["status"] != "review" and new["status"] == "review":
            block("destination", path, "候选撤销了已核实的版本或附件")
            continue
        if any(old.get(k) != new.get(k) for k in ("work", "season", "episode", "edition")):
            block("identity", path, "作品、季集或剪辑身份变化")
        if old.get("related") != new.get("related"):
            block("owner", path, "附件改绑到其他来源")
    return dict(
        plan_id=base["plan_id"],
        scan_id=index["scan_id"],
        candidate_id=candidate["plan_id"],
        changes=changes,
        blockers=list(blockers.values()),
        labels=checked,
        unlabelled=sum(
            1 for p, item in after.items() if item.get("primary") and "work" not in truth.get(p, {})
        ),
    )
