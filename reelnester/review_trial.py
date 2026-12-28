"""Approval and rollback for a single revision of a verified preview."""

from . import execution, inventory, pipeline, repository
from .io import read, write, write_text
from .tree import digest, require


def check_source(db, settings, index, plan, bundle, *, live=True):
    corrections = execution.check_inputs(db, settings, index, plan, bundle, reviewing=True)
    verification = pipeline.verify(db, settings, live=live, publish=False)
    require(
        verification["plan_id"] == plan["plan_id"] and verification["ok"],
        "preview or live source changed, regenerate and review first",
    )
    return corrections


def _publish(db, settings, prior, bundle, result, key):
    active = read(settings.state / "plan.json")
    require(active == prior, "active preview changed, repeat the trial")
    require(inventory.verify(result.index, settings.source)["ok"], "source changed during review")
    verification = pipeline.publish_revision(db, settings, bundle, result, key)
    return dict(
        mode="dry-run",
        ok=verification["ok"],
        plan_id=result.plan["plan_id"] if verification["ok"] else prior["plan_id"],
        previous_plan_id=prior["plan_id"],
        verification=verification,
    )


def restore(db, settings, index, plan, requested, key):
    require(
        requested == plan["plan_id"] and key in plan,
        f"expected the active {key} plan ID",
    )
    trial = plan[key]
    _, original = repository.evidence(db, index["scan_id"], trial["base_evidence_id"])
    result = pipeline._replay(index, original, settings)
    require(
        result.plan["plan_id"] == trial["base_plan_id"]
        and result.plan == repository.load_plan(db, trial["base_plan_id"]),
        f"original {key} inputs no longer reproduce the preview",
    )
    response = _publish(db, settings, plan, original, result, key)
    return dict(response, reverted=response["ok"])


def offer(
    db, settings, plan, key, report, markup, candidate_id, proposed, result, enable, *, confirmed=()
):
    """Bind the displayed explanation and the data to the same reproducible candidate."""
    folder = settings.state / key
    require(not folder.is_symlink(), f"unsafe {key} output")
    fingerprint = report["fingerprint"]
    data = folder / f"{fingerprint}.json"
    page = folder / f"{fingerprint}.html"
    response = dict(
        mode="dry-run",
        ok=report["ok"],
        plan_id=plan["plan_id"],
        enabled=False,
        candidate_id=candidate_id,
        fingerprint=fingerprint,
        blocked=report["blocked"],
        report=str(data),
        page=str(page),
    )
    if enable is None:
        write_text(page, markup)
        write(data, report)
        return response
    require(
        enable == fingerprint
        and data.is_file()
        and not data.is_symlink()
        and digest(read(data)) == digest(report)
        and page.is_file()
        and not page.is_symlink()
        and page.read_bytes() == markup.encode("utf-8"),
        f"missing or stale {key} trial, review the latest report first",
    )
    if report["ok"]:
        require(
            sorted(confirmed) == report.get("confirmation_required", []),
            "use --confirm once per listed unlabelled video, or --exclude and repeat the trial",
        )
        response.update(_publish(db, settings, plan, proposed, result, key))
        response["enabled"] = response["ok"]
    return response
