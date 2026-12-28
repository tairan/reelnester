"""Rehearse an offline upgrade between two installed wheels on disposable media."""

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

# Frozen labels for the historical demo. The subtitle is part of the TV object.
TV = "_Incoming/Night.Ferry.S01E01.mkv"
SUB = "_Incoming/Night.Ferry.S01E01.en.srt"
MOVIE = "_Incoming/Box/Leaf/Blue.Observatory.2020.mp4"
UNKNOWN = "_Incoming/Box/Leaf/Unknown.mkv"
BASE = "TV Shows/Night Ferry (2019)/Season 01/Night Ferry (2019) - S01E01"
FILM = "Movies/Blue Observatory (2020)/Blue Observatory (2020).mp4"
FIELDS = ("status", "target", "work", "season", "episode", "related")
LABELS = {
    TV: ("move", BASE + ".mkv", "tv/901", 1, 1, None),
    SUB: ("move", BASE + ".en.srt", None, None, None, TV),
    MOVIE: ("move", FILM, "movie/902", None, None, None),
    UNKNOWN: ("review", "_Review/NeedsIdentification/" + UNKNOWN, None, None, None, None),
}
OBJECTS = ((TV, SUB), (MOVIE,), (UNKNOWN,))
DIRECTORIES = {str(p) for _, target, *_ in LABELS.values() for p in Path(target).parents if p.parts}


class Failure(ValueError):
    """Only fixed, path-free diagnostics may be printed."""


def check(ok, message):
    if not ok:
        raise Failure(message)


def read(path):
    return json.loads(path.read_bytes())


def tree(root):
    """Directory times can change during moves. Compare their identities instead."""
    result = {}
    for path in (root, *root.rglob("*")):
        check(not path.is_symlink(), "unexpected link")
        stat = path.stat()
        key = path.relative_to(root).as_posix()
        if path.is_dir():
            result[key] = (stat.st_ino, "dir")
        else:
            check(path.is_file(), "unexpected node")
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            result[key] = (stat.st_ino, "file", stat.st_nlink, stat.st_size, stat.st_mtime_ns, sha)
    return result


def clone(source, target, *, working=False):
    expected = tree(source)
    if working:
        del expected["state/preflight.json"]
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("preflight.json") if working else None)
    actual = tree(target)
    check(
        expected.keys() == actual.keys()
        and all(row[0] != actual[p][0] and row[1:] == actual[p][1:] for p, row in expected.items()),
        "backup or restore mismatch",
    )
    return actual


class Wheel:
    def __init__(self, python, home):
        # Resolving the final symlink would select the base interpreter.
        self.python, self.home = python.absolute(), home
        home.mkdir(mode=0o700)
        probe = (
            "import json,platform,sys,reelnester; from pathlib import Path; "
            "from importlib.metadata import version; root=Path(sys.prefix).resolve(); "
            "Path(reelnester.__file__).resolve().relative_to(root); "
            "print(json.dumps([str(root),version('reelnester'),platform.python_version()]))"
        )
        self.prefix, self.version, self.runtime = self._run("installation", "-c", probe)
        for item in (self.version, self.runtime):
            check(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", item), "unexpected version")

    def _run(self, name, *args, reject=None):
        child = subprocess.run(
            [str(self.python), "-I", "-B", *map(str, args)],
            cwd=self.home,
            env={"HOME": str(self.home), "TMPDIR": str(self.home), "PATH": os.defpath},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=90,
        )
        if reject:
            check(
                child.returncode == 2
                and not child.stdout
                and child.stderr.strip() == b"reelnester: " + reject,
                f"{name} did not reject the expected fault",
            )
            return
        check(child.returncode == 0 and not child.stderr, f"{name} failed")
        return json.loads(child.stdout)

    def __call__(self, name, *args, reject=None):
        return self._run(name, "-m", "reelnester", name, *args, reject=reject)


def score(rows):
    matches = {p: tuple(rows[p][k] for k in FIELDS) == label for p, label in LABELS.items()}
    return sum(all(matches[p] for p in group) for group in OBJECTS)


def verified(report, plan_id):
    check(
        report["ok"]
        and report["replayed"]
        and report["live"]["ok"]
        and report["plan_id"] == plan_id
        and report["unavailable"] == report["projected_unavailable"] == report["projected_moves"] == 0,
        "incomplete live replay",
    )


def seed(old, source, media):
    demo = source.parent / "demo"
    old("demo", "--state", demo)
    (demo / "sample-media").rename(media)
    for name in LABELS:
        (media / name).write_bytes(name.encode())
    before = tree(media)
    check({p for p, row in before.items() if row[1] == "file"} == LABELS.keys(), "unexpected demo")
    state = source / "state"
    state.mkdir(parents=True)
    (demo / "cache").rename(state / "cache")
    config = source / "library.toml"
    config.write_text('root="../media"\nstate="state"\n', encoding="utf-8")
    preview = old("all", "--config", config)
    verified(preview["verification"], preview["plan_id"])
    check(preview["cache"]["hit"] > 0 and preview["entries"] == 7, "incomplete historical fixture")
    proof = old("preflight", "--config", config)
    check(proof["files"] == len(LABELS) and proof["plan_id"] == preview["plan_id"], "legacy proof")
    return before, proof


def restore(old, new, backup, failed, legacy):
    clone(backup, failed, working=True)
    state = failed / "state"
    with closing(sqlite3.connect(state / "catalog.sqlite")) as db:
        db.execute("PRAGMA user_version = 99")
    damaged = tree(failed)
    new("report", "--state", state, reject=b"unsupported catalog version")
    check(tree(failed) == damaged, "rejected report changed state")
    index = state / "index.json"
    index.write_text(json.dumps(dict(read(index), scan_id="0" * 64)), encoding="utf-8")
    damaged = tree(failed)
    new("snapshot", "--input", index, reject=b"damaged inventory")
    check(tree(failed) == damaged, "rejected migration changed state")
    failed.rename(failed.with_name("quarantined"))
    clone(backup, failed, working=True)
    verified(old("verify", "--config", failed / "library.toml", "--live"), legacy["plan_id"])


def decisions(new, state, preview):
    report = new("report", "--state", state)
    rows = {row["source"]: row for row in report["decisions"]}
    plan = read(state / "plan.json")
    check(
        report["format"] == "reelnester.report"
        and report["version"] == 1
        and report["validation"] == "structure"
        and report["identity_policy"] is None
        and all(report[k] == plan[k] == preview[k] for k in ("scan_id", "evidence_id", "plan_id"))
        and len(rows) == len(report["decisions"]) == 7
        and rows.keys() == plan["entries"].keys()
        and all(
            row[k] == plan["entries"][p][k]
            for p, row in rows.items()
            for k in ("kind", "target", "status", "reason")
        ),
        "published decisions changed",
    )
    return rows


def migrate(new, active, media, legacy):
    config, state = active / "library.toml", active / "state"
    before = tree(active)
    index = state / "index.json"
    snapshot = new("snapshot", "--input", index)
    check(
        snapshot["format"] == "reelnester.snapshot"
        and snapshot["version"] == 1
        and snapshot["inventory"] == read(index)
        and snapshot["inventory"]["root"] == str(media)
        and snapshot["inventory"]["root_inode"] == media.stat().st_ino,
        "lossy migration or incorrect media root",
    )
    plan = read(state / "plan.json")
    prior = decisions(new, state, plan)
    check(
        tree(active) == before
        and score(prior) == len(OBJECTS)
        and all(plan[k] == legacy[k] for k in ("scan_id", "plan_id")),
        "legacy decisions differ",
    )
    preview = new(
        "dry-run", "--config", config, "--scan-id", plan["scan_id"], "--evidence-id", plan["evidence_id"]
    )
    verified(new("verify", "--config", config, "--live"), preview["plan_id"])
    check(
        all(preview[k] == plan[k] for k in ("scan_id", "evidence_id"))
        and read(state / "plan.json") == read(state / "repeat/plan.json"),
        "frozen input or replay drift",
    )
    replayed = score(decisions(new, state, preview))
    check(replayed == len(OBJECTS), "offline decision mismatch")
    new(
        "apply",
        "--config",
        config,
        "--fingerprint",
        legacy["fingerprint"],
        reject=b"run preflight before applying",
    )
    proof = new("preflight", "--config", config)
    check(
        proof["plan_id"] == preview["plan_id"]
        and proof["files"] == len(LABELS)
        and proof["directories"] == len(DIRECTORIES)
        and proof["fingerprint"] != legacy["fingerprint"],
        "missing fresh preflight",
    )
    new("apply", "--config", config, "--fingerprint", legacy["fingerprint"], reject=b"wrong fingerprint")
    return proof, replayed, len(prior)


def execute(new, active, media, before, proof):
    config, state = active / "library.toml", active / "state"
    check(tree(media) == before, "media changed before apply")
    receipt = new("apply", "--config", config, "--fingerprint", proof["fingerprint"])
    check(
        receipt["ok"]
        and receipt["state"] == "applied"
        and not receipt["cleanup_pending"]
        and receipt["position"] == receipt["operations"] == proof["files"] + proof["directories"]
        and receipt["fingerprint"] == proof["fingerprint"]
        and receipt["created"].keys() == DIRECTORIES,
        "incomplete apply",
    )
    expected = {p: row for p, row in before.items() if row[1] == "dir"}
    expected.update({p: (ino, "dir") for p, ino in receipt["created"].items()})
    expected.update({label[1]: before[p] for p, label in LABELS.items()})
    after = tree(media)
    missing = sum(after.get(label[1]) != before[p] for p, label in LABELS.items())
    check(not missing and after == expected, "archive identity or path mismatch")
    baseline = receipt["baseline_scan"]
    with config.open("a", encoding="utf-8") as stream:
        stream.write(f'baseline_scan="{baseline}"\n')
    rerun = new("all", "--config", config)
    verified(rerun["verification"], rerun["plan_id"])
    repeat = new("preflight", "--config", config)
    check(
        read(state / "index.json")["baseline_run"] == baseline
        and repeat["files"] == rerun["stats"]["proposed_moves"] == 0
        and repeat["directories"] == rerun["stats"]["create_dirs"] == 0
        and tree(media) == after,
        "baseline rerun changed the library",
    )
    undo = new("rollback", "--config", config, "--run-id", receipt["run_id"])
    new("all", "--config", config, reject=b"this baseline was rolled back")
    restored = (
        undo["ok"]
        and undo["state"] == "rolled_back"
        and undo["run_id"] == receipt["run_id"]
        and undo["position"] == 0
        and not undo["cleanup_pending"]
        and tree(media) == before
        and not any(media.parent.glob(".reelnester-*"))
    )
    check(restored, "rollback incomplete")
    return missing, repeat, int(restored)


def rehearse(old, new, base):
    check(old.prefix != new.prefix, "use two independent installations")
    source, backup, active, media = (base / p for p in ("source", "backup", "active", "media"))
    before, legacy = seed(old, source, media)
    original = tree(source)
    saved = clone(source, backup)
    restore(old, new, backup, base / "failed", legacy)
    check(tree(media) == before and tree(backup) == saved, "recovery changed media or backup")
    clone(backup, active, working=True)
    proof, replayed, count = migrate(new, active, media, legacy)
    missing, repeat, rolled_back = execute(new, active, media, before, proof)
    check(tree(source) == original and tree(backup) == saved, "original or backup changed")
    return dict(
        ok=True,
        platform=platform.system(),
        old_version=old.version,
        new_version=new.version,
        old_python=old.runtime,
        new_python=new.runtime,
        legacy_decisions=count,
        backup_files=sum(row[1] == "file" for row in saved.values()),
        restored=True,
        rejected=["unsupported_catalog", "damaged_inventory"],
        old_authorization_rejected=True,
        plan_changed=proof["plan_id"] != legacy["plan_id"],
        rolled_back=bool(rolled_back),
        moves=proof["files"],
        directories=proof["directories"],
        repeat_files=repeat["files"],
        repeat_directories=repeat["directories"],
        measurements=dict(
            M3=[missing, len(LABELS)],
            M5=[repeat["files"] + repeat["directories"], 1],
            M7=[rolled_back, 1],
            M8=[replayed, len(OBJECTS)],
        ),
    )


def run(old_python: Path, python: Path, out: Path) -> dict:
    check(not out.is_symlink() and not out.exists(), "choose a new output directory")
    with TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        check(
            Path(__file__).resolve().parents[1] not in base.parents,
            "use temporary storage outside source",
        )
        result = rehearse(Wheel(old_python, base / "old"), Wheel(python, base / "new"), base)
    plan = "计划标识已变更" if result["plan_changed"] else "计划标识保持不变"
    lines = [
        "# 合成媒体离线升级演练",
        f"{result['platform']} · 旧版 {result['old_version']}（Python {result['old_python']}）"
        f" → 新版 {result['new_version']}（Python {result['new_python']}）。",
        f"备份 {result['backup_files']} 个文件。目录库版本不兼容和扫描损坏均被拒绝，恢复后旧版现场核验通过。",
        f"核对 {result['legacy_decisions']} 项历史决策，{plan}。重新预检前后都拒绝旧指纹。"
        f"移动 {result['moves']} 个文件，新建 {result['directories']} 个目录。回滚恢复原路径和文件身份，已撤销基线。原状态和备份保持不变。",
        "M3 按原文件计，M5 按一次基线重跑的额外移动和建目录计，M7 按回滚场景计。"
        "M8 统计剧集及其字幕、电影和待审视频三个对象。",
        " · ".join(f"{key} {n}/{d}" for key, (n, d) in result["measurements"].items()),
    ]
    out.mkdir(mode=0o700, parents=True)
    (out / "report.md").write_text("\n\n".join(lines) + "\n", encoding="utf-8")
    (out / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("--old-python", "--python", "--out"):
        parser.add_argument(arg, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(run(**vars(args)), indent=2))
    except Failure as exc:
        print(f"Upgrade rehearsal failed. {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError):
        print(
            "Upgrade rehearsal failed. Check the installations and temporary storage.", file=sys.stderr
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
