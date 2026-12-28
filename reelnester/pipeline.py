"""Application orchestration. Only collection uses a source or online provider."""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from . import alignment, content, inventory, layout, policy_rules, probe, repository, subtitles
from .catalog import Catalog, check_references, existing, fingerprint, work_key
from .config import Settings
from .io import read, write, write_text
from .orders import check_orders
from .planner import plan_library
from .projection import project
from .providers import Store, cache_name
from .quality import POLICY
from .report import render
from .research import acquire, active_corrections
from .resolve import resolve
from .review import prior_targets
from .signals import extract, in_review
from .tree import digest, require

IDENTITY_POLICY = repository.IDENTITY_POLICY


@dataclass(frozen=True)
class Result:
    index: dict
    plan: dict
    review: dict
    rejections: dict


def release_orders(settings):
    orders = read(settings.orders) if settings.orders else []
    check_orders(orders)
    return orders


def _bundle(index, streams, catalog, aliases, corrections, store, web, orders=None, *, naming=""):
    signals = extract(index["rows"], streams, orders=orders or ())
    facts = acquire(
        signals, store, catalog, aliases=aliases, corrections=corrections, web=web, orders=orders
    )
    if corrections:
        facts["corrections"] = active_corrections(signals, corrections, index["rows"])
    queries = [dict(key=list(k), cache=cache_name(k), error=e) for k, e in store.queries().items()]
    bundle = dict(
        schema=1,
        identity_policy=IDENTITY_POLICY,
        scan_id=index["scan_id"],
        catalog=catalog.export(),
        streams=streams,
        aliases=aliases,
        web=web,
        facts=facts,
        queries=queries,
    )
    # Preserve the old evidence and plan digests for libraries without a preset.
    if naming:
        bundle["naming"] = naming
    return bundle


def _measure_versions(index, bundle, catalog, settings, root):
    rows = index["rows"]
    signals = extract(rows, bundle["streams"], orders=bundle["facts"].get("orders", ()))
    decisions = resolve(signals, bundle["facts"])
    competing = [
        group
        for group in layout.groups(rows, decisions, catalog, best=True, naming=settings.naming)
        if not group.blocked and len(group.members) > 1
    ]
    paths = [p for group in competing for p in group.members]
    native = not settings.host and str(root) == index["root"]
    probes = probe.measure_quality(rows, paths, root, settings.state / "probe", native=native)
    episodes = [g.members for g in competing if g.slot[1] is not None]
    checks = alignment.measure(rows, episodes, probes, root, native=native)
    return dict(policy=POLICY, probes=probes, alignments=checks)


def references(settings, rows, inherited=None):
    aliases = read(settings.aliases) if settings.aliases else {}
    corrections = read(settings.corrections) if settings.corrections else (inherited or {})
    check_references(aliases, corrections, rows)
    return aliases, corrections


def probe_policy(settings):
    """Bind the effective header policy and optional mirror without publishing its path."""
    enabled = settings.probe or settings.best_version
    if enabled or settings.check_subtitles or settings.compare_content:
        return dict(headers=enabled, mirror=digest(str(settings.probe_root or "")))


def collect(index, settings: Settings, online=False, *, prior=None, inherited=None):
    """Read the local inputs once and materialize the complete decision inputs."""
    rows = index["rows"]
    archive = inventory.verified_archive(index, settings.archive)
    catalog = existing(rows, archive)
    if prior:
        for key, folders in prior.roots.items():
            for folder in folders:
                row = rows.get(folder)
                if row and row["kind"] == "dir" and row["change"] == "unchanged":
                    catalog.add(prior.works[key], folder)
    aliases, corrections = references(settings, rows, inherited)
    orders = release_orders(settings)
    streams = {}
    if settings.probe or settings.best_version:
        root = settings.probe_root or Path(settings.source.root)
        candidates = extract(rows, {}, orders=orders)
        incomplete = layout.incomplete_members(rows) if settings.best_version else set()
        streams = probe.measure(
            rows,
            [p for p, s in candidates.items() if p not in incomplete and "蓝光原盘" not in s.flags],
            root,
            settings.state / "probe",
            native=not settings.host and str(root) == index["root"],
        )
    store = Store(
        not online,
        settings.state / "cache",
        legacy_dir=settings.legacy_cache,
        sops_file=settings.sops_file,
    )
    bundle = _bundle(
        index,
        streams,
        catalog,
        aliases,
        corrections,
        store,
        settings.web,
        orders,
        naming=settings.naming,
    )
    if policy := probe_policy(settings):
        bundle["probe_policy"] = policy
    if settings.best_version:
        bundle["quality"] = _measure_versions(index, bundle, catalog, settings, root)
    if settings.compare_content or settings.check_subtitles:
        source = settings.source
        require(inventory.verify(index, source)["ok"], "source changed before content comparison")
        root = settings.probe_root or Path(source.root)
        native = not source.host and str(root) == source.root
        signals = extract(rows, streams, orders=orders)
        decisions = resolve(signals, bundle["facts"])
        if settings.compare_content:
            bundle["content"] = content.collect(
                index, signals, decisions, catalog, root, native=native, naming=settings.naming
            )
        if settings.check_subtitles:
            bundle["subtitles"] = subtitles.collect(index, root, native=native, decisions=decisions)
    return bundle, dict(store.stats)


def calculate(index, bundle, *, postponed=None):
    """Compile a report from frozen data, including all unresolved items."""
    repository.check_evidence_version(bundle, persisted=False)
    require(index["scan_id"] == bundle["scan_id"], "evidence for a different snapshot")
    choices = postponed
    batch = bundle.get("batch_review")
    feedback = bundle.get("feedback")
    if "feedback" in bundle:
        from .feedback_rules import derive

        require(
            isinstance(feedback, dict) and not ({"batch_review", "policy"} & bundle.keys()),
            "feedback requires the original preview",
        )
        base = dict(bundle)
        del base["feedback"]
        control = calculate(index, base).plan
        rule = feedback["rule"]
        require(
            feedback["base_plan_id"] == control["plan_id"]
            and feedback["base_evidence_id"] == control["evidence_id"]
            and not rule["blockers"]
            and rule
            == derive(
                index,
                base,
                control,
                rule["example"],
                feedback["exclude"],
                inactive=feedback.get("inactive_corrections"),
            ),
            "feedback no longer matches its original corrections",
        )
    if "batch_review" in bundle:
        from . import batch_decisions, batch_groups

        # Recreate the original suggestions before allowing even one group override.
        base = dict(bundle)
        del base["batch_review"]
        original = calculate(index, base)
        require(
            not postponed
            and isinstance(batch, dict)
            and batch.keys() == {"base_plan_id", "base_evidence_id", "actions"}
            and batch["base_plan_id"] == original.plan["plan_id"]
            and batch["base_evidence_id"] == original.plan["evidence_id"]
            and batch["actions"],
            "batch review does not match the original preview",
        )
        groups = batch_groups.build(index, base, original.plan, original.review)
        choices = batch_decisions.expand(groups, batch["actions"])
    signals = extract(index["rows"], bundle["streams"], orders=bundle["facts"].get("orders", ()))
    decisions = resolve(signals, bundle["facts"], feedback=feedback["rule"] if feedback else None)
    catalog = Catalog.from_records(bundle["catalog"])
    quality = bundle.get("quality")
    require(quality is None or quality["policy"] == POLICY, "unknown version policy")
    policy = bundle.get("policy")
    if "policy" in bundle:
        require(isinstance(policy, dict) and quality is not None, "policy requires version evidence")
        policy_rules.validate(policy.get("rules"))
    plan, review = plan_library(
        index,
        signals,
        decisions,
        catalog,
        evidence_id=digest(bundle),
        naming=bundle.get("naming", ""),
        quality=quality,
        content=content.evaluate(index, bundle["content"]) if "content" in bundle else None,
        subtitles=subtitles.evaluate(index, bundle["subtitles"]) if "subtitles" in bundle else None,
        review_hints=bundle.get("review_hints"),
        corrections=bundle["facts"]["corrections"],
        works=bundle["facts"]["works"],
        orders=bundle["facts"].get("orders", ()),
        choices=choices,
        batch_review=batch,
        policy=policy,
        feedback=feedback,
        policy_holds=bundle.get("policy_holds"),
    )
    reasons = {p: {str(k): v for k, v in d.rejected.items()} for p, d in decisions.items() if d.rejected}
    return Result(index, plan, review, reasons)


def _changes(plan):
    return dict(
        plan_id=plan["plan_id"],
        create_dirs=plan["create_dirs"],
        changes={p: e for p, e in plan["entries"].items() if p != e["target"]},
    )


def _selections(plan):
    return dict(plan_id=plan["plan_id"], groups=plan.get("selections", {}))


def retire_preflight(folder, next_plan=None):
    """A change of reviewed plan must not leave reusable authorization for a later replay."""
    proof = folder / "preflight.json"
    if not proof.exists():
        return
    published = folder / "plan.json"
    if next_plan is not None and published.is_file() and not published.is_symlink():
        try:
            prior = read(published)
        except ValueError:
            prior = None
        if isinstance(prior, dict) and (
            prior.get("plan_id") == next_plan["plan_id"]
            or not ({"batch_review", "policy", "feedback"} & (prior.keys() | next_plan.keys()))
        ):
            return
    write(proof, dict(status="superseded", fingerprint=None))


def export(folder: Path, result: Result, *, full=False):
    write(folder / "index.json", result.index)
    write(folder / "review.json", result.review)
    if full:
        retire_preflight(folder, result.plan)
        write(folder / "changes.json", _changes(result.plan))
        write(folder / "selections.json", _selections(result.plan))
        write(folder / "rejected.json", result.rejections)
        write_text(folder / "review.html", render(result.plan, result.review))
    write(folder / "plan.json", result.plan)


def _offline(settings, bundle):
    failures = {tuple(q["key"]): q["error"] for q in bundle["queries"] if q["error"]}
    return Store(
        True, settings.state / "cache", legacy_dir=settings.legacy_cache, replay_errors=failures
    )


def _replay(index, bundle, settings):
    """Read the provider cache offline and re-run every stage after scanning."""
    replay = _bundle(
        index,
        bundle["streams"],
        Catalog.from_records(bundle["catalog"]),
        bundle["aliases"],
        bundle["facts"]["corrections"],
        _offline(settings, bundle),
        bundle["web"],
        bundle["facts"].get("orders"),
        naming=bundle.get("naming", ""),
    )
    if "identity_policy" not in bundle:
        # Older inputs still have to reproduce every decision and export exactly.
        del replay["identity_policy"]
    for key in (
        "content",
        "quality",
        "review_hints",
        "subtitles",
        "batch_review",
        "probe_policy",
        "policy",
        "feedback",
        "policy_holds",
    ):
        if key in bundle:
            replay[key] = bundle[key]
    require(
        digest(replay) == digest(bundle),
        "offline evidence differs from frozen acquisition, use the original version or run all again",
    )
    return calculate(index, replay)


def _target_catalog(plan, bundle):
    catalog = Catalog.from_records(bundle["catalog"])
    for e in plan["entries"].values():
        m = e.get("media")
        if m and e["status"] in ("keep", "move"):
            work = (
                e.get("disc", {}).get("work") or bundle["facts"]["works"][work_key(m["kind"], m["id"])]
            )
            catalog.add(work, "/".join(e["target"].split("/")[:2]))
    return catalog


def held_corrections(plan, bundle):
    return {
        plan["entries"][p]["target"]: correction
        for p, correction in bundle["facts"]["corrections"].items()
        if plan["entries"][p]["status"] == "review"
    }


def _policy_holds(plan, rows):
    """Only carry stationary disc competitors through a projection or verified baseline."""
    return {
        p: item["policy_hold"]
        for p, item in plan["entries"].items()
        if "policy_hold" in item
        and item["status"] == "review"
        and p == item["target"]
        and rows.get(p, {}).get("change") == "pending"
    }


def _baseline_context(db, index):
    """Preserve decisions only when the file is still at its verified location."""
    plan = repository.baseline_plan(db, index["baseline_run"])
    if not plan:
        return None, {}, {}, {}
    _, bundle = repository.evidence(db, plan["scan_id"], plan["evidence_id"])
    rows = index["rows"]
    inherited = {
        path: ref
        for path, ref in held_corrections(plan, bundle).items()
        if path in rows and fingerprint(rows[path]) == ref["fingerprint"]
    }
    hints = prior_targets(plan, rows, bundle.get("review_hints", {}))
    return _target_catalog(plan, bundle), inherited, hints, _policy_holds(plan, rows)


def baseline_inputs(db, index):
    catalog, inherited, _, _ = _baseline_context(db, index)
    return catalog, inherited


def _pending(db, baseline_scan):
    plan = repository.baseline_plan(db, baseline_scan)
    if plan:
        for src, entry in plan["entries"].items():
            if entry["status"] == "review" and entry["target"] == src and not in_review(src):
                yield src


def _projected(result, bundle, settings):
    after = project(result.index, result.plan)
    catalog = _target_catalog(result.plan, bundle)
    entries = result.plan["entries"]

    def target(p):
        return entries[p]["target"]

    streams = {target(p): v for p, v in bundle["streams"].items()}
    reviews = {target(p): v for p, v in bundle["facts"]["corrections"].items()}
    projected = _bundle(
        after,
        streams,
        catalog,
        bundle["aliases"],
        reviews,
        _offline(settings, bundle),
        bundle["web"],
        bundle["facts"].get("orders"),
        naming=bundle.get("naming", ""),
    )
    hints = prior_targets(result.plan, after["rows"], bundle.get("review_hints", {}))
    if "policy" in bundle:
        projected["policy"] = bundle["policy"]
    if holds := _policy_holds(result.plan, after["rows"]):
        projected["policy_holds"] = holds
    if hints:
        projected["review_hints"] = hints
    if "subtitles" in bundle:
        projected["subtitles"] = subtitles.project(bundle["subtitles"], target)
    if "content" in bundle:
        projected["content"] = content.project(bundle["content"], target)
    if "quality" in bundle:
        q = bundle["quality"]
        projected["quality"] = dict(
            policy=q["policy"],
            probes={target(p): v for p, v in q["probes"].items()},
            alignments=[
                dict(c, shorter=target(c["shorter"]), longer=target(c["longer"]))
                for c in q["alignments"]
            ],
        )
    # A projection must preserve the same in-place holds. Confirmations never
    # authorize a second action on a file after it has been moved.
    postponed = {
        src: e["review_action"]
        for src, e in entries.items()
        if e.get("review_action", {}).get("action") == "hold"
    }
    return calculate(after, projected, postponed=postponed), projected["queries"]


def projection_checks(result, bundle, settings):
    """Use the same second-pass and review-retention checks for previews and policy trials."""
    projected, follow_up = _projected(result, bundle, settings)
    prior = {e["target"]: e.get("disc", {}).get("members") for e in result.review["items"].values()}
    retained = {p: e.get("disc", {}).get("members") for p, e in projected.review["items"].items()}
    return projected, dict(
        projected_moves=projected.plan["stats"]["proposed_moves"],
        projected_queries=len(follow_up),
        projected_unavailable=sum(q["error"] is not None for q in follow_up),
        review_retained=prior == retained,
    )


def published(db, folder):
    plan = read(folder / "plan.json")
    require(isinstance(plan, dict) and isinstance(plan.get("plan_id"), str), "invalid published plan")
    repository.check_schema(plan, "plan")
    require(plan == repository.load_plan(db, plan["plan_id"]), "published plan differs from catalog")
    index = inventory.load(db, plan["scan_id"])
    _, bundle = repository.evidence(db, index["scan_id"], plan["evidence_id"])
    return index, plan, bundle


def publish_revision(db, settings, bundle, result, command):
    """Verify the candidate before it can replace a preview or become the newest evidence."""
    folder = settings.state
    repeat = _replay(result.index, bundle, settings)
    require(repeat == result, "offline replay differs from candidate")
    projected, report = _assess(repeat, bundle, settings, live=True)
    if not report["ok"]:
        return report
    write(folder / "verification.json", dict(ok=False, status="pending", command=command))
    repository.freeze(db, bundle)
    repository.save_plan(db, result.plan)
    write(folder / "evidence.json", bundle)
    export(folder, result, full=True)
    require(
        published(db, folder) == (result.index, result.plan, bundle),
        "published revision differs from candidate",
    )
    _check_exports(folder, result.index, result.plan, bundle, repeat)
    _record_verification(folder, repeat, projected, report)
    return report


def verify(db, settings: Settings, *, live=False, publish=True):
    folder = settings.state
    index, plan, bundle = published(db, folder)
    repeat = _replay(index, bundle, settings)
    _check_exports(folder, index, plan, bundle, repeat)
    projected, report = _assess(repeat, bundle, settings, live=live)
    if publish:
        _record_verification(folder, repeat, projected, report)
    return report


def _check_exports(folder, index, plan, bundle, repeat):
    require(index == read(folder / "index.json"), "published index differs from catalog")
    exported = read(folder / "evidence.json")
    repository.check_evidence_version(exported)
    require(bundle == exported, "published evidence differs from catalog")
    require(_changes(plan) == read(folder / "changes.json"), "published changes differ from plan")
    if "selections" in plan or (folder / "selections.json").exists():
        require(
            _selections(plan) == read(folder / "selections.json"),
            "published selections differ from plan",
        )
    require(bundle["streams"] == read(folder / "streams.json"), "probe report differs from evidence")
    require(
        repeat.plan == plan and repeat.review == read(folder / "review.json"),
        "offline replay differs, use the original version or run all again",
    )
    require(repeat.rejections == read(folder / "rejected.json"), "rejection history differs")
    require(
        (folder / "review.html").read_text(encoding="utf-8") == render(repeat.plan, repeat.review),
        "HTML review differs from plan",
    )


def _assess(repeat, bundle, settings, *, live):
    projected, checks = projection_checks(repeat, bundle, settings)
    report = dict(
        plan_id=repeat.plan["plan_id"],
        replayed=True,
        **checks,
        queries=len(bundle["queries"]),
        unavailable=sum(q["error"] is not None for q in bundle["queries"]),
        providers=dict(Counter(q["key"][0] for q in bundle["queries"])),
        live=inventory.verify(
            repeat.index, settings.source, ctimes=bundle.get("feedback", {}).get("ctime")
        )
        if live
        else None,
    )
    report["ok"] = (
        not report["projected_moves"]
        and report["review_retained"]
        and (not live or report["live"]["ok"])
    )
    return projected, report


def _record_verification(folder, repeat, projected, report):
    export(folder / "repeat", repeat)
    export(folder / "projected", projected)
    write(folder / "verification.json", report)


def _preview_evidence(db, state, scan_id, requested):
    """Do not reactivate an archived rule through the newest-evidence fallback."""
    eid, bundle = repository.evidence(db, scan_id, requested)
    key = "feedback" if "feedback" in bundle else "policy"
    if key not in bundle:
        return eid, bundle
    active = {}
    if (state / "plan.json").is_file():
        _, active, _ = published(db, state)
        if active["scan_id"] != scan_id:
            active = {}
    if requested:
        require(active.get(key) == bundle[key], f"inactive {key}, backtest and enable first")
        return eid, bundle
    selected = active.get("evidence_id", bundle[key]["base_evidence_id"])
    return repository.evidence(db, scan_id, selected)


def run(command, settings, *, online=False, live=False, scan_id=None, evidence_id=None):
    """Pin the actual scan and evidence IDs across the stages of an all-in-one run."""
    require(command in {"scan", "fetch", "dry-run", "verify", "all"}, "unknown command")
    state = settings.check().state
    if command not in {"all", "scan"}:
        require((state / "catalog.sqlite").is_file(), "missing state, run scan first")
    output = {"mode": "dry-run"}
    with repository.catalog_db(state / "catalog.sqlite") as db:
        write(state / "verification.json", dict(ok=False, status="pending", command=command))
        if command == "verify":
            return verify(db, settings, live=live)
        if command in {"all", "scan"}:
            index = inventory.capture(
                db,
                settings.source,
                settings.archive,
                baseline_scan=settings.baseline_scan or None,
                pending=_pending(db, settings.baseline_scan),
            )
            index = inventory.load(db, index["scan_id"])
        else:
            if command == "dry-run" and evidence_id:
                linked_scan = repository.scan_for_evidence(db, evidence_id)
                require(
                    scan_id is None or scan_id == linked_scan, "evidence belongs to a different scan"
                )
                scan_id = linked_scan
            index = inventory.load(db, scan_id)
            if settings.root:
                require(
                    index["root"] == settings.source.root, "configured root differs from selected scan"
                )
        if command == "dry-run":
            eid, bundle = _preview_evidence(db, state, index["scan_id"], evidence_id)
        write(state / "index.json", index)
        output.update(
            scan_id=index["scan_id"], entries=len(index["rows"]), missing=len(index["missing"])
        )
        if command == "scan":
            return output
        if command in {"all", "fetch"}:
            prior, inherited, hints, holds = _baseline_context(db, index)
            acquired, stats = collect(index, settings, online, prior=prior, inherited=inherited)
            if hints:
                acquired["review_hints"] = hints
            if holds:
                acquired["policy_holds"] = holds
            evidence_id = repository.freeze(db, acquired)
            output["cache"] = stats
            eid, bundle = repository.evidence(db, index["scan_id"], evidence_id)
        output.update(
            evidence_id=eid, unavailable=sum(q["error"] is not None for q in bundle["queries"])
        )
        write(state / "evidence.json", bundle)
        write(state / "streams.json", bundle["streams"])
        if command == "fetch":
            return output
        result = calculate(index, bundle)
        repository.save_plan(db, result.plan)
        export(state, result, full=True)
        output.update(
            plan_id=result.plan["plan_id"], stats=result.plan["stats"], report=str(state / "review.html")
        )
        if command == "all":
            output["verification"] = verify(db, settings, live=True)
        return output
