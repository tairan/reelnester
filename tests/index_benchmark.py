"""Measure the real index CLI on disposable POSIX trees under TMPDIR."""

import argparse
import json
import os
import platform
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import closing
from itertools import zip_longest
from pathlib import Path

from reelnester.io import write

ROOT = Path(__file__).resolve().parents[1]
ROWS = "SELECT path, kind, inode, size, mtime, ctime, system, nfo FROM nodes ORDER BY path"
CHANGES = "SELECT path, change, old_path FROM changes ORDER BY path"
EMPTY = dict(new=0, moved=0, modified=0, missing=0)
NFO = b"<movie><title>Sample</title></movie>"


def groups(nodes):
    for i in range(nodes // 1000):
        yield f"g{i:09d}"


def generate(root, nodes):
    """Each group adds ten structural entries and 990 leaf files, with 100 NFOs in total."""
    root.mkdir()
    for name in groups(nodes):
        folder = root / name
        season = folder / "Season"
        season.mkdir(parents=True)
        (root / f"{name}.nfo").write_bytes(NFO)
        (folder / "empty").mkdir()
        (folder / ".hidden").touch()
        (folder / "alias").hardlink_to(folder / ".hidden")
        (folder / "._info").touch()
        (folder / "trailer.mkv").touch()
        (folder / "gone.srt").touch()
        (folder / "link").symlink_to("Season")
        for i in range(990):
            if i % 10 == 0:
                (season / f"{i}.nfo").write_bytes(NFO)
            else:
                (season / f"{i}.mkv").touch()
    for i in range(nodes % 1000):
        (root / f"extra{i}.mkv").touch()


def inject(root, nodes):
    for name in groups(nodes):
        folder = root / name
        (root / f"{name}.nfo").write_bytes(b"<movie><title>Changed</title></movie>")
        (folder / "new.mkv").write_bytes(b"added")
        (folder / "trailer.mkv").rename(folder / "Season" / "renamed.mkv")
        (folder / "gone.srt").unlink()


def labels(nodes):
    """Independent expected changes in SQLite's binary path order."""
    for name in groups(nodes):
        yield f"{name}.nfo", "modified", None
        yield f"{name}/Season/renamed.mkv", "moved", f"{name}/trailer.mkv"
        yield f"{name}/gone.srt", "missing", None
        yield f"{name}/new.mkv", "new", None


def equal_rows(left, right, expected):
    count = 0
    for a, b in zip_longest(left, right):
        if a != b:
            return False
        count += 1
    return count == expected


def database(base, state):
    path = base / state / "index" / "library.sqlite"
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))


def measure(base, *, rebuild=False):
    state = "fresh" if rebuild else "state"
    config = base / "config.toml"
    config.write_text(f'root = "library"\nstate = "{state}"\n', encoding="utf-8")
    args = [sys.executable, "-B", "-m", "reelnester", "index", "--config", str(config)]
    if rebuild:
        args.append("--rebuild")
    with tempfile.TemporaryFile() as output:
        start = time.perf_counter()
        with subprocess.Popen(args, cwd=ROOT, stdout=output, stderr=subprocess.DEVNULL) as process:
            # wait4 measures this child alone. RUSAGE_CHILDREN retains earlier peaks.
            _, status, usage = os.wait4(process.pid, 0)
            process.returncode = os.waitstatus_to_exitcode(status)
        elapsed = time.perf_counter() - start
        if process.returncode:
            raise RuntimeError("index failed")
        output.seek(0)
        result = json.load(output)
    if result["ok"] is not True:
        raise RuntimeError("index failed")
    hits, eligible = result["cache"]["hits"], result["cache"]["eligible"]
    return dict(
        wall_seconds=round(elapsed, 6),
        peak_rss_bytes=usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024),
        nodes=result["nodes"],
        changes=result["changes"],
        cache=dict(hits=hits, eligible=eligible, rate=hits / eligible if eligible else None),
        tree_id=result["tree_id"],
        batch=result["batch"],
    )


def run(nodes):
    result = dict(nodes=nodes, ok=False, stage="generate")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "library"
            generate(root, nodes)
            result["stage"] = "first"
            first = result["first"] = measure(base)
            result["stage"] = "inject"
            inject(root, nodes)
            expected = result["injected"] = dict(Counter(change for _, change, _ in labels(nodes)))
            result["stage"] = "incremental"
            delta = result["incremental"] = measure(base)
            result["stage"] = "rebuild"
            fresh = result["rebuild"] = measure(base, rebuild=True)
            # Compare before the repeat can repair a faulty incremental snapshot.
            result["stage"] = "compare"
            with database(base, "state") as live, database(base, "fresh") as rebuilt:
                result["changes_equal"] = (
                    equal_rows(live.execute(CHANGES), labels(nodes), sum(expected.values()))
                    and delta["changes"] == expected
                )
                result["rows_equal"] = equal_rows(live.execute(ROWS), rebuilt.execute(ROWS), nodes)
            result["stage"] = "repeat"
            repeat = result["repeat"] = measure(base)
            result["tree_id_equal"] = delta["tree_id"] == fresh["tree_id"] == repeat["tree_id"]
            result["stage"] = "verify"
            groups_count = nodes // 1000
            stages = (first, delta, fresh, repeat)
            result["ok"] = (
                result["changes_equal"]
                and result["rows_equal"]
                and result["tree_id_equal"]
                and first["tree_id"] != delta["tree_id"]
                and first["changes"] == fresh["changes"] == dict(EMPTY, new=nodes)
                and repeat["changes"] == EMPTY
                and first["batch"] < delta["batch"] == repeat["batch"]
                and all(s["nodes"] == nodes and s["peak_rss_bytes"] > 0 for s in stages)
                and all(s["cache"]["eligible"] == groups_count * 100 for s in stages)
                and first["cache"]["hits"] == fresh["cache"]["hits"] == 0
                and delta["cache"]["hits"] == groups_count * 99
                and repeat["cache"]["hits"] == groups_count * 100
            )
        if result["ok"]:
            del result["stage"]
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, RuntimeError) as exc:
        result.update(ok=False, error=type(exc).__name__)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("build/index-bench"))
    parser.add_argument("--nodes", type=int, nargs="+", default=[100_000, 1_000_000])
    args = parser.parse_args(argv)
    if min(args.nodes) < 1000:
        parser.error("each tier needs at least 1000 nodes")
    if sys.platform not in ("darwin", "linux"):
        parser.error("peak RSS measurement requires macOS or Linux")
    runs = [run(size) for size in args.nodes]
    report = dict(
        schema=1,
        platform=platform.system(),
        machine=platform.machine(),
        python=platform.python_version(),
        sqlite=sqlite3.sqlite_version,
        runs=runs,
        ok=all(item["ok"] for item in runs),
    )
    try:
        write(args.out / "results.json", report)
    except OSError as exc:
        report.update(ok=False, stage="report", error=type(exc).__name__)
    print(json.dumps(report, allow_nan=False))
    return int(not report["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
