"""Observational content evidence stays outside identification, ranking and execution."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from reelnester import cli, demo, execution, pipeline
from reelnester.config import configure
from reelnester.io import read, write
from tests.test_selection import probe


class ContentWorkflow(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.tmp)))
        self.settings = demo.prepare(self.tmp / "state")
        self.state = self.settings.state
        self.root = Path(self.settings.root)
        self.a = "_Incoming/Night.Ferry.S01E01.mkv"
        self.b = "_Incoming/Night.Ferry.S01E01.720p.mkv"
        for p in (self.root / "_Incoming/Box/Leaf").iterdir():
            p.unlink()
        (self.root / self.a).write_bytes(b"one")
        (self.root / self.b).write_bytes(b"one")

    def call(self, command, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli.main([command, "--state", str(self.state), *args])
        self.assertEqual(rc, 0, err.getvalue())
        return json.loads(out.getvalue())

    def test_only_opt_in_reads_media_and_offline_replay_never_reopens_it(self):
        with patch("reelnester.content.collect", side_effect=AssertionError):
            self.call("all", "--root", str(self.root))
        initial = read(self.state / "plan.json")
        self.assertNotIn("content", initial)
        self.call("fetch", "--root", str(self.root), "--compare-content")
        (self.root / self.a).unlink()
        self.root.rename(self.tmp / "offline")
        with (
            patch("subprocess.run", side_effect=AssertionError),
            patch("reelnester.content.collect", side_effect=AssertionError),
        ):
            result = self.call("dry-run")
            self.assertEqual(result["stats"]["content_pairs"], 1)
            self.assertTrue(self.call("verify")["replayed"])
        full = read(self.state / "plan.json")
        self.assertEqual(full, read(self.state / "repeat/plan.json"))
        self.assertEqual(full["entries"], initial["entries"])
        self.assertEqual(full["create_dirs"], initial["create_dirs"])
        self.assertNotEqual(full["plan_id"], initial["plan_id"])
        self.assertEqual(full["content"]["pairs"][0]["file"], "identical")
        self.assertIn("独立副本", (self.state / "review.html").read_text())

    def test_tampered_content_cannot_authorize_a_move(self):
        cfg = replace(self.settings, compare_content=True)
        pipeline.run("all", cfg)
        proof = execution.run("preflight", cfg)
        bundle = read(self.state / "evidence.json")
        bundle["content"]["pairs"].clear()
        write(self.state / "evidence.json", bundle)
        with self.assertRaisesRegex(ValueError, "published evidence"):
            execution.run("apply", cfg, fingerprint=proof["fingerprint"])
        self.assertTrue((self.root / self.a).exists())
        self.assertTrue((self.root / self.b).exists())

    def test_best_version_decisions_and_companions_unchanged(self):
        cfg = replace(self.settings, best_version=True)
        tech = {self.a: probe(1920, seconds=2400), self.b: probe(1920, seconds=2400)}
        with (
            patch("reelnester.probe.measure", return_value=tech),
            patch("reelnester.probe.measure_quality", return_value=tech),
        ):
            pipeline.run("all", cfg)
            original = read(self.state / "plan.json")
            previous = read(self.state / "review.json")["items"]
            pipeline.run("all", replace(cfg, compare_content=True))
        current = read(self.state / "plan.json")
        self.assertIn(self.a, current["selections"])
        for key in ("entries", "selections", "create_dirs"):
            self.assertEqual(original[key], current[key])
        self.assertEqual(previous, read(self.state / "review.json")["items"])
        self.assertEqual(current["content"]["pairs"][0]["file"], "identical")

    def test_config_and_ssh_probe_root(self):
        config = self.tmp / "library.toml"
        config.write_text('state = "state"\ncompare_content = true\n')
        self.assertTrue(configure(config).compare_content)
        with self.assertRaisesRegex(ValueError, "boolean"):
            configure(config, compare_content=1)
        with self.assertRaisesRegex(ValueError, "probe_root"):
            configure(config, host="fixture")

    def compare(self):
        self.call("all", "--root", str(self.root), "--compare-content")
        return read(self.state / "plan.json")["content"]

    def test_unidentified_renames_are_found_without_promoting_identity(self):
        alias = "_Incoming/renamed <copy>.mp4"
        link = "_Incoming/second.mkv"
        (self.root / self.b).rename(self.root / alias)
        (self.root / link).hardlink_to(self.root / self.a)
        with patch("reelnester.avmatch.measure", side_effect=AssertionError):
            report = self.compare()
        pairs = report["pairs"]
        self.assertCountEqual([p["file"] for p in pairs], ["identical", "identical", "hardlink"])
        self.assertEqual(len(report["digests"]), 3)
        for path in (alias, link):
            entry = read(self.state / "plan.json")["entries"][path]
            self.assertFalse(entry.get("media"))
            self.assertEqual(entry["status"], "review")
        html = (self.state / "review.html").read_text()
        self.assertNotIn("<copy>", html)
        self.assertIn("&lt;copy&gt;", html)

    def test_cut_label_conflict_keeps_both_facts(self):
        (self.root / self.b).rename(self.root / self.b.replace("720p", "Directors.Cut"))
        (pair,) = self.compare()["pairs"]
        self.assertTrue(pair["cut_conflict"])
        self.assertEqual(pair["file"], "identical")
        self.assertIn("剪辑标签不同", (self.state / "review.html").read_text())

    def test_ineligible_inputs_never_trigger_reads(self):
        for name in [
            "_Incoming/Film/BDMV/STREAM/0001.m2ts",
            "_Incoming/Film/Extras/intro.mkv",
            "_Incoming/clip.partial.mkv",
            "_Incoming/trailer.mkv",
            "_Incoming/disc.iso",
            "Books/title.mkv",
            "_Incoming/.hidden.mkv",
            "_Review/Duplicates/x.mkv",
        ]:
            path = self.root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b"one")
        (self.root / self.b).unlink()
        with (
            patch("reelnester.avmatch.measure", side_effect=AssertionError),
            patch("reelnester.filematch.identity", side_effect=AssertionError),
        ):
            self.assertFalse(self.compare()["pairs"])

    def test_pair_limit_is_visible_reproducible_and_deduplicated(self):
        from reelnester import content

        for i in range(13):
            (self.root / f"_Incoming/video-{i}.mkv").write_bytes(b"one")
        report = self.compare()
        self.assertTrue(report["limited"])
        self.assertIn("其余未测", (self.state / "review.html").read_text())
        self.assertEqual(len(report["pairs"]), content.LIMIT)
        self.assertEqual(len({(p["left"], p["right"]) for p in report["pairs"]}), content.LIMIT)
        self.assertEqual(report, self.compare())

    def test_change_during_av_comparison_invalidates_a_previously_measured_pair(self):
        left = self.root / self.a
        other = self.root / self.b
        other.write_bytes(b"new")
        clone = self.root / "_Incoming/same-copy.mkv"
        clone.write_bytes(b"one")

        def change(a, b):
            left.unlink(missing_ok=True)
            return {}

        with patch("reelnester.avmatch.measure", side_effect=change):
            result = pipeline.run("all", replace(self.settings, compare_content=True))
        self.assertFalse(result["verification"]["ok"])
        self.assertEqual(result["verification"]["live"]["missing"], [self.a])
        info = read(self.state / "plan.json")["content"]
        self.assertNotIn(self.a, info["digests"])
        for pair in info["pairs"]:
            if self.a in (pair["left"], pair["right"]):
                self.assertNotIn("av", pair)
                self.assertEqual((pair["file"], pair["verdict"]), ("unknown", "uncertain"))


class ArchivedCutTests(unittest.TestCase):
    def test_cross_edition_evidence_does_not_expand_version_selection(self):
        from reelnester import content, layout
        from reelnester.catalog import Catalog
        from reelnester.resolve import Decision
        from reelnester.signals import extract
        from tests.test_planner import episode, snapshot

        for kind in ("tv", "movie"):
            with self.subTest(kind=kind):
                show = kind == "tv"
                main = "TV Shows" if show else "Movies"
                root = main + "/Aurora (2020)"
                old = (
                    root
                    + ("/Season 01/Aurora (2020) - S01E02" if show else "/Aurora (2020)")
                    + " [1080p].mkv"
                )
                new = "_Incoming/Aurora." + ("S01E02" if show else "2020") + ".Directors.Cut.720p.mp4"
                decision = (
                    episode()
                    if show
                    else Decision(
                        "verified", dict(episode().media, kind="movie", season=None, episode=None)
                    )
                )
                catalog = Catalog()
                catalog.add(decision.media, root)
                decisions = {new: decision}
                rows = snapshot(new, existing=[old])["rows"]
                rows[new]["size"] += 1
                (ranked,) = layout.groups(rows, decisions, catalog, best=True)
                self.assertEqual(ranked.members, (new,))
                pairs, limited = content._candidates(rows, extract(rows, {}), decisions, catalog)
                self.assertFalse(limited)
                self.assertEqual(len(pairs), 1)
                self.assertEqual(pairs[0]["basis"], "work")
                self.assertNotEqual(*pairs[0]["cuts"])
                self.assertEqual({pairs[0]["left"], pairs[0]["right"]}, {old, new})

    def test_incremental_names_include_library_without_archived_queries_or_old_pairs(self):
        from reelnester.config import Settings

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "media"
            folder = "TV Shows/Silver Lake (2021)/Season 01/"
            movie = "Movies/Silver Lake (2021)/Silver Lake (2021).mkv"
            episode = folder + "Silver Lake (2021) - S01E02.mkv"
            older = folder + "Silver Lake (2021) - S01E02 [720p].mkv"
            unrelated = folder + "Silver Lake (2021) - S01E03.mkv"
            current = "_Incoming/Silver Lake (2021) - S01E02.mp4"
            incoming = "_Incoming/Silver Lake (2021).mp4"
            for i, p in enumerate((movie, episode, older, unrelated), 1):
                (root / p).parent.mkdir(parents=True, exist_ok=True)
                (root / p).write_bytes(b"X" * i)
            config = Settings(root=str(root), state=Path(tmp) / "scratch")
            scan = pipeline.run("scan", config)["scan_id"]
            (root / "_Incoming").mkdir()
            for p in (current, incoming):
                (root / p).write_bytes(p.encode())
            config = replace(config, baseline_scan=scan)
            pipeline.run("all", config)
            baseline = read(config.state / "plan.json")
            queries = read(config.state / "evidence.json")["queries"]
            with patch("reelnester.avmatch.measure", return_value={"error": "tool_missing"}):
                pipeline.run("all", replace(config, compare_content=True))
            plan = read(config.state / "plan.json")
            self.assertEqual(plan["entries"], baseline["entries"])
            self.assertEqual(read(config.state / "evidence.json")["queries"], queries)
            self.assertCountEqual(
                [(item["left"], item["right"], item["basis"]) for item in plan["content"]["pairs"]],
                [(movie, incoming, "name"), (episode, current, "name"), (older, current, "name")],
            )
