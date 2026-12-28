"""Exercise the public exchange without executing a plugin in the host."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from reelnester import cli, demo, execution, inventory, pipeline
from reelnester.io import read, write
from reelnester.tree import digest

MOVIE = "_Incoming/Box/Leaf/Blue.Observatory.2020.mp4"
UNKNOWN = "_Incoming/Box/Leaf/Unknown.mkv"
EPISODE = "_Incoming/Night.Ferry.S01E01.mkv"
SUB = "_Incoming/Night.Ferry.S01E01.en.srt"


def reply(request, **payload):
    return dict(
        format="reelnester.response",
        version=1,
        request_id=request["request_id"],
        role=request["role"],
        plugin="synthetic",
        plugin_version="1.2",
        payload=payload,
    )


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.base)))
        self.state = self.base / "state"
        self.settings = demo.prepare(self.state)
        self.library = Path(self.settings.root)
        self.data = self.base / "input.json"
        self.plan = pipeline.run("all", self.settings)["plan_id"]
        self.proof = execution.run("preflight", self.settings)
        self.frozen = self.capture()
        self.scan = inventory._scan
        for target in (
            "reelnester.providers.Store._json",
            "reelnester.inventory._scan",
            "reelnester.worker.execute",
            "subprocess.Popen",
        ):
            self.enterContext(patch(target, side_effect=AssertionError))

    def capture(self):
        return {
            p: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in self.state.rglob("*")
        }

    def tearDown(self):
        self.assertEqual(self.capture(), self.frozen)

    def call(self, *args, code=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                status = cli.main(list(map(str, args)))
            except SystemExit as error:
                status = error.code
        self.assertEqual(status, code, stderr.getvalue() or stdout.getvalue())
        if status == 2:
            self.assertFalse(stdout.getvalue())
            self.assertNotIn("Traceback", stderr.getvalue())
            return stderr.getvalue()
        self.assertFalse(stderr.getvalue())
        return json.loads(stdout.getvalue())

    def test_metadata_is_minimal_and_cannot_override_existing_identification(self):
        cmd = ["plugin", "metadata", "--state", self.state, "--source", MOVIE, "--source", UNKNOWN]
        req = self.call(*cmd)
        self.assertEqual(req["request_id"], digest({k: v for k, v in req.items() if k != "request_id"}))
        self.assertEqual(req, self.call(*cmd))
        serialized = json.dumps(req)
        for hidden in (
            "Night Ferry",
            "_Incoming",
            "Blue.Observatory.",
            str(self.state),
            self.proof["fingerprint"],
            self.plan,
        ):
            self.assertNotIn(hidden, serialized)
        ref = {item["year"]: item["item_id"] for item in req["items"]}
        row = dict(
            item_id=ref["2020"],
            work="movie/902",
            title="Blue Observatory",
            year="2020",
            source="public catalog",
        )
        candidates = [
            row,
            dict(row, work="movie/99"),
            dict(row, item_id=ref[""], work="movie/108", title="Unknown"),
        ]
        write(self.data, reply(req, candidates=candidates))
        out = self.call(*cmd, "--response", self.data)
        details = out["results"][0]["data"]["items"]
        self.assertEqual(
            {c["status"] for t in details for c in t["candidates"]},
            {"corroborated", "conflict", "unverified"},
        )
        self.assertTrue(all(t["source"] in (MOVIE, UNKNOWN) for t in details))
        self.assertEqual(
            {c["work"]: c["differences"] for t in details for c in t["candidates"]},
            {"movie/902": [], "movie/99": ["work"], "movie/108": []},
        )
        write(self.data, reply(req, candidates=[dict(row, title="Unrelated", year="2021")]))
        different = self.call(*cmd, "--response", self.data)["results"][0]["data"]["items"][0]
        self.assertEqual(different["candidates"][0]["differences"], ["title", "year"])
        write(self.data, reply(req, candidates=candidates))
        self.assertEqual(out, self.call(*cmd, "--response", self.data))
        self.assertEqual(self.plan, read(self.state / "plan.json")["plan_id"])

    def test_bad_responses_are_isolated_from_valid_results_and_one_another(self):
        cmd = ["plugin", "metadata", "--state", self.state, "--source", EPISODE]
        req = self.call(*cmd)
        self.assertEqual(len(req["items"]), 1)
        p = req["items"][0]
        self.assertEqual((p["kind"], p["season"], p["episode"]), ("tv", 1, 1))
        row = dict(
            item_id=p["item_id"], work="tv/901", title="Night Ferry", year="2019", source="offline"
        )
        good = reply(req, candidates=[row])
        write(self.data, good)
        one = self.call(*cmd, "--response", self.data)["results"][0]
        self.assertTrue(one["ok"])

        def invalid(**changes):
            return reply(req, candidates=[dict(row, **changes)])

        wrong = [
            dict(good, version=True),
            dict(good, version=1.0),
            dict(good, version=8),
            dict(good, role="storage"),
            dict(good, request_id="e" * 64),
            dict(good, plugin=["broken"]),
            dict(good, command="apply"),
            dict(good, fingerprint=self.proof["fingerprint"]),
            dict(good, payload={"rules": {}}),
            invalid(move="sample"),
            invalid(target="../hidden"),
            invalid(item_id="3" * 64),
            invalid(work="tv/0"),
            invalid(source="  "),
            invalid(year=2019),
            invalid(title="bad\\u0000value".replace("\\u0000", chr(0))),
            reply(req, candidates=[row, row]),
            reply(req, candidates=[row, dict(row, target=MOVIE)]),
            reply(req, candidates=[None]),
        ]
        args = [*cmd, "--response", self.data]
        for i, payload in enumerate(wrong):
            output = self.base / f"bad-{i}.json"
            write(output, payload)
            args += ["--response", output]
        extra = self.base / "malformed.json"
        extra.write_text('{"version":1,"version":2}')
        link = self.base / "link"
        link.symlink_to(self.data)
        for path in (extra, link, self.base / "missing", self.base, self.data):
            args += ["--response", path]
        batch = self.call(*args, code=1)
        self.assertFalse(batch["ok"])
        results = batch["results"]
        self.assertEqual(len(results), len(wrong) + 6)
        self.assertEqual(one, results[0])
        self.assertEqual(dict(one, position=len(results)), results[-1])
        self.assertTrue(all(not r["ok"] and r["data"] is None for r in results[1:-1]))
        self.assertNotIn(str(self.base), json.dumps(batch))
        self.assertNotIn(self.proof["fingerprint"], json.dumps(batch))

    def test_storage_selection_is_frozen_without_opening_the_stored_root(self):
        index = read(self.state / "index.json")
        migrated = self.call("snapshot", "--input", self.state / "index.json")
        self.assertEqual(migrated["inventory"], index)
        portable = self.base / "snapshot.json"
        write(portable, migrated)
        self.assertEqual(self.call("snapshot", "--input", portable), migrated)
        cmd = ["plugin", "storage", "--snapshot", portable]
        for source in (SUB, UNKNOWN, MOVIE, EPISODE):
            cmd += ["--source", source]
        request = self.call(*cmd)
        self.assertNotIn(str(self.base), json.dumps(request))
        self.assertNotIn("mtime", json.dumps(request))
        ids = {r["source"]: r["item_id"] for r in request["items"]}

        def stat(p):
            entry = index["rows"][p]
            return dict(item_id=ids[p], state="present", size=entry["size"], mtime_ns=entry["mtime"])

        observations = [
            stat(MOVIE),
            dict(stat(SUB), mtime_ns=123),
            dict(item_id=ids[EPISODE], state="missing"),
        ]
        write(self.data, reply(request, observations=observations))
        checked = self.call(*cmd, "--response", self.data, code=1)["results"][0]
        self.assertEqual(checked["code"], "differences")
        self.assertEqual(
            {r["source"]: r["status"] for r in checked["data"]["items"]},
            {MOVIE: "attributes_match", SUB: "changed", EPISODE: "missing", UNKNOWN: "unobserved"},
        )
        for invalid in (
            [stat(SUB), stat(SUB)],
            [dict(stat(SUB), size=False)],
            [dict(stat(SUB), source=EPISODE)],
            [dict(stat(UNKNOWN), item_id="0" * 64)],
            [dict(stat(SUB), state="missing")],
        ):
            write(self.data, reply(request, observations=invalid))
            self.assertIsNone(self.call(*cmd, "--response", self.data, code=1)["results"][0]["data"])
        write(self.data, reply(request, observations=[stat(p) for p in ids]))
        self.assertTrue(self.call(*cmd, "--response", self.data)["ok"])
        self.call(*cmd[:-2], "--response", self.data, code=1)

    def test_stale_request_and_cross_role_cannot_be_reused(self):
        cmd = ["plugin", "metadata", "--source", EPISODE, "--state"]
        original = self.call(*cmd, self.state)
        write(self.data, reply(original, candidates=[]))
        new = demo.prepare(self.base / "latest")
        with patch("reelnester.inventory._scan", self.scan):
            pipeline.run("all", new)
        self.call(*cmd, new.state, "--response", self.data, code=1)
        self.call(
            "plugin",
            "storage",
            "--state",
            self.state,
            "--source",
            EPISODE,
            "--response",
            self.data,
            code=1,
        )
        self.call(
            "plugin",
            "metadata",
            "--state",
            self.state,
            "--source",
            MOVIE,
            "--response",
            self.data,
            code=1,
        )

    def test_invalid_selection_is_a_host_error(self):
        cmd = ["plugin", "metadata", "--state", self.state]
        for selection in [
            [],
            ["--source", MOVIE, "--source", MOVIE],
            ["--source", SUB],
            ["--source", "_Incoming"],
            ["--source", ".."],
            ["--source", str(self.library / MOVIE)],
            ["--work", "movie/902"],
            ["--source", EPISODE, "--work", "tv/901"],
            ["--source", EPISODE, "--snapshot", self.data],
        ]:
            self.call(*cmd, *selection, code=2)
        self.call(
            "plugin", "metadata", "--snapshot", self.state / "index.json", "--source", EPISODE, code=2
        )
        self.call("plugin", "policy", "--state", self.state, "--work", "tv/901", code=2)

    def test_versioned_report_preserves_reasons_destinations_and_authority(self):
        report = self.call("report", "--state", self.state)
        self.assertEqual(report["format"], "reelnester.report")
        self.assertEqual(report["version"], 1)
        self.assertEqual(report["plan_id"], self.plan)
        self.assertEqual(report["validation"], "structure")
        self.assertNotIn(self.proof["fingerprint"], json.dumps(report))
        self.assertNotIn(str(self.library), json.dumps(report))
        entries = read(self.state / "plan.json")["entries"]
        self.assertEqual([e["source"] for e in report["decisions"]], sorted(entries))
        for e in report["decisions"]:
            item = entries[e["source"]]
            for field in ("kind", "status", "reason", "target"):
                self.assertEqual(e[field], item[field])
            self.assertEqual(e["evidence"], item.get("evidence", []))
            self.assertTrue(e["rule"])
        self.assertEqual(report, self.call("report", "--state", self.state))

    def test_offline_exchange_requires_no_access_to_live_media(self):
        private = self.base / "private"
        shutil.copytree(self.state, private, ignore=shutil.ignore_patterns("sample-media"))
        self.assertFalse((private / "sample-media").exists())
        for role in ("metadata", "storage"):
            self.assertTrue(self.call("plugin", role, "--state", private, "--source", EPISODE)["items"])
        corrupted = deepcopy(read(private / "plan.json"))
        corrupted["entries"][EPISODE]["target"] = "../out"
        write(private / "plan.json", corrupted)
        self.call("report", "--state", private, code=2)
        self.call("plugin", "metadata", "--state", private, "--source", EPISODE, code=2)
