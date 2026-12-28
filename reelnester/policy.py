"""Backtest frozen alternatives. Only an explicit matching approval replaces a preview."""

from . import inventory, pipeline, policy_compare, policy_report, policy_rules, repository, review_trial
from .io import check_database
from .tree import digest, require


def _snapshot(settings, index, base, bundle, rules, audit, truth):
    """Never acquire observations for a historical plan or promote trial evidence."""
    require("batch_review" not in bundle, "use the original plan before batch review")
    require("quality" in bundle, "run all with best_version=true before testing preferences")
    policy = dict(
        base_plan_id=base["plan_id"],
        base_evidence_id=base["evidence_id"],
        rules=rules,
        audit=audit,
    )
    proposed = dict(bundle, policy=policy)
    report = dict(
        plan_id=base["plan_id"],
        scan_id=index["scan_id"],
        candidate_id=None,
        changes={},
        labels={},
        unlabelled=None,
        blockers=[],
        checks={},
    )
    result = None
    try:
        require(pipeline._replay(index, bundle, settings).plan == base, "原计划无法重放")
        result = pipeline.calculate(index, proposed)
        report.update(policy_compare.compare(index, proposed, base, result.plan, truth))
        replay = pipeline._replay(index, proposed, settings)
        require(replay == result, "候选计划无法重放")
        _, checks = pipeline.projection_checks(result, proposed, settings)
        report["checks"] = dict(replayed=True, **checks)
        if checks["projected_moves"] or not checks["review_retained"]:
            report["blockers"].append(
                dict(code="projection", source="", reason="投影产生额外移动或遗漏复核项")
            )
        if checks["projected_unavailable"] or any(q["error"] for q in bundle["queries"]):
            report["blockers"].append(dict(code="unavailable", source="", reason="离线证据不完整"))
    except ValueError as exc:
        report["blockers"].append(dict(code="validation", source="", reason=str(exc)))
    return report, result, proposed


def _trial(db, settings, index, plan, bundle, rules, history, truth):
    plans = {plan["plan_id"]: plan}
    for pid in history:
        require(pid not in plans, "select each historical plan once")
        plans[pid] = repository.load_plan(db, pid)
    labels = policy_compare.labels(truth, plans)
    audit = digest(dict(controls=list(plans), labels=labels, rules=rules))
    current, result, proposed = _snapshot(
        settings, index, plan, bundle, rules, audit, labels.get(plan["plan_id"], {})
    )
    snapshots = [current]
    for pid in history:
        previous = plans[pid]
        scan = inventory.load(db, previous["scan_id"])
        _, frozen = repository.evidence(db, scan["scan_id"], previous["evidence_id"])
        alternative, _, _ = _snapshot(
            settings, scan, previous, frozen, rules, audit, labels.get(pid, {})
        )
        snapshots.append(alternative)
    blocked = sum(len(item["blockers"]) for item in snapshots)
    report = dict(schema=1, rules=rules, snapshots=snapshots, blocked=blocked, ok=blocked == 0)
    report["fingerprint"] = digest(report)
    return report, result, proposed


def command(settings, *, rules=None, history=(), truth=None, enable=None, revert=None, allow_ssh=False):
    """A policy approval selects this exact preview. It cannot authorize file operations."""
    require(not settings.host or allow_ssh, "remote policy review needs --allow-ssh")
    state = settings.check().state
    require((rules is None) != (revert is None), "choose rules or revert")
    if revert is not None:
        require(not history and truth is None and enable is None, "revert only accepts the active plan")
    for path in (rules, truth):
        if path is not None:
            settings.outside(path)
            require(path.is_file() and not path.is_symlink(), "expected a local policy input file")
    recipe = policy_rules.load(rules) if rules else None
    path = state / "catalog.sqlite"
    check_database(path, "catalog")
    require(path.is_file(), "missing preview, run all first")
    with repository.catalog_db(path) as db:
        index, plan, bundle = pipeline.published(db, state)
        require("batch_review" not in plan, "clear the batch review before changing policy")
        require("feedback" not in plan, "revert the active feedback rule before changing policy")
        review_trial.check_source(db, settings, index, plan, bundle)
        if revert is not None:
            return review_trial.restore(db, settings, index, plan, revert, "policy")
        require("policy" not in plan, "revert the active policy before testing another")
        report, result, proposed = _trial(db, settings, index, plan, bundle, recipe, history, truth)
        return review_trial.offer(
            db,
            settings,
            plan,
            "policy",
            report,
            policy_report.render(report),
            report["snapshots"][0]["candidate_id"],
            proposed,
            result,
            enable,
        )
