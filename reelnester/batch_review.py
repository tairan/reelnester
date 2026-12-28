"""Explicit, local planning boundary for the offline group review page."""

import json
import re

from . import batch_decisions, batch_groups, batch_report, execution, inventory, pipeline, repository
from .io import check_database, read, write, write_text
from .tree import require


def _unique(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), "duplicate review key")
    return data


def _read_actions(settings, path):
    settings.outside(path)
    require(path.is_file() and not path.is_symlink(), "expected a local decision file")
    request = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    require(
        isinstance(request, dict)
        and request.keys() == {"schema", "plan_id", "actions"}
        and type(request["schema"]) is int
        and request["schema"] == 1
        and isinstance(request["plan_id"], str)
        and re.fullmatch("[0-9a-f]{64}", request["plan_id"]),
        "invalid batch review file",
    )
    batch_decisions.validate_actions(request["actions"])
    return request


def _published(db, folder):
    plan = read(folder / "plan.json")
    require(plan == repository.load_plan(db, plan["plan_id"]), "published plan differs from catalog")
    index = inventory.load(db, plan["scan_id"])
    _, bundle = repository.evidence(db, index["scan_id"], plan["evidence_id"])
    return index, plan, bundle


def _base(index, bundle):
    original = dict(bundle)
    original.pop("batch_review", None)
    result = pipeline.calculate(index, original)
    groups = batch_groups.build(index, original, result.plan, result.review)
    return original, result, groups


def _report(folder, plan, groups, verification):
    actions = plan.get("batch_review", {}).get("actions", {})
    path = folder / "batch.html"
    write_text(path, batch_report.render(plan["plan_id"], groups, actions))
    return dict(
        mode="dry-run",
        ok=verification["ok"],
        plan_id=plan["plan_id"],
        report=str(path),
        groups=len(groups),
        confirmed=sum(v == "confirm" for v in actions.values()),
        held=sum(v == "hold" for v in actions.values()),
        invalidated=False,
        verification=verification,
    )


def _retire(folder):
    # Restoring the original evidence later must not resurrect an older authorization.
    proof = folder / "preflight.json"
    if proof.exists():
        write(proof, dict(status="superseded", fingerprint=None))


def _refresh(settings, previous, reason, live):
    """Recompute the entire dependency graph without importing any stale choices."""
    folder = settings.state
    _retire(folder)
    result = pipeline.run("all", settings)
    with repository.catalog_db(folder / "catalog.sqlite") as db:
        index, plan, bundle = _published(db, folder)
    require(result["plan_id"] == plan["plan_id"], "preview changed while refreshing")
    _, _, groups = _base(index, bundle)
    report = _report(folder, plan, groups, result["verification"])
    before, after = previous["entries"], plan["entries"]
    changed = set(live.get("changed", ()))
    changes = {
        p: dict(before=before.get(p, {}).get("target"), after=after.get(p, {}).get("target"))
        for p in sorted(before.keys() | after.keys())
        if p in changed or before.get(p) != after.get(p)
    }
    report.update(
        ok=False,
        invalidated=True,
        reason=reason,
        previous_plan_id=previous["plan_id"],
        live_changes=live,
        changes=changes,
    )
    return report


def _replan(db, settings, original, base, actions):
    bundle = dict(original)
    if actions:
        bundle["batch_review"] = dict(
            base_plan_id=base.plan["plan_id"],
            base_evidence_id=base.plan["evidence_id"],
            actions=actions,
        )
    result = pipeline.calculate(base.index, bundle)
    folder = settings.state
    _retire(folder)
    write(folder / "verification.json", dict(ok=False, status="pending", command="batch-review"))
    repository.freeze(db, bundle)
    repository.save_plan(db, result.plan)
    write(folder / "evidence.json", bundle)
    pipeline.export(folder, result, full=True)
    return result.plan, pipeline.verify(db, settings, live=True)


def command(settings, *, decisions=None, allow_ssh=False):
    """Rebuild the offered comparisons locally and re-scan before trusting a decision."""
    require(not settings.host or allow_ssh, "batch review of a remote library needs --allow-ssh")
    folder = settings.check().state
    request = _read_actions(settings, decisions) if decisions is not None else None
    db_path = folder / "catalog.sqlite"
    check_database(db_path, "catalog")
    require(db_path.is_file(), "missing preview, run all first")
    with repository.catalog_db(db_path) as db:
        index, plan, bundle = _published(db, folder)
        if request is not None:
            require(request["plan_id"] == plan["plan_id"], "stale decision file, reopen batch review")
        verification = pipeline.verify(db, settings, live=True)
        live = verification["live"]
        reason = ""
        if not live["ok"]:
            reason = "媒体清单已变化，原决定作废，请检查新计划"
        else:
            try:
                execution.check_inputs(db, settings, index, plan, bundle, reviewing=True)
            except ValueError:
                reason = "识别依据或策略已变化，原决定作废，请检查新计划"
        if not reason:
            original, base, groups = _base(index, bundle)
            if request is not None:
                actions = request["actions"]
                batch_decisions.expand(groups, actions)
                if actions != plan.get("batch_review", {}).get("actions", {}):
                    plan, verification = _replan(db, settings, original, base, actions)
            if verification["live"]["ok"]:
                return _report(folder, plan, groups, verification)
            live = verification["live"]
            reason = "复核时媒体清单已变化，原决定作废，请检查新计划"
    return _refresh(settings, plan, reason, live)
