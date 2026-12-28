"""End-to-end CLI checks using a small library and an isolated home."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from reelnester.cli import main
from reelnester.io import read, write


class Execution(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.base)))
        self.enterContext(patch("reelnester.providers.Store._json", side_effect=AssertionError))
        self.state = self.base / "preview"
        self.root = self.state / "sample-media"
        self.config = self.base / "settings.toml"
        self.config.write_text('state = "preview"\nroot = "preview/sample-media"\n')
        self.demo = self.cli("demo", "--state", self.state)
        self.before = self.files()

    def files(self):
        return {
            str(p.relative_to(self.root)): (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes())
            for p in self.root.rglob("*")
            if p.is_file()
        }

    def cli(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = main([str(arg) for arg in args])
        self.assertEqual(code, result, err.getvalue())
        return json.loads(out.getvalue()) if out.getvalue() else err.getvalue()

    def action(self, name, *args, code=0):
        return self.cli(name, "--config", self.config, *args, code=code)

    def test_apply_baseline_and_rollback_with_new_preview(self):
        self.assertEqual(self.action("status")["state"], "empty")
        proof = self.action("preflight")
        self.assertEqual(proof["files"], 4)
        self.assertEqual(self.before, self.files())
        self.assertEqual(self.action("status")["state"], "empty")
        applied = self.action("apply", "--fingerprint", proof["fingerprint"])
        self.assertTrue(applied["ok"])
        self.assertEqual(applied["state"], "applied")
        self.assertEqual(applied["position"], applied["operations"])
        self.assertEqual(self.action("status")["run_id"], applied["run_id"])
        plan = read(self.state / "plan.json")
        after = {plan["entries"][p]["target"]: stat for p, stat in self.before.items()}
        self.assertEqual(self.files(), after)
        path = self.state / "execution" / applied["run_id"]
        self.assertEqual(read(path / "receipt.json"), applied)
        self.assertEqual(read(path / "index.json")["scan_id"], applied["baseline_scan"])
        self.assertEqual(read(path / "corrections.json"), {})
        again = self.action("resume", "--run-id", applied["run_id"])
        self.assertEqual(again["baseline_scan"], applied["baseline_scan"])
        result = self.action("all", "--baseline-scan", applied["baseline_scan"])
        self.assertEqual(result["stats"]["proposed_moves"], 0)
        self.assertEqual(len(read(self.state / "review.json")["items"]), 1)
        self.assertEqual(set(read(self.state / "evidence.json")["catalog"]), {"movie/902", "tv/901"})
        undone = self.action("rollback", "--run-id", applied["run_id"])
        self.assertEqual(undone["state"], "rolled_back")
        self.assertTrue(undone["ok"])
        self.assertEqual(self.before, self.files())
        self.assertEqual(read(path / "receipt.json"), applied)
        self.assertEqual(read(path / "rollback.json"), undone)

    def preview_unbound_subtitle(self):
        source = "_Incoming/Box/Leaf/Blue.Observatory.2020.mp4"
        side = "_Incoming/Box/Leaf/Subs/2_English.srt"
        (self.root / side).parent.mkdir()
        (self.root / side).write_text("Subtitle for verification")
        self.action("all")
        entries = read(self.state / "plan.json")["entries"]
        movie, pending = entries[source]["target"], entries[side]["target"]
        self.assertEqual(
            read(self.state / "review.json")["items"][side]["possible_video_targets"], [movie]
        )
        self.assertEqual(entries[side]["status"], "review")
        return movie, side, pending

    def test_review_hint_survives_a_move_but_never_binds_or_follows_a_replacement(self):
        movie, side, pending = self.preview_unbound_subtitle()
        self.assertNotEqual(side, pending)
        proof = self.action("preflight")
        applied = self.action("apply", "--fingerprint", proof["fingerprint"])

        def preview():
            result = self.action("all", "--baseline-scan", applied["baseline_scan"])
            self.assertTrue(result["verification"]["ok"])
            report = read(self.state / "review.json")["items"][pending]
            self.assertEqual(report["target"], pending)
            return report

        item = preview()
        self.assertEqual(item["possible_video_targets"], [movie])
        self.assertIn("尚未绑定", item["check"])
        self.assertIn("上次", item["check"])
        self.assertEqual(read(self.state / "changes.json")["changes"], {})
        self.assertEqual(
            read(self.state / "projected/review.json")["items"][pending]["possible_video_targets"],
            [movie],
        )
        video = self.root / movie
        prior = video.stat()
        replacement = self.base / "replacement"
        replacement.write_bytes(b"x" * prior.st_size)
        os.utime(replacement, ns=(prior.st_atime_ns, prior.st_mtime_ns))
        replacement.replace(video)
        self.assertNotEqual(video.stat().st_ino, prior.st_ino)
        self.assertEqual(preview()["possible_video_targets"], [])
        video.unlink()
        self.assertEqual(preview()["possible_video_targets"], [])

    def test_in_place_review_retains_a_hint_only_while_the_subtitle_is_unchanged(self):
        (self.root / "_Review").write_text("occupied")
        movie, side, pending = self.preview_unbound_subtitle()
        self.assertEqual(side, pending)

        def check_hint(expected):
            for folder in (self.state, self.state / "projected"):
                item = read(folder / "review.json")["items"][side]
                self.assertEqual(item["possible_video_targets"], expected)
                self.assertEqual(item["target"], side)

        check_hint([movie])
        proof = self.action("preflight")
        applied = self.action("apply", "--fingerprint", proof["fingerprint"])
        self.action("all", "--baseline-scan", applied["baseline_scan"])
        check_hint([movie])
        (self.root / side).write_text("a different subtitle")
        self.action("all", "--baseline-scan", applied["baseline_scan"])
        check_hint([])
        self.assertEqual(read(self.state / "changes.json")["changes"], {})

    def test_apply_requires_explicit_confirmation_and_current_preview(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["apply", "--config", str(self.config)])
        self.assertIn("preflight", self.action("apply", "--fingerprint", "f" * 64, code=2))
        proof = self.action("preflight")
        self.assertIn("fingerprint", self.action("apply", "--fingerprint", "f" * 64, code=2))
        write(self.state / "selections.json", {})
        self.assertIn("selections", self.action("apply", "--fingerprint", proof["fingerprint"], code=2))
        self.assertEqual(self.files(), self.before)
        self.assertEqual(self.action("status")["state"], "empty")

    def test_live_source_drift_refuses_before_first_move(self):
        proof = self.action("preflight")
        extra = self.root / "late.mkv"
        extra.touch()
        self.assertIn(
            "verification", self.action("apply", "--fingerprint", proof["fingerprint"], code=2)
        )
        extra.unlink()
        self.assertEqual(self.files(), self.before)
        self.assertEqual(self.action("status")["state"], "empty")

    def test_unavailable_queries_never_turn_into_a_mass_move(self):
        for cache in (self.state / "cache").iterdir():
            cache.unlink()
        self.assertGreater(self.action("all")["unavailable"], 0)
        self.assertIn("unavailable", self.action("preflight", code=2))
        self.assertEqual(self.files(), self.before)

    def test_same_episode_quality_decision_survives_apply_and_increment(self):
        from tests.test_selection import probe

        original = "_Incoming/Night.Ferry.S01E01.mkv"
        extra = "_Incoming/Night.Ferry.S01E01.720p.mkv"
        (self.root / extra).parent.mkdir(exist_ok=True)
        (self.root / original).write_bytes(b"first")
        (self.root / extra).write_bytes(b"second")
        self.config.write_text(self.config.read_text() + "best_version = true\n")
        technical = {original: probe(1920, seconds=2400), extra: probe(1280, seconds=2400)}
        with (
            patch("reelnester.probe.measure", return_value=technical),
            patch("reelnester.probe.measure_quality", return_value=technical),
        ):
            result = self.action("all")
        self.assertTrue(result["verification"]["ok"])
        self.assertEqual(result["stats"]["version_groups"], 1)
        plan = read(self.state / "plan.json")
        self.assertIn(original, plan["selections"])
        self.assertEqual(plan["entries"][extra]["status"], "duplicate")
        self.assertEqual(plan["entries"][extra]["winner"], original)
        self.assertEqual(plan["selections"], read(self.state / "selections.json")["groups"])
        with (
            patch("reelnester.probe.measure", side_effect=AssertionError),
            patch("reelnester.probe.measure_quality", side_effect=AssertionError),
        ):
            proof = self.action("preflight")
            applied = self.action("apply", "--fingerprint", proof["fingerprint"])
        self.assertTrue(applied["ok"])
        self.assertEqual((self.root / plan["entries"][extra]["target"]).read_bytes(), b"second")
        with (
            patch("reelnester.probe.measure", return_value={}),
            patch("reelnester.probe.measure_quality", return_value={}),
        ):
            next_run = self.action("all", "--baseline-scan", applied["baseline_scan"])
        self.assertTrue(next_run["verification"]["ok"])
        self.assertEqual(next_run["stats"]["proposed_moves"], 0)

    def test_ssh_transport_sends_no_secrets_and_matches_native_execution(self):
        import subprocess
        import sys

        proc = subprocess.run

        def intercept(command, *, input, **kwargs):
            self.assertEqual(command[-3:], ["--", "example.org", "python3 -B -"])
            self.assertNotIn(b"ACCESS_TOKEN", input)
            self.assertNotIn(b"secrets.enc.yaml", input)
            return proc([sys.executable, "-B", "-"], input=input, **kwargs)

        self.config.write_text(
            f'state = "preview"\nroot = {json.dumps(str(self.root))}\nhost = "example.org"\n'
        )
        with patch("subprocess.run", side_effect=intercept):
            self.assertTrue(self.action("all")["verification"]["ok"])
            proof = self.action("preflight")
            result = self.action("apply", "--fingerprint", proof["fingerprint"])
            self.assertEqual(self.action("status")["state"], "applied")
            self.assertEqual(result["verified_files"], 4)
            self.action("rollback", "--run-id", result["run_id"])
            self.assertEqual(self.files(), self.before)

    def test_postflight_is_never_the_default_fetch_and_rollback_retires_baseline(self):
        from reelnester import inventory, repository

        proof = self.action("preflight")
        result = self.action("apply", "--fingerprint", proof["fingerprint"])
        with repository.catalog_db(self.state / "catalog.sqlite") as db:
            self.assertEqual(inventory.load(db)["scan_id"], self.demo["scan_id"])
        self.action("rollback", "--run-id", result["run_id"])
        self.assertIn(
            "rolled back", self.action("scan", "--baseline-scan", result["baseline_scan"], code=2)
        )

    def test_postflight_failure_cannot_promote_a_changed_library(self):
        from reelnester import execution, inventory, repository

        proof = self.action("preflight")
        dispatch = execution._dispatch

        def drift(*args, **kwargs):
            value = dispatch(*args, **kwargs)
            (self.root / "late.mkv").touch()
            return value

        with patch("reelnester.execution._dispatch", side_effect=drift):
            self.assertIn(
                "inventory size", self.action("apply", "--fingerprint", proof["fingerprint"], code=2)
            )
        with repository.catalog_db(self.state / "catalog.sqlite") as db:
            self.assertEqual(inventory.load(db)["scan_id"], self.demo["scan_id"])
            self.assertEqual(db.execute("SELECT count(*) FROM applied_baselines").fetchone()[0], 0)
        (self.root / "late.mkv").unlink()
        run_id = self.action("status")["run_id"]
        self.assertTrue(self.action("resume", "--run-id", run_id)["ok"])

    def test_new_hold_invalidates_preflight(self):
        from reelnester.catalog import fingerprint

        proof = self.action("preflight")
        movie = next(p for p in self.before if p.endswith(".mp4"))
        row = read(self.state / "index.json")["rows"][movie]
        write(
            self.base / "holds.json",
            {movie: dict(fingerprint=fingerprint(row), source="recheck", hold=True)},
        )
        self.config.write_text(self.config.read_text() + 'corrections = "holds.json"\n')
        self.assertIn("corrections", self.action("apply", "--fingerprint", proof["fingerprint"], code=2))
        self.assertEqual(self.files(), self.before)
        self.assertEqual(self.action("status")["state"], "empty")

    def test_rejected_corrections_use_the_reviewed_media_kind_in_instructions(self):
        from reelnester.catalog import fingerprint

        rows = read(self.state / "index.json")["rows"]
        movie = "_Incoming/Box/Leaf/Blue.Observatory.2020.mp4"
        episode = "_Incoming/Night.Ferry.S01E01.mkv"
        refs = {
            movie: dict(kind="tv", id=901, season=1, episode=2),
            episode: dict(kind="movie", id=902, edition="Extended", minutes=95),
        }
        for path, ref in refs.items():
            ref.update(fingerprint=fingerprint(rows[path]), source="checked title card")
        write(self.base / "corrections.json", refs)
        self.config.write_text(self.config.read_text() + 'corrections = "corrections.json"\n')
        self.assertTrue(self.action("all")["verification"]["ok"])
        items = read(self.state / "review.json")["items"]
        projected = read(self.state / "projected/review.json")["items"]
        for path, reason, instruction in (
            (movie, "季集号超出 TMDB 范围", "分集编号"),
            (episode, "发行版本片长无法核实", "电影编号"),
        ):
            with self.subTest(path=path):
                self.assertEqual(items[path]["reason"], reason)
                self.assertIn(instruction, items[path]["check"])
                self.assertIn(instruction, projected[items[path]["target"]]["check"])
        self.assertEqual(self.files(), self.before)

    def test_recovery_rejects_wrong_state_before_moving_anything(self):
        proof = self.action("preflight")
        result = self.action("apply", "--fingerprint", proof["fingerprint"])
        after = self.files()
        self.config.write_text('state="wrong"\nroot="preview/sample-media"\n')
        self.assertIn("catalog", self.action("rollback", "--run-id", result["run_id"], code=2))
        self.assertEqual(self.files(), after)
        self.assertEqual(self.action("status")["state"], "applied")

    def test_rechecking_a_finished_run_preserves_first_verified_snapshot(self):
        proof = self.action("preflight")
        result = self.action("apply", "--fingerprint", proof["fingerprint"])
        directory = self.state / "execution" / result["run_id"]
        before = (directory / "index.json").read_bytes()
        os.utime(self.root / next(iter(result["created"])), (5, 5))
        again = self.action("resume", "--run-id", result["run_id"])
        self.assertEqual(again, result)
        self.assertEqual((directory / "index.json").read_bytes(), before)
        self.config.write_text(
            self.config.read_text()
            + f'corrections = "preview/execution/{result["run_id"]}/corrections.json"\n'
        )
        self.assertTrue(
            self.action("all", "--baseline-scan", result["baseline_scan"])["verification"]["ok"]
        )

    def test_failed_reversal_leaves_a_visible_pending_state(self):
        proof = self.action("preflight")
        result = self.action("apply", "--fingerprint", proof["fingerprint"])
        with patch("reelnester.worker.os.rename", side_effect=OSError("interrupted")):
            self.assertIn("interrupted", self.action("rollback", "--run-id", result["run_id"], code=2))
        pending = read(self.state / "execution.json")
        self.assertFalse(pending["ok"])
        self.assertEqual(pending["action"], "rollback")
        self.assertEqual(self.action("status")["state"], "reverse")
        self.assertTrue(self.action("rollback", "--run-id", result["run_id"])["ok"])

    def test_unchanged_hold_is_inherited_unless_explicitly_replaced(self):
        from reelnester.catalog import fingerprint

        initial = self.config.read_text()
        movie = next(p for p in self.before if p.endswith(".mp4"))
        row = read(self.state / "index.json")["rows"][movie]
        hold = dict(fingerprint=fingerprint(row), source="inspected sample", hold=True)
        write(self.base / "holds.json", {movie: hold})
        self.config.write_text(initial + 'corrections = "holds.json"\n')
        self.assertTrue(self.action("all")["verification"]["ok"])
        target = read(self.state / "plan.json")["entries"][movie]["target"]
        proof = self.action("preflight")
        result = self.action("apply", "--fingerprint", proof["fingerprint"])
        self.config.write_text(initial)
        args = ["--baseline-scan", result["baseline_scan"]]
        review = self.action("all", *args)
        self.assertEqual(review["stats"]["proposed_moves"], 0)
        self.assertIn(target, read(self.state / "review.json")["items"])
        self.assertEqual(read(self.state / "evidence.json")["facts"]["corrections"], {target: hold})
        self.assertEqual(self.action("preflight")["files"], 0)
        self.config.write_text(initial + 'corrections = "holds.json"\n')
        write(self.base / "holds.json", {})
        released = self.action("all", *args)
        self.assertEqual(released["stats"]["proposed_moves"], 1)

    def test_recovery_rejects_access_through_different_connection_alias(self):
        from reelnester.execution import _dispatch

        proof = self.action("preflight")
        result = self.action("apply", "--fingerprint", proof["fingerprint"])
        after = self.files()
        self.config.write_text(
            f'state="preview"\nroot={json.dumps(str(self.root))}\nhost="example.org"\n'
        )

        def same_volume(source, action, **kw):
            from reelnester.inventory import Source

            return _dispatch(Source(source.root), action, **kw)

        with patch("reelnester.execution._dispatch", side_effect=same_volume):
            self.assertIn(
                "source changed", self.action("rollback", "--run-id", result["run_id"], code=2)
            )
        self.assertEqual(after, self.files())
