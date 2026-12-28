"""Run the v1 CLI and external examples in disposable, account-free libraries."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from . import policy_acceptance as fixture

TV = "_Incoming/Night.Ferry.S01E01.mkv"
MOVIE = "_Incoming/Box/Leaf/Blue.Observatory.2020.mp4"
UNKNOWN = "_Incoming/Box/Leaf/Unknown.mkv"
SUB = "_Incoming/Night.Ferry.S01E01.en.srt"
BASE = "TV Shows/Night Ferry (2019)/Season 01/Night Ferry (2019) - S01E01"
EXPECTED = {
    TV: ("identity", BASE + ".mkv"),
    SUB: ("companion", BASE + ".en.srt"),
    MOVIE: ("identity", "Movies/Blue Observatory (2020)/Blue Observatory (2020).mp4"),
    UNKNOWN: ("review", "_Review/NeedsIdentification/" + UNKNOWN),
}


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def files(folder):
    return {
        p.relative_to(folder).as_posix(): (
            p.stat().st_ino,
            p.stat().st_mtime_ns,
            hashlib.sha256(p.read_bytes()).hexdigest(),
        )
        for p in folder.rglob("*")
        if p.is_file()
    }


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


class Session:
    def __init__(self, folder, python):
        self.home = folder
        self.exe = [str(python), "-I", "-B"] if python else [sys.executable, "-B"]
        self.env = dict(os.environ, HOME=str(folder), PYTHONDONTWRITEBYTECODE="1")
        for name in ("GH_TOKEN", "GITHUB_TOKEN", "TMDB_ACCESS_TOKEN", "PYTHONPATH"):
            self.env.pop(name, None)
        self.calls = Counter()

    def cli(self, *args, code=0, sample=False):
        module = "reelnester.example_plugin" if sample else "reelnester"
        result = subprocess.run(
            [*self.exe, "-m", module, *map(str, args)], capture_output=True, env=self.env, timeout=90
        )
        self.calls[f"{'sample' if sample else args[0]}:{code}"] += 1
        check(
            result.returncode == code,
            f"{module} {args[0]} returned {result.returncode} instead of {code}",
        )
        if code == 2:
            check(
                not result.stdout and result.stderr and b"Traceback" not in result.stderr,
                "expected CLI error",
            )
            return None
        check(not result.stderr, "unexpected diagnostic")
        return json.loads(result.stdout)

    def exchange(self, folder, args, *extra):
        folder.mkdir()
        request = self.cli(*args)
        response = self.cli(save(folder / "request.json", request), *extra, sample=True)
        reply = save(folder / "response.json", response)
        result = self.cli(*args, "--response", reply)
        check(result["ok"] and result == self.cli(*args, "--response", reply), "non-repeatable exchange")
        save(folder / "result.json", result)
        bad = save(folder / "unknown.json", dict(response, version=99))
        operation = save(folder / "move.json", dict(response, target="other.mkv"))
        mixed = self.cli(*args, "--response", bad, "--response", reply, "--response", operation, code=1)
        check(
            [v["code"] for v in mixed["results"]] == ["unsupported_version", "ok", "invalid_response"]
            and mixed["results"][1] == dict(result["results"][0], position=2),
            "extension failure spread",
        )
        save(folder / "mixed.json", mixed)
        return result["results"][0]["data"]

    def migrate(self, source, folder):
        before = files(source)
        snapshot = self.cli("snapshot", "--input", source / "index.json")
        check(
            snapshot["inventory"] == json.loads((source / "index.json").read_bytes()), "lossy snapshot"
        )
        migrated = save(folder / "snapshot.json", snapshot)
        check(snapshot == self.cli("snapshot", "--input", migrated), "migration changed the snapshot")
        self.cli("snapshot", "--input", save(folder / "unknown.json", dict(snapshot, version=2)), code=2)
        report = self.cli("report", "--state", source)
        check(report == self.cli("report", "--state", source), "non-repeatable report")
        plan = json.loads((source / "plan.json").read_bytes())
        check(
            report["validation"] == "structure"
            and all(plan[k] == report[k] for k in ("scan_id", "plan_id", "evidence_id"))
            and all(
                all(
                    e[k] == plan["entries"][e["source"]][k]
                    for k in ("reason", "status", "target", "kind")
                )
                for e in report["decisions"]
            )
            and len(report["decisions"]) == len(plan["entries"]),
            "published report changed",
        )
        save(folder / "report.json", report)
        check(before == files(source), "migration changed the original state")
        return migrated, report

    def standard(self):
        state = self.home / "state"
        self.cli("demo", "--state", state)
        root = state / "sample-media"
        config = self.home / "library.toml"
        config.write_text('state="state"\nroot="state/sample-media"\n', encoding="utf-8")
        for name in EXPECTED:
            (root / name).write_bytes(name.encode())
        self.cli("all", "--config", config)
        self.cli("verify", "--config", config, "--live")
        proof = self.cli("preflight", "--config", config)
        original, baseline = files(root), files(state)
        snapshot, report = self.migrate(state, self.home)
        scope = [word for name in sorted(EXPECTED) for word in ("--source", name)]
        storage = ["plugin", "storage", "--snapshot", snapshot, *scope]
        data = self.exchange(self.home / "storage", storage, "--root", root)
        check(
            len(data["items"]) == 4 and all(t["status"] == "attributes_match" for t in data["items"]),
            "storage observations differ",
        )
        data = self.exchange(
            self.home / "metadata",
            ["plugin", "metadata", "--state", state, "--source", TV, "--source", MOVIE],
        )
        check(
            len(data["items"]) == 2
            and all([c["status"] for c in r["candidates"]] == ["corroborated"] for r in data["items"]),
            "unexpected candidates",
        )
        check(files(state) == baseline, "a read-only operation modified the state or media")
        files_only = {e["source"]: e for e in report["decisions"] if e["kind"] == "file"}
        check(files_only.keys() == EXPECTED.keys(), "incomplete decisions")
        explained = replayed = 0
        repeat = json.loads((state / "repeat/plan.json").read_bytes())["entries"]
        for source, (rule, dst) in EXPECTED.items():
            entry = files_only[source]
            replayed += (
                entry["target"] == dst
                and entry["status"] == ("review" if source == UNKNOWN else "move")
                and all(
                    entry[k] == repeat[source][k] for k in ("target", "status", "reason", "evidence")
                )
            )
            if entry["status"] == "move":
                explained += bool(
                    entry["reason"]
                    and entry["evidence"]
                    and entry["rule"] == rule
                    and entry["target"] == dst
                )
        check((replayed, explained) == (4, 3), "replay or explanation mismatch")
        active = self.cli("apply", "--config", config, "--fingerprint", proof["fingerprint"])
        check(
            files(root) == {dst: original[src] for src, (_, dst) in EXPECTED.items()},
            "file lost during apply",
        )
        self.cli("rollback", "--config", config, "--run-id", active["run_id"])
        check(files(root) == original, "rollback mismatch")
        return dict(
            M3=[0, 4],
            M8=[replayed, 4],
            M9=[explained, 3],
            rollback_files=len(original),
            unchanged_state_files=len(baseline),
        )

    def policy(self):
        folder = self.home / "policy-case"
        settings, config = fixture.prepare(folder)
        fixture.add_movie(Path(settings.root))
        self.cli("all", "--config", config)
        self.cli("preflight", "--config", config)
        before = files(folder)
        args = ["plugin", "policy", "--state", settings.state, "--work", "tv/901"]
        data = self.exchange(self.home / "policy", args)
        changes = {e["source"] for e in data["changes"] if e["before"] != e["after"]}
        check(
            data["replayed"]
            and not data["blockers"]
            and changes == {fixture.PICTURE, fixture.LANGUAGE, fixture.SUB},
            "the nominated policy did not transfer the episode and its subtitle",
        )
        check(before == files(folder), "policy changed state")
        rules = self.home / "proposal.toml"
        rules.write_text(data["toml"], encoding="utf-8")
        trial = self.cli("policy", "--config", config, "--rules", rules)
        check(trial["ok"] and not trial["enabled"], "native trial unexpectedly enabled")
        native = json.loads(Path(trial["report"]).read_bytes())["snapshots"][0]["changes"]
        check(
            {e["source"]: e["after"] for e in data["changes"]}
            == {p: e["after"]["target"] for p, e in native.items()},
            "native trial reported a different destination",
        )
        return dict(changed_targets=len(changes), unchanged_files=len(before))


def run(out, *, python=None, legacy_state=None):
    out = out.resolve()
    check(not out.exists() or not any(out.iterdir()), "use a new or empty output directory")
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory() as home:
        session = Session(out, python)
        session.env["HOME"] = home
        save(out / "contract.json", session.cli("contract"))
        result = session.standard()
        result["policy"] = session.policy()
        if legacy_state:
            folder = out / "legacy"
            folder.mkdir()
            _, report = session.migrate(legacy_state.resolve(), folder)
            check(
                report["identity_policy"] is None and len(report["decisions"]) == 7,
                "use the original demo",
            )
            result["legacy_decisions"] = 7
        result["calls"] = dict(sorted(session.calls.items()))
        save(out / "results.json", result)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--python", type=Path, help="run the installed wheel using this virtual environment's Python"
    )
    parser.add_argument("--legacy-state", type=Path, help="original synthetic demo state only")
    print(json.dumps(run(**vars(parser.parse_args())), indent=2))


if __name__ == "__main__":
    main()
