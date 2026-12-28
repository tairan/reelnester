"""Measure M3–M6 on disposable, offline arrival groups and optional second-device targets."""

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from typing import NamedTuple
from unittest.mock import patch

from reelnester import arrivals
from reelnester.config import configure
from reelnester.io import write
from reelnester.providers import cache_name
from reelnester.tree import require

ROOT = Path(__file__).resolve().parents[1]
GROUP = "Copper.Harbor.2020"
MOVIE = "Copper Harbor (2020)"
FILES = {f"{GROUP}/{GROUP}{suffix}": f"Movies/{MOVIE}/{MOVIE}{suffix}" for suffix in (".mkv", ".en.srt")}
MARKER = GROUP + "/.ready.json"
FAULTS = {"copy-open": "copy", "published": "move", "first-removed": "move"}
INTERRUPTED = 86


def prepare(base, target, strategy):
    root = base / "intake"
    (root / GROUP).mkdir(parents=True)
    sizes = {}
    for name in FILES:
        data = b"synthetic frame" * 8192 if name.endswith(".mkv") else b"synthetic captions"
        (root / name).write_bytes(data)
        sizes[Path(name).name] = len(data)
    write(root / MARKER, {"files": sizes})

    movie = dict(name="Copper Harbor", original="Copper Harbor", id=501, kind="movie", year="2020")
    detail = dict(movie, aliases=["Copper Harbor"], en="Copper Harbor", imdb="", seasons={}, runtime=95)
    for key, value in (
        (("search", "movie", "Copper Harbor", "2020", 1), dict(pages=1, items=[movie])),
        (("detail", "movie", 501), detail),
    ):
        write(base / "state/cache" / cache_name(key), dict(key=key, value=value))
    config, policy = base / "config.toml", base / "policy.toml"
    config.write_text('root="intake"\nstate="state"\n')
    policy.write_text(
        f'target={json.dumps(str(target), ensure_ascii=False)}\nstrategy="{strategy}"\n'
        f"seeding={json.dumps(strategy != 'move')}\nenabled=true\nstable_seconds=1\n",
        encoding="utf-8",
    )
    return configure(config), policy


class Node(NamedTuple):
    identity: tuple
    digest: str | None
    links: int
    mtime: int
    ctime: int


def snapshot(root):
    nodes = {}
    for path in root.rglob("*"):
        require(not path.is_symlink() and (path.is_dir() or path.is_file()), "unexpected node")
        st = path.stat()
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        nodes[str(path.relative_to(root))] = Node(
            (st.st_dev, st.st_ino), digest, st.st_nlink, st.st_mtime_ns, st.st_ctime_ns
        )
    return nodes


def crash(fault, *args):
    """Run only in the disposable child. Exit after the real SQLite checkpoint commits."""
    from reelnester.cli import main

    save = arrivals._save

    def checkpoint(db, job):
        save(db, job)
        items = job["items"]
        if (
            (fault == "copy-open" and any("output" in i and not i.get("published") for i in items))
            or (fault == "published" and all(i.get("published") for i in items))
            or (fault == "first-removed" and sum(bool(i.get("removed")) for i in items) == 1)
        ):
            os._exit(INTERRUPTED)

    with patch.object(arrivals, "_save", checkpoint):
        main(list(args))


def trigger(base, fault=None):
    cmd = [sys.executable, "-B"]
    if fault:
        code = "import sys; from tests.arrivals_acceptance import crash; crash(*sys.argv[1:])"
        cmd.extend(["-c", code, fault])
    else:
        cmd.extend(["-m", "reelnester"])
    cmd.extend(["arrivals", "--config", base / "config.toml", "--policy", base / "policy.toml", "--run"])
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, timeout=30)
    require(result.returncode == (INTERRUPTED if fault else 0), "unexpected child exit")
    if not fault:
        return json.loads(result.stdout)


def check_crash(fault, before, source, library):
    remaining = set(FILES) & source.keys()
    require(len(remaining) == len(FILES) - int(fault == "first-removed"), "wrong removal point")
    for name in remaining:
        require(
            source[name].identity == before[name].identity
            and source[name].digest == before[name].digest,
            "original changed",
        )
    if fault == "copy-open":
        (partial,) = [node for node in library.values() if node.digest is not None]
        require(partial.digest == hashlib.sha256(b"").hexdigest(), "missing incomplete copy")
    else:
        for name, dst in FILES.items():
            require(library[dst].digest == before[name].digest, "unverified release")


def lost(before, source, library, move, link):
    """Count each original once. Across devices a move necessarily changes inode."""
    missing = set()
    for name, dst in FILES.items():
        final = library.get(dst) if move else source.get(name)
        if (
            final is None
            or final.digest != before[name].digest
            or ((not move or link) and final.identity != before[name].identity)
        ):
            missing.add(name)
    return missing


def verify(before, source, library, move, link, result):
    require(result["ok"] and result["counts"] == {"done": 1}, "missing completion")
    (group,) = result["groups"]
    items = group["items"]
    require(len(items) == len(FILES) and {i["src"]: i["dst"] for i in items} == FILES, "wrong plan")
    method = "hardlink" if link else "copy"
    require(all(i["method"] == method for i in items), "wrong method")
    require(source.keys() == ({GROUP, MARKER} if move else before.keys()), "source layout")
    require(source[MARKER] == before[MARKER], "changed marker")
    require(library.keys() == {"Movies", "Movies/" + MOVIE, *FILES.values()}, "target layout")
    for item in items:
        name, output = item["src"], library[item["dst"]]
        require(output.digest == before[name].digest == item["sha256"], "wrong content")
        require(list(output.identity) == item["output"], "wrong receipt")
        require((output.identity == before[name].identity) == link, "wrong physical method")
        require(output.links == 1 + int(link and not move), "unexpected link count")
    return method


def exercise(row, base, target, control):
    case, strategy = row["case"], row["strategy"]
    settings, policy = prepare(base, target, strategy)
    root = Path(settings.root)
    cross = target.stat().st_dev != root.stat().st_dev
    require(cross == row["cross_device"], "unexpected volume")
    move = strategy == "move"
    link = not cross and strategy != "copy"
    before = snapshot(root)

    def call(**kw):
        return arrivals.command(settings, policy, **kw)

    row["stage"] = "preview"
    # Backdate the first observation only. All subprocesses run on the real clock.
    with patch("reelnester.arrivals.time.time_ns", return_value=time.time_ns() - 2_000_000_000):
        require(call()["counts"] == {"waiting": 1}, "missing stability hold")
    require(call()["counts"] == {"ready": 1}, "not ready")
    require(snapshot(root) == before and not snapshot(target), "preview changed media")

    if case == "occupied":
        row["stage"] = "collision"
        dst = next(iter(FILES.values()))
        reserved = target / dst
        reserved.parent.mkdir(parents=True)
        reserved.write_bytes(b"occupied")
        original = snapshot(target)
        try:
            result = call(run=True)
        finally:
            source, library = snapshot(root), snapshot(target)
            row["M3"] = len(lost(before, source, library, False, False))
            row["M4"] = int(original[dst] != library.get(dst))
        require(result["counts"] == {"review": 1} and not call(status=True)["jobs"], "unsafe plan")
        require(source == before and library == original, "collision changed files")
        return

    if case in FAULTS:
        row["stage"] = "interrupt"
        trigger(base, case)
        check_crash(case, before, snapshot(root), snapshot(target))
        row["injected"] = True
        if control is not None:
            row["M6"] = 0  # A failed recovery is measured once the crash is confirmed.
    row["stage"] = "transfer"
    if case == "auto":
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(trigger, (base, base)))
        row["triggers"] = len(results)
        (result,) = [r for r in results if r["counts"] == {"done": 1}]
        (other,) = [r for r in results if r is not result]
        require(other["busy"] or other["counts"] == {"completed": 1}, "duplicate trigger")
        row["second_trigger"] = "busy" if other["busy"] else "completed"
    else:
        result = call(run=True)

    row["stage"] = "verify"
    source, library = snapshot(root), snapshot(target)
    missing = lost(before, source, library, move, link)
    row["M3"] = len(missing)
    row["method"] = verify(before, source, library, move, link, result)
    (job,) = call(status=True)["jobs"]
    require(job["phase"] == "done" and job["id"] == result["groups"][0]["id"], "wrong job")
    # Ignore fixture-specific inodes and times only after checking identities within each run.
    layout = [{p: (n.digest, n.links) for p, n in tree.items()} for tree in (source, library)]
    if case in FAULTS and control is not None:
        row["M6"] = int(not missing and layout == control)

    row["stage"] = "repeat"
    repeat = call(run=True)
    again = snapshot(root), snapshot(target)
    missing.update(lost(before, *again, move, link))
    if move:
        missing.update(
            name
            for name, dst in FILES.items()
            if dst in again[1] and again[1][dst].identity != library[dst].identity
        )
    row["M3"] = len(missing)
    row["M5"] = sum(
        path not in prior or node.identity != prior[path].identity
        for prior, after in zip((source, library), again, strict=True)
        for path, node in after.items()
    )
    require(repeat["counts"] == {"completed": 1} and call(status=True)["jobs"] == [job], "repeat job")
    require(again == (source, library) and not missing, "unexpected change")
    return layout


def evaluate(target_temp=None):
    scenarios = {}
    volumes = {"same": None}
    if target_temp is not None:
        try:
            if not target_temp.is_dir() or target_temp.stat().st_dev == Path(gettempdir()).stat().st_dev:
                return dict(
                    ok=False, stage="target-temp", error="second device required", cross_device=False
                )
        except OSError as exc:
            return dict(ok=False, stage="target-temp", error=type(exc).__name__, cross_device=False)
        volumes["cross"] = target_temp
    for volume, parent in volumes.items():
        controls = {}
        for case in ("hardlink", "copy", "move", "auto", "occupied", *FAULTS):
            if parent is not None and case == "hardlink":
                continue
            strategy = FAULTS.get(case, "copy" if case == "occupied" else case)
            row = scenarios[f"{volume}-{case}"] = dict(
                case=case, strategy=strategy, cross_device=parent is not None, stage="prepare"
            )
            try:
                with TemporaryDirectory() as home, TemporaryDirectory(dir=parent) as dest:
                    controls[case] = exercise(
                        row, Path(home).resolve(), Path(dest).resolve(), controls.get(strategy)
                    )
                del row["stage"]
            except Exception as exc:
                row["error"] = type(exc).__name__
    report = dict(
        schema=1,
        platform=platform.system(),
        python=platform.python_version(),
        clock="first observation backdated",
        cross_device=target_temp is not None,
        scenarios=scenarios,
    )
    report["ok"] = all("error" not in row for row in scenarios.values())
    for key in ("M3", "M4", "M5", "M6"):
        cases = [
            name
            for name, row in scenarios.items()
            if key == "M3"
            or (key == "M4" and row["case"] == "occupied")
            or (key == "M5" and row["case"] != "occupied")
            or (key == "M6" and row["case"] in FAULTS)
        ]
        measured = {name: scenarios[name][key] for name in cases if key in scenarios[name]}
        failures = [name for name, value in measured.items() if value != int(key == "M6")]
        untested = [name for name in cases if name not in measured]
        report[key] = dict(
            numerator=sum(measured.values()) if measured else None,
            denominator=len(cases)
            if key == "M6"
            else len(measured) * (len(FILES) if key == "M3" else 1),
            failures=failures,
            untested=untested,
        )
        if failures or untested:
            report["ok"] = False
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new report directory")
    parser.add_argument("--target-temp", type=Path, help="also exercise a second local volume")
    args = parser.parse_args(argv)
    try:
        args.out.mkdir(parents=True, mode=0o700)
        report = evaluate(args.target_temp)
        write(args.out / "report.json", report)
    except OSError as exc:
        report = dict(ok=False, stage="report", error=type(exc).__name__)
    print(json.dumps(report, allow_nan=False))
    return int(not report["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
