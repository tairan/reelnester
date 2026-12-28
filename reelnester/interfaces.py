"""Stable read-only exports. Native data and execution remain separate interfaces."""

from . import contract_io, snapshots
from .catalog import work_key
from .policy_rules import applies
from .tree import require


def _rule(path, entry, work, plan, bundle, versions):
    """Describe the decision's governing inputs without reinterpreting its outcome."""
    if "review_action" in entry:
        return "batch_review"
    if path in bundle["facts"]["corrections"]:
        return "manual"
    if path in plan.get("feedback", {}).get("rule", {}).get("matches", {}):
        return "feedback"
    if "disc" in entry or "disc_anchor" in entry:
        return "disc"
    if "related" in entry:
        return "companion"
    if "policy_hold" in entry or applies(plan.get("policy", {}).get("rules"), work):
        return "policy"
    if path in versions:
        return "version_selection"
    if work:
        return "identity"
    return "review" if entry["status"] == "review" else "preserve"


def report(state):
    """Validate the saved structure, never claim to have replayed a historical algorithm."""
    index, plan, bundle = snapshots.published(state)
    versions = {p for v in plan.get("selections", {}).values() for p in v["members"]}
    decisions = []
    for path, entry in sorted(plan["entries"].items()):
        media = entry.get("media") or {}
        work = work_key(media["kind"], media["id"]) if media else entry.get("policy_hold")
        evidence = entry.get("evidence", [])
        require(
            isinstance(evidence, list)
            and all(isinstance(v, str) for v in evidence)
            and isinstance(entry.get("reason"), str)
            and entry["reason"].strip(),
            "invalid decision evidence",
        )
        decisions.append(
            dict(
                source=path,
                target=entry["target"],
                kind=entry["kind"],
                status=entry["status"],
                rule=_rule(path, entry, work, plan, bundle, versions),
                reason=entry["reason"],
                evidence=evidence,
                work=work,
                season=media.get("season"),
                episode=media.get("episode"),
                related=entry.get("related") or entry.get("disc_anchor"),
                disc_reason=entry.get("disc", {}).get("reason"),
                winner=entry.get("winner"),
            )
        )
    return dict(
        format="reelnester.report",
        version=1,
        mode="dry-run",
        validation="structure",
        scan_id=index["scan_id"],
        evidence_id=plan["evidence_id"],
        plan_id=plan["plan_id"],
        identity_policy=bundle.get("identity_policy"),
        naming=plan.get("naming", ""),
        policy=plan.get("policy", {}).get("rules", {}).get("version"),
        feedback=plan.get("feedback", {}).get("rule", {}).get("version"),
        decisions=decisions,
    )


def command(command, **args):
    if command == "contract":
        from .contract_schemas import describe

        return describe(args["schema"])
    try:
        if command == "snapshot":
            return snapshots.migrate(contract_io.load(args["input"]))
        if command == "report":
            return report(args["state"])
        from .plugins import exchange

        return exchange(**args)
    except (KeyError, IndexError, TypeError, AttributeError, OverflowError, RecursionError) as error:
        raise ValueError("invalid saved data for this interface") from error
