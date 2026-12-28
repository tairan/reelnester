"""Learn one local TV spelling and test it without touching the active preview."""

from . import (
    feedback_compare,
    feedback_report,
    feedback_rules,
    inventory,
    pipeline,
    policy_compare,
    repository,
    review_trial,
)
from .io import check_database
from .tree import digest, require


def _trial(settings, index, base, bundle, example, exclusions, truth, corrections):
    # Derivation has no access to holdout answers. Even a rejected attempt keeps
    # its inputs bound to the report so it cannot stand in for a later trial.
    # A blocked file cannot train the resolver. Its human review still
    # constrains the trial and disqualifies it as independent evidence.
    inactive = {p: ref for p, ref in corrections.items() if p not in bundle["facts"]["corrections"]}
    rule = feedback_rules.derive(index, bundle, base, example, exclusions, inactive=inactive)
    pid = base["plan_id"]
    labels = policy_compare.labels(truth, {pid: base})[pid]
    feedback = dict(
        base_plan_id=pid,
        base_evidence_id=base["evidence_id"],
        rule=rule,
        exclude=exclusions,
        audit=digest(labels),
    )
    if inactive:
        feedback["inactive_corrections"] = inactive
    proposed = dict(bundle, feedback=feedback)
    report = dict(
        schema=1,
        plan_id=pid,
        scan_id=index["scan_id"],
        rule=rule,
        exclude=exclusions,
        audit=feedback["audit"],
        candidate_id=None,
        changes={},
        labels={},
        unlabelled=[],
        confirmation_required=[],
        blockers=list(rule["blockers"]),
        checks={},
    )
    # First discover the complete set of affected attachments. Capture the
    # change times for just these files in the ordinary local or SSH scan.
    draft = None
    if not report["blockers"]:
        try:
            draft = pipeline.calculate(index, proposed)
        except ValueError as exc:
            report["blockers"].append(dict(code="validation", source="", reason=str(exc)))
    tracked = labels.keys() | rule["sources"].keys() | rule["matches"].keys() | rule["exceptions"].keys()
    if draft:
        tracked.update(
            p
            for p, entry in draft.plan["entries"].items()
            if entry["kind"] == "file" and entry != base["entries"][p]
        )
    live = inventory.verify(index, settings.source, ctimes=dict.fromkeys(sorted(tracked)))
    require(live["ok"], "live source changed, regenerate and review first")
    result = None
    if draft:
        required = sorted(
            p
            for p in rule["matches"]
            if draft.plan["entries"][p]["status"] in {"move", "keep"} and "work" not in labels.get(p, {})
        )
        report["confirmation_required"] = required
        proposed["feedback"] = dict(feedback, ctime=live["ctime"], confirmation_required=required)
        try:
            result = pipeline.calculate(index, proposed)
            require(result.plan["entries"] == draft.plan["entries"], "候选文件范围发生变化")
            report.update(feedback_compare.compare(index, bundle, base, result.plan, rule, labels))
            report["candidate_id"] = result.plan["plan_id"]
            require(pipeline._replay(index, proposed, settings) == result, "候选计划无法离线重放")
            _, checks = pipeline.projection_checks(result, proposed, settings)
            report["checks"] = dict(replayed=True, **checks)
            if checks["projected_moves"] or not checks["review_retained"]:
                report["blockers"].append(
                    dict(code="projection", source="", reason="再次整理出现额外移动或复核对象变化")
                )
            if checks["projected_unavailable"] or any(q["error"] for q in bundle["queries"]):
                report["blockers"].append(
                    dict(code="unavailable", source="", reason="离线证据不完整，请先补全缓存")
                )
        except ValueError as exc:
            report["blockers"].append(dict(code="validation", source="", reason=str(exc)))
    report.update(blocked=len(report["blockers"]), ok=not report["blockers"])
    report["fingerprint"] = digest(report)
    return report, proposed, result


def command(
    settings,
    *,
    example=None,
    truth=None,
    exclude=None,
    enable=None,
    confirm=None,
    revert=None,
    allow_ssh=False,
):
    require(not settings.host or allow_ssh, "remote feedback review needs --allow-ssh")
    require(not confirm or enable is not None, "--confirm requires --enable")
    state = settings.check().state
    if revert is not None:
        require(
            example is None and truth is None and enable is None and not exclude,
            "revert only accepts the active plan",
        )
    else:
        require(example and truth is not None, "provide --example and independent --truth")
        settings.outside(truth)
        require(truth.is_file() and not truth.is_symlink(), "expected a local holdout file")
    exclusions = dict(exclude or ())
    require(len(exclusions) == len(exclude or ()), "duplicate feedback exclusion")
    require(all(reason.strip() for reason in exclusions.values()), "each exclusion needs a reason")
    database = state / "catalog.sqlite"
    check_database(database, "catalog")
    require(database.is_file(), "missing preview, run all first")
    with repository.catalog_db(database) as db:
        index, plan, bundle = pipeline.published(db, state)
        require("batch_review" not in plan, "clear the batch review before testing feedback")
        require("policy" not in plan, "revert the active policy before testing feedback")
        # The trial captures live times once its scope is known. Reverting
        # verifies the original plan live, not the obsolete approval times.
        corrections = review_trial.check_source(db, settings, index, plan, bundle, live=False)
        if revert is not None:
            return review_trial.restore(db, settings, index, plan, revert, "feedback")
        require("feedback" not in plan, "revert the active feedback rule before testing another")
        report, proposed, result = _trial(
            settings, index, plan, bundle, example, exclusions, truth, corrections
        )
        return review_trial.offer(
            db,
            settings,
            plan,
            "feedback",
            report,
            feedback_report.render(report),
            report["candidate_id"],
            proposed,
            result,
            enable,
            confirmed=confirm or (),
        )
