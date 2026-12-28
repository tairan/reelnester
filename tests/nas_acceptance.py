"""Opt-in acceptance against an isolated OpenSSH server, never an existing library."""

import argparse
import base64
import hashlib
import os
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from reelnester import demo, execution, pipeline, repository
from reelnester.io import read, write
from reelnester.tree import require
from tests.benchmark_safety import _terminal
from tests.media_samples import render_versions
from tests.nas_faults import disconnected, interrupted, undo_interrupted
from tests.nas_rejections import reject_unsafe
from tests.nas_server import HOST, ROOT, server

STEM = "_Incoming/Night.Ferry.S01E01"
# Both releases and their sidecars need distinguishing tokens. The labels
# identify the release, while the choice of primary uses measured streams.
PRIMARY = STEM + ".1080p.mkv"
ALTERNATE = STEM + ".720p.mkv"
TARGET = "TV Shows/Night Ferry (2019)/Season 01/Night Ferry (2019) - S01E01"
EXPECTED = {
    PRIMARY: ("move", TARGET),
    ALTERNATE: ("duplicate", f"_Review/Duplicates/{TARGET} [copy-c938319723]"),
}
CAPTIONS = {STEM + ".1080p.en.srt": PRIMARY, STEM + ".720p.en.srt": ALTERNATE}


def _seed(nas, probe):
    (probe / "_Incoming").mkdir(parents=True)
    render_versions(probe, PRIMARY, ALTERNATE)
    for name, video in CAPTIONS.items():
        (probe / name).write_text(f"1\n00:00:01,000 --> 00:00:02,000\n{video}\n")
    samples = {name: probe / name for name in (PRIMARY, ALTERNATE, *CAPTIONS)}
    platform = nas.remote(
        """
        import base64, platform
        def fs(path):
            return next(line.split(" - ")[1].split()[0] for line in
                        Path("/proc/self/mountinfo").read_text().splitlines()
                        if line.split()[4] == str(path))
        caps = next(line.split()[1] for line in Path("/proc/self/status").read_text().splitlines()
                    if line.startswith("CapEff:"))
        if (os.geteuid() == 0 or int(caps,16) or Path.home().stat().st_mode & 0o077
                or not root.parent.is_mount() or root.stat().st_dev != root.parent.stat().st_dev
                or root.stat().st_dev == (root.parent / "other").stat().st_dev or any(root.iterdir())):
            raise ValueError("expected unprivileged account and fresh dedicated storage")
        for name, (data, stamp) in samples.items():
            p = root / name
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(base64.b64decode(data))
            os.utime(p, ns=(stamp, stamp))
        (root / ".anchor").hardlink_to(root / primary)
        print(json.dumps(dict(system=platform.system(), python=platform.python_version(),
                              storage=fs(root.parent), secondary=fs(root.parent/"other"))))
        """,
        primary=PRIMARY,
        samples={
            n: [base64.b64encode(p.read_bytes()).decode(), p.stat().st_mtime_ns]
            for n, p in samples.items()
        },
    )
    before = nas.snapshot()
    require(len(before) == 6 and before[PRIMARY] == before[".anchor"], "invalid hardlink fixture")
    for name, path in samples.items():
        require(before[name][4] == hashlib.sha256(path.read_bytes()).hexdigest(), "copy mismatch")
    return platform, before


def _preview(state, probe):
    settings = replace(demo.prepare(state), root=ROOT, host=HOST, probe_root=probe, best_version=True)
    report = pipeline.run("all", settings, live=True)
    require(report["verification"]["ok"] and report["verification"]["replayed"], "preview failed")
    plan = read(state / "plan.json")
    entries = plan["entries"]
    require(list(plan["selections"]) == [PRIMARY], "wrong primary")
    require(read(state / "repeat/plan.json") == plan, "offline decision drift")
    for sub, video in CAPTIONS.items():
        status, target = EXPECTED[video]
        require(
            entries[video]["status"] == status
            and entries[video]["target"] == target + ".mkv"
            and entries[sub]["related"] == video
            and entries[sub]["target"] == target + ".en.srt",
            "unexpected video or companion decision",
        )
    proof = execution.run("preflight", settings)
    require(proof["files"] == 4 and proof["directories"] > 0, "unexpected plan size")
    return settings, plan, proof


def _audit(nas, settings, plan, before, receipt):
    require(_terminal(settings, receipt, "applied"), "incomplete application")
    expected = {plan["entries"][p]["target"]: row for p, row in before.items()}
    expected.update({p: ["dir", ino] for p, ino in receipt["created"].items()})
    after = nas.snapshot()
    require(after == expected, "path, directory or file mismatch")
    repeat = replace(settings, baseline_scan=receipt["baseline_scan"])
    report = pipeline.run("all", repeat, live=True)
    check = execution.run("preflight", repeat)
    require(
        report["verification"]["ok"] and not check["files"] and not check["directories"],
        "repeat changed the library",
    )
    require(nas.snapshot() == after, "repeat was not read-only")
    return {p: row if row[0] == "file" else ["dir"] for p, row in after.items()}


def _reverse(nas, settings, before, receipt, undone):
    run = receipt["run_id"]
    require(
        undone["run_id"] == run and _terminal(settings, undone, "rolled_back"), "incomplete reversal"
    )
    require(nas.snapshot() == before, "rollback differs from original")
    with repository.catalog_db(settings.state / "catalog.sqlite") as db:
        require(repository.verified_baseline(db, run) is None, "stale baseline")
    events = nas.events(run)
    count = receipt["operations"]
    require([p for p, s in events if s == "forward"] == list(range(count)), "unexpected forward order")
    require(
        [p for p, s in events if s == "reverse"] == list(range(count, 0, -1)), "unexpected undo order"
    )
    require(events[-1] == [0, "rolled_back"], "wrong final event")
    require(nas.remote('print(json.dumps(not any(root.parent.glob(".reelnester-*"))))'), "staging leak")
    return events


def _journal(nas, out):
    encoded = nas.remote("""
        import base64
        if journal.parent.stat().st_mode & 0o077 or journal.stat().st_mode & 0o077:
            raise ValueError("expected private worker journal")
        with sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True) as db:
            print(json.dumps(base64.b64encode(db.serialize()).decode()))
    """)
    target = out / "runs.sqlite"
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        file.write(base64.b64decode(encoded, validate=True))
    with closing(sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        require(db.execute("PRAGMA integrity_check").fetchone() == ("ok",), "invalid journal")
        return db.execute("SELECT count(*) FROM runs").fetchone()[0]


def run(out):
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    with tempfile.TemporaryDirectory() as tmp, server() as nas:
        folder = Path(tmp)
        probe = folder / "probe"
        platform, before = _seed(nas, probe)
        cases = {}
        batches = 0
        try:
            for name in ("control", "disconnect", "recovery", "rollback"):
                faults = []
                settings, plan, proof = _preview(folder / name, probe)
                if name == "control":
                    refused = reject_unsafe(nas, settings, proof)
                require(before == nas.snapshot(), "drift before apply")
                if name == "disconnect":
                    receipt = disconnected(nas, settings, proof, faults)
                elif name == "recovery":
                    receipt = interrupted(nas, settings, proof, faults)
                else:
                    receipt = execution.run("apply", settings, fingerprint=proof["fingerprint"])
                layout = _audit(nas, settings, plan, before, receipt)
                if name == "control":
                    reference = layout
                require(layout == reference, "recovered result differs from control")
                if name == "rollback":
                    undone = undo_interrupted(nas, settings, receipt["run_id"], faults)
                else:
                    undone = execution.run("rollback", settings, run_id=receipt["run_id"])
                events = _reverse(nas, settings, before, receipt, undone)
                cases[name] = dict(
                    moves=proof["files"],
                    directories=proof["directories"],
                    verified_paths=receipt["verified_paths"],
                    faults=faults,
                    events=events,
                )
                print(f"{name} OK · {len(events)} events", flush=True)
        finally:
            if nas.remote("print(json.dumps(journal.is_file()))"):
                batches = _journal(nas, out)
        require(batches == len(cases), "unexpected batch count")
        # Count only after the entire audit, including restored identities and lock contention.
        files = sum(row[0] == "file" for row in before.values())
        total = len(cases)
        require(
            {name: [f["exit"] for f in row["faults"]] for name, row in cases.items()}
            == {"control": [], "disconnect": [-9], "recovery": [81, 82], "rollback": [83]},
            "missing fault evidence",
        )
        require(len(refused) == 6 and "occupied-target" in refused, "incomplete refusal evidence")
        measurements = {
            "M3": [0, files * total],
            "M4": [0, 1],
            "M5": [0, total],
            "M6": [total - 1, total - 1],
            "M7": [total, total],
            "M8": [len(EXPECTED), len(EXPECTED)],
        }
        write(
            out / "report.json",
            dict(platform=platform, refused=refused, cases=cases, measurements=measurements),
        )
        print(measurements)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new private output directory")
    run(parser.parse_args().out)
