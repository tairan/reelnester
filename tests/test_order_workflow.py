"""Release mappings live in private inputs, never in online query strings."""

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from reelnester import execution, pipeline, repository
from reelnester.cli import parser
from reelnester.config import configure
from reelnester.demo import prepare
from reelnester.io import read, write
from reelnester.providers import cache_name


class ReleaseWorkflow(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        base = Path(temp).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(base)))
        self.enterContext(patch("reelnester.providers.Store._json", side_effect=AssertionError))
        self.state = base / "preview"
        self.root = Path(prepare(self.state).root)
        self.source = "_Incoming/Night Ferry/Night.Ferry.S01E02.mkv"
        self.pending = "_Incoming/Night Ferry/Night.Ferry.S01E01.mkv"
        source = self.root / self.source
        source.parent.mkdir()
        (self.root / "_Incoming/Night.Ferry.S01E01.mkv").rename(source)
        (self.root / "_Incoming/Night.Ferry.S01E01.en.srt").rename(source.with_suffix(".en.srt"))
        source.with_suffix(".nfo").write_text(
            "<episodedetails><season>1</season><episode>1</episode>"
            "<tmdbid>903</tmdbid><showtitle>Night Ferry</showtitle></episodedetails>"
        )
        (self.root / self.pending).write_bytes(b"stay in the same folder")
        self.orders = [
            dict(
                id=901,
                order="dvd",
                folder="_Incoming/Night Ferry",
                source="printed release guide",
                episodes=[dict({"from": "S01E02"}, season=1, episode=1, episode_id=903)],
            )
        ]
        self.table = base / "edition.json"
        write(self.table, self.orders)
        config = base / "library.toml"
        config.write_text('state = "preview"\nroot = "preview/sample-media"\norders = "edition.json"\n')
        self.settings = configure(config)
        self.before = self.files()

    def files(self):
        return {
            p.relative_to(self.root): (p.stat().st_ino, p.read_bytes())
            for p in self.root.rglob("*")
            if p.is_file()
        }

    def test_folder_scope_replay_then_real_execution_and_rollback(self):
        self.assertEqual(parser().parse_args(["fetch", "--orders", "table.json"]).orders, "table.json")
        preview = pipeline.run("all", self.settings)
        self.assertTrue(preview["verification"]["ok"])
        self.assertEqual(preview["unavailable"], 0)
        plan = read(self.state / "plan.json")
        entry = plan["entries"][self.source]
        self.assertEqual(entry["status"], "move")
        self.assertIn("S01E01", entry["target"])
        self.assertIn("printed release guide", " ".join(entry["evidence"]))
        for suffix in (".en.srt", ".nfo"):
            attach = plan["entries"][str(Path(self.source).with_suffix(suffix))]
            self.assertEqual(attach["target"], str(Path(entry["target"]).with_suffix(suffix)))
        held = plan["entries"][self.pending]
        self.assertEqual((held["status"], held["target"]), ("review", self.pending))
        with repository.catalog_db(self.state / "catalog.sqlite") as db:
            _, bundle = repository.evidence(db, plan["scan_id"], plan["evidence_id"])
        self.assertEqual(bundle["facts"]["orders"], self.orders)
        self.assertNotIn("printed release guide", str(bundle["queries"]))
        checkpoint = execution.run("preflight", self.settings)
        write(self.table, [dict(self.orders[0], source="changed")])
        self.assertTrue(pipeline.run("verify", self.settings, live=True)["ok"])
        with self.assertRaisesRegex(ValueError, "orders changed"):
            execution.run("apply", self.settings, fingerprint=checkpoint["fingerprint"])
        with self.assertRaisesRegex(ValueError, "orders changed"):
            execution.run("preflight", replace(self.settings, orders=None))
        self.assertEqual(self.files(), self.before)
        write(self.table, self.orders)
        checkpoint = execution.run("preflight", self.settings)
        receipt = execution.run("apply", self.settings, fingerprint=checkpoint["fingerprint"])
        self.assertTrue(receipt["ok"])
        self.assertTrue((self.root / entry["target"]).is_file())
        self.assertTrue((self.root / self.pending).is_file())
        again = pipeline.run("all", replace(self.settings, baseline_scan=receipt["baseline_scan"]))
        self.assertTrue(again["verification"]["review_retained"])
        self.assertEqual(again["stats"]["proposed_moves"], 0)
        self.assertFalse(read(self.state / "plan.json")["create_dirs"])
        receipt = execution.run("rollback", self.settings, run_id=receipt["run_id"])
        self.assertTrue(receipt["ok"])
        self.assertEqual(self.files(), self.before)

    def test_cache_failure_is_replayed_after_cache_is_repaired(self):
        record = self.state / "cache" / cache_name(("search", "tv", "Night Ferry", "", 1))
        saved = read(record)
        record.unlink()
        report = pipeline.run("all", self.settings)
        self.assertGreater(report["unavailable"], 0)
        self.assertIn("未完成", read(self.state / "plan.json")["entries"][self.source]["reason"])
        write(record, saved)
        self.assertTrue(pipeline.run("verify", self.settings, live=True)["ok"])
        with self.assertRaisesRegex(ValueError, "unavailable"):
            execution.run("preflight", self.settings)
        self.assertEqual(pipeline.run("all", self.settings)["unavailable"], 0)

    def test_invalid_or_overlapping_reference_fails_before_lookup(self):
        for invalid in (None, {}, [self.orders[0], self.orders[0]]):
            write(self.table, invalid)
            with (
                self.assertRaises(ValueError),
                patch("reelnester.providers.Store.prefetch", side_effect=AssertionError),
            ):
                pipeline.run("all", self.settings)
        with self.assertRaisesRegex(ValueError, "overlap"):
            replace(self.settings, orders=self.state / "plan.json").check()
        self.assertEqual(self.files(), self.before)

    def test_same_file_metadata_inside_season_never_disappears(self):
        original = self.root / self.source
        folder = original.parent / "Season 01"
        folder.mkdir()
        video = folder / original.name
        original.rename(video)
        nfo = video.with_suffix(".nfo")
        original.with_suffix(".nfo").rename(nfo)
        for xml in (
            "<movie><title>Other Show</title><tmdbid>459</tmdbid></movie>",
            "<tvshow><title>Other Show</title><tmdbid>459</tmdbid></tvshow>",
            "<episodedetails/><episodedetails/>",
        ):
            with self.subTest(xml=xml):
                nfo.write_text(xml)
                result = pipeline.run("all", self.settings)
                entries = read(self.state / "plan.json")["entries"]
                for item in [video, nfo]:
                    path = str(item.relative_to(self.root))
                    self.assertEqual(entries[path]["status"], "review")
                    self.assertEqual(entries[path]["target"], path)
                self.assertTrue(result["verification"]["ok"])
                self.assertIn("NFO", entries[str(video.relative_to(self.root))]["reason"])

    def test_unresolved_release_keeps_nested_subtitles_and_partials(self):
        parent = (self.root / self.pending).parent
        for folder in (parent / "Subs", parent / "Season 01" / "Subtitles"):
            folder.mkdir(parents=True)
            for suffix in (".en.srt", ".partial"):
                (folder / Path(self.pending).with_suffix(suffix).name).touch()
        preview = pipeline.run("all", self.settings)
        entries = read(self.state / "plan.json")["entries"]
        self.assertTrue(preview["verification"]["ok"])
        held = [p for p in entries if p.startswith("_Incoming/Night Ferry/") and "S01E01" in p]
        self.assertEqual(len(held), 5)
        for p in held:
            self.assertEqual((entries[p]["status"], entries[p]["target"]), ("review", p))

    def test_evidence_names_the_policy_and_preserves_compatible_legacy_replay(self):
        pipeline.run("all", self.settings)
        bundle = read(self.state / "evidence.json")
        index = read(self.state / "index.json")
        self.assertEqual(bundle.pop("identity_policy"), "episode-orders-1")
        self.assertEqual(
            pipeline._replay(index, bundle, self.settings), pipeline.calculate(index, bundle)
        )
        with self.assertRaisesRegex(ValueError, "identity policy"):
            pipeline.calculate(index, dict(bundle, identity_policy="unrecognized"))

    def test_subtitle_directory_keeps_filename_context_when_skipping_dvd_layer(self):
        video = self.root / self.pending
        for edition in ("DVD", "[DVD]"):
            folder = video.parent / edition
            subs = folder / "Subs"
            subs.mkdir(parents=True)
            (folder / video.name).touch()
            (subs / video.with_suffix(".en.srt").name).touch()
        preview = pipeline.run("all", self.settings)
        self.assertTrue(preview["verification"]["ok"])
        held = read(self.state / "review.json")["items"]
        paths = [p for p in held if "DVD" in p]
        self.assertEqual(len(paths), 4)
        for p in paths:
            self.assertEqual(held[p]["target"], p)

    def test_unbound_subtitle_hint_uses_the_source_order_after_episodes_swap(self):
        path = Path(self.source).with_suffix(".commentary.srt")
        (self.root / path).touch()
        self.orders[0]["episodes"].append(
            {"from": "S01E01", "season": 1, "episode": 2, "episode_id": 904}
        )
        write(self.table, self.orders)
        detail = self.state / "cache" / cache_name(("detail", "tv", 901))
        season = self.state / "cache" / cache_name(("season", 901, 1))
        metadata = read(detail)
        metadata["value"]["seasons"]["1"] = 2
        write(detail, metadata)
        episodes = read(season)
        episodes["value"].append(dict(episodes["value"][0], episode=2, id=904, name="Shore", en="Shore"))
        write(season, episodes)
        preview = pipeline.run("all", self.settings)
        self.assertTrue(preview["verification"]["ok"])
        expected = read(self.state / "plan.json")["entries"][self.source]["target"]
        self.assertIn("S01E01", expected)

        def check_hints():
            for folder in (self.state, self.state / "projected"):
                item = read(folder / "review.json")["items"][str(path)]
                self.assertEqual(item["possible_video_targets"], [expected])

        check_hints()
        proof = execution.run("preflight", self.settings)
        receipt = execution.run("apply", self.settings, fingerprint=proof["fingerprint"])
        try:
            again = pipeline.run("all", replace(self.settings, baseline_scan=receipt["baseline_scan"]))
            self.assertEqual(again["stats"]["proposed_moves"], 0)
            check_hints()
        finally:
            execution.run("rollback", self.settings, run_id=receipt["run_id"])

    def test_release_suffixes_do_not_admit_conflicts_to_the_library(self):
        detail = self.state / "cache" / cache_name(("detail", "tv", 901))
        series = read(detail)
        series["value"]["seasons"]["0"] = 2
        write(detail, series)
        key = ("season", 901, 0)
        template = read(self.state / "cache" / cache_name(("season", 901, 1)))["value"][0]
        write(
            self.state / "cache" / cache_name(key),
            dict(key=key, value=[dict(template, id=903 + i, episode=i, season=0) for i in (1, 2)]),
        )
        # Isolate candidates so that slot collisions cannot hide an unsafe assignment.
        (self.root / self.source).parent.rename(self.state / "other-edition")
        for folder, code in (
            ("A", "S00E01.Special.02.1080p"),
            ("B", "S00E01.特别篇02.DVDRip"),
            ("C", "S01E01.[Special]"),
            ("D", "ABS001.Special.02"),
            ("E", "ABS001.特别篇02.1080p"),
        ):
            group = f"_Incoming/{folder}/Night Ferry"
            (self.root / group).mkdir(parents=True)
            held = []
            if code.startswith("ABS"):
                self.orders.append(
                    dict(
                        self.orders[0],
                        folder=group,
                        order="absolute",
                        episodes=[{"from": "1", "season": 1, "episode": 1, "episode_id": 903}],
                    )
                )
            for ext in (".mkv", ".en.srt"):
                p = f"{group}/Night.Ferry.{code}{ext}"
                (self.root / p).touch()
                held.append(p)
            self._verify_hold(held)
            for p in held:
                (self.root / p).unlink()

    def _verify_hold(self, held):
        write(self.table, self.orders)
        before = self.files()
        preview = pipeline.run("all", self.settings)
        self.assertTrue(preview["verification"]["ok"])
        self.assertEqual(preview["unavailable"], 0)
        entries = read(self.state / "plan.json")["entries"]
        for p in held:
            self.assertEqual(entries[p]["status"], "review", p)
            self.assertNotIn("media", entries[p])
            self.assertTrue(entries[p]["target"] == p or entries[p]["target"].startswith("_Review/"))
        proof = execution.run("preflight", self.settings)
        receipt = execution.run("apply", self.settings, fingerprint=proof["fingerprint"])
        try:
            after = self.files()
            self.assertTrue(all(after[Path(entries[p]["target"])] == before[Path(p)] for p in held))
        finally:
            execution.run("rollback", self.settings, run_id=receipt["run_id"])
        self.assertEqual(self.files(), before)
