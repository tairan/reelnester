"""Offline M3–M7 measurements on independently created, disposable POSIX libraries."""

import os
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import demo, execution, pipeline, worker
from reelnester.io import read
from reelnester.tree import require

FAULTS = ("before-write", "after-write-before-journal", "during-recovery", "during-rollback")
CASES = ("control", *FAULTS, "occupied")
FILES_PER_CASE = 5
MATRIX = {"M3": CASES, "M4": ("occupied",), "M5": ("control",), "M6": FAULTS, "M7": CASES}


def _file(path):
    st = path.lstat()
    return st.st_dev, st.st_ino, path.read_bytes(), st.st_nlink, st.st_mtime_ns


def _tree(root):
    return {str(p.relative_to(root)): None if p.is_dir() else _file(p) for p in root.rglob("*")}


def _layout(tree):
    # Independent runs have different inodes and times. Compare those locally,
    # and compare every path, link count and byte string across runs.
    return {p: row[2:4] if row else None for p, row in tree.items()}


def _lost(files, actual, targets):
    # File safety counts each original path once, even if both apply and rollback fail.
    return {p for p, row in files.items() if (actual.get(targets.get(p, p)) or ())[:3] != row[:3]}


def _terminal(settings, receipt, state):
    status = execution.run("status", settings)
    return (
        receipt["ok"]
        and status["run_id"] == receipt["run_id"]
        and status["state"] == receipt["state"] == state
        and status["position"] == (status["operations"] if state == "applied" else 0)
        and not status["cleanup_pending"]
        and not status["staging"]
    )


class _Interrupted(Exception):
    pass


def _interrupt(settings, result, action, hook, state, position, **args):
    event = worker._event

    def before_commit(db, run, pos, phase, label=None):
        # A labelled cursor update follows publication and precedes its journal commit.
        if phase in {"running", "undoing"} and label:
            raise _Interrupted
        event(db, run, pos, phase, label)

    with patch.object(worker, hook, side_effect=before_commit if hook == "_event" else _Interrupted):
        try:
            execution.run(action, settings, **args)
        except _Interrupted:
            result["injections"] += 1
        else:
            raise ValueError("missing injection")
    status = execution.run("status", settings)
    require((status["state"], status["position"]) == (state, position), "unexpected interruption")
    return status["run_id"]


def _occupied(settings, result, fingerprint):
    publish = worker._publish
    path = before = None

    def occupy(root, m, tree, stage, label, dst, expected):
        nonlocal path, before
        path = root / dst
        with path.open("xb") as f:
            f.write(b"reserved")
        before = _file(path)
        publish(root, m, tree, stage, label, dst, expected)

    with patch.object(worker, "_publish", occupy):
        try:
            execution.run("apply", settings, fingerprint=fingerprint)
        except FileExistsError:
            result["refused"] = True
        finally:
            if before:
                result["M4"] = int(not path.is_file() or _file(path) != before)
    require(before and result.get("refused") and not result["M4"], "occupied target")
    path.rename(settings.state / "reserved")
    return execution.run("status", settings)["run_id"]


def _apply(settings, result, name, proof, moves, before):
    root = Path(settings.root)
    pin = proof["fingerprint"]
    cursor = proof["directories"]
    if name in {"control", "during-rollback"}:
        return execution.run("apply", settings, fingerprint=pin)
    if name == "before-write":
        run = _interrupt(settings, result, "apply", "_directory", "forward", 0, fingerprint=pin)
        require(_tree(root).keys() == before.keys(), "unexpected public write")
    else:
        source, target = moves[0]
        if name == "during-recovery":
            run = _interrupt(settings, result, "apply", "_publish", "forward", cursor, fingerprint=pin)
            require(not (root / source).exists() and not (root / target).exists(), "not isolated")
            _interrupt(settings, result, "resume", "_event", "forward", cursor, run_id=run)
        else:
            run = _interrupt(settings, result, "apply", "_event", "forward", cursor, fingerprint=pin)
        require(
            not (root / source).exists() and _file(root / target)[:3] == before[source][:3],
            "missing publication",
        )
    require(result["injections"] == (2 if name == "during-recovery" else 1), "injection count")
    result["M6"] = 0
    return execution.run("resume", settings, run_id=run)


def _repeat(settings, receipt, after):
    repeat = replace(settings, baseline_scan=receipt["baseline_scan"])
    report = pipeline.run("all", repeat)
    rerun = read(settings.state / "plan.json")
    moves = sum(p != e["target"] for p, e in rerun["entries"].items())
    extra = moves + len(rerun["create_dirs"])
    if extra:
        return extra
    require(report["verification"]["ok"] and _tree(Path(settings.root)) == after, "invalid rerun")
    check = execution.run("preflight", repeat)
    return check["files"] + check["directories"]


def _case(name, result, home, control):
    settings = demo.prepare(home / "preview")
    root = Path(settings.root)
    for path in root.rglob("*"):
        if path.is_file():
            path.write_bytes(path.name.encode())
    (root / ".anchor").hardlink_to(root / "_Incoming/Night.Ferry.S01E01.mkv")
    before = _tree(root)
    files = {p: row for p, row in before.items() if row}
    require(len(files) == FILES_PER_CASE, "changed fixture")
    require(pipeline.run("all", settings)["verification"]["ok"], "initial preview")
    proof = execution.run("preflight", settings)
    plan = read(settings.state / "plan.json")
    targets = {p: entry["target"] for p, entry in plan["entries"].items()}
    moves = sorted((p, dst) for p, dst in targets.items() if p != dst)
    require(len(moves) == proof["files"] == 4 and proof["directories"] > 0, "missing operations")
    lost = set()
    applied_layout = None
    if name == "occupied":
        run = _occupied(settings, result, proof["fingerprint"])
    else:
        receipt = _apply(settings, result, name, proof, moves, before)
        run = receipt["run_id"]
        after = _tree(root)
        lost.update(_lost(files, after, targets))
        result["M3"] = len(lost)
        expected = {targets[p]: row for p, row in before.items()}
        expected.update(dict.fromkeys(plan["create_dirs"]))
        if _terminal(settings, receipt, "applied") and after == expected:
            applied_layout = _layout(after)
        if name == "control":
            result["M5"] = _repeat(settings, receipt, after)
        elif name == "during-rollback":
            _interrupt(
                settings, result, "rollback", "_event", "reverse", receipt["operations"], run_id=run
            )
            source, target = moves[-1]
            require(
                result["injections"] == 1
                and _file(root / source)[:3] == before[source][:3]
                and not (root / target).exists(),
                "missing reversal",
            )
            result["M6"] = 0
        elif control:
            result["M6"] = int(applied_layout == control[0])
    result["M7"] = 0
    back = execution.run("rollback", settings, run_id=run)
    restored = _tree(root)
    lost.update(_lost(files, restored, {}))
    result["M3"] = len(lost)
    result["M7"] = int(_terminal(settings, back, "rolled_back") and restored == before)
    if name == "during-rollback" and control:
        result["M6"] = int(result["M7"] and (applied_layout, _layout(restored)) == control)
    if name == "control" and applied_layout:
        return applied_layout, _layout(restored) if result["M7"] else None


def evaluate():
    """Keep the declared denominators fixed, including any unavailable scenarios."""
    scenarios = {}
    control = None
    for name in CASES:
        result = scenarios[name] = {"injections": 0}
        try:
            with (
                TemporaryDirectory() as home,
                patch.dict(os.environ, HOME=home),
                patch("reelnester.providers.Store._json", side_effect=AssertionError),
            ):
                reference = _case(name, result, Path(home), control)
                if name == "control":
                    control = reference
        except Exception:
            # Never return paths or error messages. Missing evidence blocks release.
            result["error"] = True
            if result.get("M7"):
                del result["M7"]
        if not control:
            result.pop("M6", None)
    report = {"scenarios": scenarios}
    for key, cases in MATRIX.items():
        measured = {name: scenarios[name][key] for name in cases if key in scenarios[name]}
        expected = int(key in {"M6", "M7"})
        report[key] = dict(
            numerator=sum(measured.values()) if measured else None,
            denominator=len(cases) * (FILES_PER_CASE if key == "M3" else 1),
            failures=[name for name, value in measured.items() if value != expected],
            untested=[name for name in cases if name not in measured],
        )
    return report
