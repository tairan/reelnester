"""Bind an explicit execution to a verified preview and audit the resulting library."""

import inspect
import json
import re
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

from . import inventory, pipeline, repository, worker
from .io import check_database, read, write
from .research import active_corrections
from .signals import extract
from .tree import digest, require

ACTIONS = ("preflight", "apply", "status", "resume", "rollback")


def _dispatch(source, action, **params):
    """Use the same worker and per-library journal locally and remotely."""
    suffix = ".local/state/reelnester/" + digest(source.root)[:24]
    if not source.host:
        return worker.execute(Path(source.root), Path.home().resolve() / suffix, action, **params)
    # The shell command is fixed. Only paths, identities and operations go to the host.
    request = json.dumps([source.root, suffix, action, params])
    script = (
        inspect.getsource(worker)
        + f"""
root, suffix, action, params = json.loads({request!r})
try:
    result = execute(Path(root), Path.home().resolve() / suffix, action, **params)
    print(json.dumps(dict(result=result)))
except (OSError, ValueError, sqlite3.Error) as error:
    print(json.dumps(dict(error=str(error))))
"""
    )
    result = subprocess.run(
        [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=12",
            "--",
            source.host,
            "python3 -B -",
        ],
        input=script.encode(),
        capture_output=True,
        timeout=3600,
    )
    require(not result.returncode, "SSH worker interrupted, check status before continuing")
    reply = json.loads(result.stdout)
    if "error" in reply:
        raise ValueError(reply["error"])
    return reply["result"]


def manifest(index, plan, device):
    batch = dict(
        schema=1,
        root=index["root"],
        root_inode=index["root_inode"],
        device=device,
        scan_id=index["scan_id"],
        plan_id=plan["plan_id"],
        rows={p: list(inventory.identity(r)) for p, r in index["rows"].items()},
        dirs=plan["create_dirs"],
        moves={p: e["target"] for p, e in plan["entries"].items() if e["target"] != p},
    )
    # Existing preflight pins and recovery journals omit empty extensions.
    if plan.get("disc_dirs"):
        batch["disc_dirs"] = plan["disc_dirs"]
    return batch


def _prepare(db, settings):
    write(settings.state / "verification.json", dict(ok=False, status="pending", command="preflight"))
    report = pipeline.verify(db, settings, live=True)
    require(report["ok"], "live verification failed, review the changes and regenerate the preview")
    require(
        not report["unavailable"] and not report["projected_unavailable"],
        "metadata unavailable, refresh the cache before applying",
    )
    plan = repository.load_plan(db, report["plan_id"])
    index = inventory.load(db, plan["scan_id"])
    _, bundle = repository.evidence(db, index["scan_id"], plan["evidence_id"])
    check_inputs(db, settings, index, plan, bundle)
    return manifest(index, plan, report["live"]["device"])


def check_inputs(db, settings, index, plan, bundle, *, reviewing=False):
    """Review and execution must agree on what the preview was built from."""
    inventory.verified_archive(index, settings.archive)
    require(
        not settings.baseline_scan or settings.baseline_scan == index["baseline_run"],
        "configured baseline differs from preview",
    )
    _, inherited = pipeline.baseline_inputs(db, index)
    aliases, corrections = pipeline.references(settings, index["rows"], inherited)
    orders = pipeline.release_orders(settings)
    require(orders == bundle["facts"].get("orders", []), "release orders changed, regenerate preview")
    signals = extract(index["rows"], bundle["streams"], orders=orders)
    if reviewing or {"batch_review", "policy", "feedback"} & bundle.keys():
        # Interactive decisions use one persistent configuration across review and preflight.
        if not settings.archive:
            require(settings.baseline_scan == index["baseline_run"], "review baseline changed")
        require(
            settings.compare_content == ("content" in bundle)
            and settings.web == bundle["web"]
            and pipeline.probe_policy(settings) == bundle.get("probe_policy")
            and (not bundle["streams"] or "probe_policy" in bundle),
            "review evidence policy changed",
        )
    require(
        aliases == bundle["aliases"]
        and active_corrections(signals, corrections, index["rows"]) == bundle["facts"]["corrections"]
        and (
            "feedback" not in bundle
            or corrections
            == bundle["facts"]["corrections"] | bundle["feedback"].get("inactive_corrections", {})
        )
        and not any(
            ref.get("hold") and plan["entries"][p]["status"] in {"move", "duplicate"}
            for p, ref in corrections.items()
        ),
        "aliases or corrections changed, regenerate preview",
    )
    require(settings.naming == bundle.get("naming", ""), "naming preset changed, regenerate preview")
    require(settings.best_version == ("quality" in bundle), "version policy changed, regenerate preview")
    require(
        settings.check_subtitles == ("subtitles" in bundle),
        "subtitle policy changed, regenerate preview",
    )
    return corrections


def reviewed_preview(settings):
    """Read a current, reproducible preview without publishing or creating SQLite files."""
    folder = settings.state
    database = folder / "catalog.sqlite"
    check_database(database, "catalog")
    require(database.is_file() and (folder / "plan.json").is_file(), "missing preview, run all first")
    for suffix in ("-journal", "-wal"):
        side = database.with_name(database.name + suffix)
        require(not side.exists() or not side.stat().st_size, "catalog busy")
    uri = database.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        index, plan, bundle = pipeline.published(db, folder)
        require(index["root"] == settings.source.root, "different library")
        check_inputs(db, settings, index, plan, bundle, reviewing=True)
        report = pipeline.verify(db, settings, live=True, publish=False)
        require(report["ok"] and report["plan_id"] == plan["plan_id"], "stale plan")
        return index, plan, bundle


def _confirm_tree(before, after, plan, result):
    """Prove path coverage and identities, including stationary files and metadata."""
    require(
        before["root_inode"] == after["root_inode"] and before["root"] == after["root"],
        "execution root changed",
    )
    applied = result["state"] == "applied"
    created = result["created"] if applied else {}
    if applied:
        require(set(plan["create_dirs"]) == created.keys(), "unexpected created directories")
    rows = after["rows"]
    require(len(rows) == len(before["rows"]) + len(created), "unexpected inventory size")
    for path, inode in created.items():
        require(
            path in rows and inventory.identity(rows[path]) == ("dir", inode),
            f"unexpected directory: {path}",
        )
    for src, item in before["rows"].items():
        path = plan["entries"][src]["target"] if applied else src
        require(
            path in rows
            and inventory.identity(rows[path]) == inventory.identity(item)
            and rows[path].get("nfo") == item.get("nfo"),
            f"file verification failed: {path}",
        )


def _receipt(db, settings, result):
    """Do not depend on mutable preview exports for recovery or postflight."""
    source = inventory.Source(settings.source.root, settings.host)
    plan = repository.load_plan(db, result["plan_id"])
    before = inventory.load(db, result["scan_id"])
    after = inventory.observe(db, source)
    _confirm_tree(before, after, plan, result)
    live = inventory.verify(after, source)
    require(live["ok"], "library changed during postflight")
    batch = manifest(before, plan, live["device"])
    require(digest(batch) == result["fingerprint"], "journal does not match the local catalog")
    require(len(batch["moves"]) + len(batch["dirs"]) == result["operations"], "wrong operation count")
    directory = settings.state / "execution" / result["run_id"]
    require(not directory.is_symlink(), "unsafe execution receipt directory")
    if result["state"] == "applied":
        # Directory timestamps can change without invalidating the verified tree.
        # An idempotent resume must preserve the original, explicitly selected ID.
        original = repository.verified_baseline(db, result["run_id"])
        if original:
            _confirm_tree(before, original, plan, result)
            after = original
    receipt = dict(
        result,
        ok=True,
        verified_paths=len(after["rows"]),
        verified_files=sum(r["kind"] == "file" for r in after["rows"].values()),
        moved_files=len(batch["moves"]),
        post_scan=after["scan_id"],
    )
    if result["state"] == "applied":
        _, bundle = repository.evidence(db, plan["scan_id"], plan["evidence_id"])
        held = pipeline.held_corrections(plan, bundle)
        repository.record_baseline(db, after, plan["plan_id"], result["run_id"])
        _archive(directory / "index.json", after)
        _archive(directory / "corrections.json", held)
        receipt["baseline_scan"] = after["scan_id"]
        _archive(directory / "receipt.json", receipt)
    else:
        write(directory / "rollback.json", receipt)
    return receipt


def _archive(path, record):
    if path.exists():
        require(not path.is_symlink() and read(path) == record, "archived execution record changed")
    else:
        write(path, record)


def run(action, settings, *, fingerprint=None, run_id=None):
    """Only apply accepts a preview. Recovery always follows the target journal."""
    require(action in ACTIONS, "unknown execution command")
    folder = settings.check().state
    source = settings.source
    if run_id is not None:
        require(re.fullmatch("[0-9a-f]{32}", run_id), "invalid run ID")
    if action == "status":
        return _dispatch(source, action, run_id=run_id)
    db_path = folder / "catalog.sqlite"
    require(db_path.is_file(), "missing local catalog, check the state directory")
    if action in {"preflight", "apply"}:
        proof = folder / "preflight.json"
        if action == "apply":
            require(proof.is_file(), "run preflight before applying")
            require(fingerprint and read(proof)["fingerprint"] == fingerprint, "wrong fingerprint")
        with repository.catalog_db(db_path) as db:
            batch = _prepare(db, settings)
        if action == "preflight":
            result = _dispatch(source, action, manifest=batch)
            require(result["fingerprint"] == digest(batch), "execution worker disagrees with manifest")
            result.update(plan_id=batch["plan_id"], scan_id=batch["scan_id"])
            write(proof, result)
            return result
        require(fingerprint == digest(batch), "preflight fingerprint changed")
        require(batch["moves"], "nothing to apply")
        params = dict(manifest=batch, fingerprint=fingerprint)
        expected = batch
    else:
        require(run_id, "run ID required")
        current = _dispatch(source, "status", run_id=run_id)
        with repository.catalog_db(db_path) as db:
            plan = repository.load_plan(db, current["plan_id"])
            original = inventory.load(db, current["scan_id"])
            require(
                original["root"] == source.root and original["scan_id"] == plan["scan_id"],
                "execution not found in this catalog",
            )
            device = current["device"]
            require(
                digest(manifest(original, plan, device)) == current["fingerprint"],
                "execution fingerprint differs from local catalog",
            )
            if "archive_sha256" not in original:
                require(
                    original["baseline_fingerprint"]
                    == digest([source.host, source.root, device, original["root_inode"]]),
                    "execution source changed",
                )
            repository.evidence(db, plan["scan_id"], plan["evidence_id"])
        params = dict(run_id=run_id)
        expected = current
        fingerprint = current["fingerprint"]

    write(
        folder / "execution.json",
        dict(
            ok=False,
            action=action,
            state="pending",
            run_id=run_id,
            fingerprint=fingerprint,
            plan_id=expected["plan_id"],
        ),
    )
    result = _dispatch(source, action, **params)
    reverse = action == "rollback"
    require(
        re.fullmatch("[0-9a-f]{32}", result["run_id"])
        and (run_id is None or result["run_id"] == run_id)
        and result["fingerprint"] == fingerprint
        and result["plan_id"] == expected["plan_id"]
        and result["scan_id"] == expected["scan_id"]
        and result["state"] == ("rolled_back" if reverse else "applied")
        and result["position"] == (0 if reverse else result["operations"])
        and not result["cleanup_pending"],
        "unexpected execution result, inspect status",
    )

    # Keep the journal outcome visible even if an independent audit fails.
    write(folder / "execution.json", dict(result, ok=False))
    with repository.catalog_db(db_path) as db:
        if result["state"] == "rolled_back":
            repository.retire_baseline(db, result["run_id"])
        receipt = _receipt(db, settings, result)
    write(folder / "execution.json", receipt)
    return receipt
