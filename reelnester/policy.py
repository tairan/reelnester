"""Backtest frozen alternatives. Only an explicit matching approval replaces a preview."""

from . import execution, inventory, pipeline, policy_compare, policy_report, policy_rules, repository
from .io import check_database, read, write, write_text
from .tree import digest, require


def _check_source(db, settings, index, plan, bundle):
    execution.check_inputs(db, settings, index, plan, bundle, reviewing=True)
    verification = pipeline.verify(db, settings, live=True, publish=False)
    require(
        verification["plan_id"] == plan["plan_id"] and verification["ok"],
        "preview or live source changed, regenerate and review first",
    )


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


def _publish(db, settings, prior, bundle, result):
    active = read(settings.state / "plan.json")
    require(active == prior, "active preview changed, repeat the trial")
    require(inventory.verify(result.index, settings.source)["ok"], "source changed during policy review")
    verification = pipeline.publish_revision(db, settings, bundle, result, "policy")
    return dict(
        mode="dry-run",
        ok=verification["ok"],
        plan_id=result.plan["plan_id"] if verification["ok"] else prior["plan_id"],
        previous_plan_id=prior["plan_id"],
        verification=verification,
    )


def _restore(db, settings, index, plan, requested):
    require(
        requested == plan["plan_id"] and "policy" in plan,
        "expected the active policy plan ID",
    )
    policy = plan["policy"]
    _, original = repository.evidence(db, index["scan_id"], policy["base_evidence_id"])
    result = pipeline._replay(index, original, settings)
    require(
        result.plan["plan_id"] == policy["base_plan_id"]
        and result.plan == repository.load_plan(db, policy["base_plan_id"]),
        "original policy inputs no longer reproduce the preview",
    )
    response = _publish(db, settings, plan, original, result)
    return dict(response, reverted=response["ok"])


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
        _check_source(db, settings, index, plan, bundle)
        if revert is not None:
            return _restore(db, settings, index, plan, revert)
        require("policy" not in plan, "revert the active policy before testing another")
        report, result, proposed = _trial(db, settings, index, plan, bundle, recipe, history, truth)
        folder = state / "policy"
        require(not folder.is_symlink(), "unsafe policy output")
        fingerprint = report["fingerprint"]
        data = folder / f"{fingerprint}.json"
        page = folder / f"{fingerprint}.html"
        response = dict(
            mode="dry-run",
            ok=report["ok"],
            plan_id=plan["plan_id"],
            enabled=False,
            candidate_id=report["snapshots"][0]["candidate_id"],
            fingerprint=fingerprint,
            blocked=report["blocked"],
            report=str(data),
            page=str(page),
        )
        markup = policy_report.render(report)
        if enable is None:
            write_text(page, markup)
            write(data, report)
            return response
        require(
            enable == fingerprint
            and data.is_file()
            and not data.is_symlink()
            and read(data) == report
            and page.is_file()
            and not page.is_symlink()
            and page.read_bytes() == markup.encode("utf-8"),
            "missing or stale policy trial, review the latest report first",
        )
        if report["ok"]:
            response.update(_publish(db, settings, plan, proposed, result))
            response["enabled"] = response["ok"]
        return response
