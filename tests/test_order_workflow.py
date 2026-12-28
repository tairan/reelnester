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
