"""Exercise the boundary between private, offline comparisons and real planning."""

import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import batch_review, cli, demo, execution, inventory, pipeline
from reelnester.io import read, write
from tests.test_disc_workflow import BLURAY, movie

TV = "_Incoming/Night.Ferry.S01E01.mkv"
SUB = "_Incoming/Night.Ferry.S01E01.en.srt"
MOVIE = "_Incoming/Box/Leaf/Blue.Observatory.2020.mp4"
UNKNOWN = "_Incoming/Box/Leaf/Unknown.mkv"


class BatchReviewTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.base)))
        self.enterContext(patch("reelnester.providers.Store._json", side_effect=AssertionError))
        self.state = self.base / "state"
        self.settings = demo.prepare(self.state)
        self.media = Path(self.settings.root)
        self.config = self.base / "library.toml"
        self.config.write_text('state="state"\nroot="state/sample-media"\n')
        self.decisions = self.base / "local.json"
        self.load()

    def load(self):
        self.preview = pipeline.run("all", self.settings)
        self.assertTrue(self.preview["verification"]["ok"])
        self.plan = read(self.state / "plan.json")
        self.evidence = read(self.state / "evidence.json")
        self.index = read(self.state / "index.json")
        _, _, self.groups = batch_review._base(self.index, self.evidence)
        self.ids = {m["source"]: g["id"] for g in self.groups for m in g["members"]}

    def invoke(self, *args, expected=0):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = cli.main(["batch-review", "--config", str(self.config), *map(str, args)])
        self.assertEqual(code, expected, err.getvalue() or out.getvalue())
        if code == 2:
            self.assertFalse(out.getvalue())
            return err.getvalue()
        return json.loads(out.getvalue())

    def choose(self, actions, *, plan_id=None, expected=0):
        choices = {self.ids[p]: action for p, action in actions.items()}
        write(
            self.decisions,
            dict(schema=1, plan_id=plan_id or self.plan["plan_id"], actions=choices),
        )
        return self.invoke("--decisions", self.decisions, expected=expected)

    def test_change_at_final_revision_check_refreshes_from_last_active_plan(self):
        publish = pipeline.publish_revision

        def change(*args):
            (self.media / SUB).write_text("changed during batch review")
            return publish(*args)

        with patch.object(pipeline, "publish_revision", side_effect=change):
            report = self.choose({TV: "confirm", MOVIE: "hold"}, expected=1)
        self.assertTrue(report["invalidated"])
        self.assertEqual(report["live_changes"]["changed"], [SUB])
        self.assertEqual(report["previous_plan_id"], self.plan["plan_id"])
        self.assertEqual(report["plan_id"], read(self.state / "plan.json")["plan_id"])
        self.assertEqual((report["confirmed"], report["held"]), (0, 0))

    def test_changed_attachment_with_same_size_and_mtime_invalidates_the_whole_batch(self):
        self.invoke()
        previous = execution.run("preflight", self.settings)
        source = self.media / SUB
        st = source.stat()
        source.rename(self.base / "old")
        source.touch()
        os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertNotEqual(source.stat().st_ino, st.st_ino)
        report = self.choose({TV: "confirm", MOVIE: "hold"}, expected=1)
        self.assertTrue(report["invalidated"])
        self.assertTrue(report["verification"]["ok"])
        self.assertEqual(report["live_changes"]["changed"], [SUB])
        self.assertIn(SUB, report["changes"])
        self.assertNotEqual(report["plan_id"], self.plan["plan_id"])
        self.assertEqual((report["confirmed"], report["held"]), (0, 0))
        self.assertNotIn("batch_review", read(self.state / "plan.json"))
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            execution.run("apply", self.settings, fingerprint=previous["fingerprint"])

    def test_occupied_destination_recomputes_conflicts_and_removes_an_applied_hold(self):
        reviewed = self.choose({TV: "hold", MOVIE: "confirm"})
        occupied = self.media / self.plan["entries"][TV]["target"]
        occupied.parent.mkdir(parents=True)
        occupied.write_bytes(b"protected")
        current = self.choose({TV: "confirm"}, plan_id=reviewed["plan_id"], expected=1)
        self.assertTrue(current["invalidated"])
        self.assertIn(TV, current["changes"])
        self.assertEqual(current["changes"][TV]["before"], TV)
        self.assertEqual(occupied.read_bytes(), b"protected")
        self.assertNotIn("batch_review", read(self.state / "plan.json"))

    def test_probe_change_invalidates_choices_in_both_directions(self):
        original = self.config.read_text()
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                self.settings = replace(self.settings, probe=not enabled)
                self.load()
                self.config.write_text(original + f"probe={str(enabled).lower()}\n")
                report = self.choose({TV: "confirm"}, expected=1)
                self.assertTrue(report["invalidated"])
                self.assertEqual(report["confirmed"], 0)
                self.assertEqual(bool(read(self.state / "streams.json")), enabled)

    def test_probe_is_implicit_with_version_selection(self):
        self.settings = replace(self.settings, best_version=True)
        self.load()
        with self.config.open("a") as stream:
            stream.write("best_version=true\nprobe=true\n")
        self.assertEqual(self.choose({TV: "confirm"})["confirmed"], 1)

    def test_changing_the_probe_mirror_retires_the_old_decisions(self):
        other = self.base / "other"
        other.mkdir()
        self.settings = replace(self.settings, probe=True, probe_root=self.media)
        self.load()
        with self.config.open("a") as stream:
            stream.write('probe=true\nprobe_root="other"\n')
        report = self.choose({TV: "confirm"}, expected=1)
        self.assertTrue(report["invalidated"])
        self.assertEqual(report["confirmed"], 0)
        self.assertNotEqual(report["plan_id"], self.plan["plan_id"])

    def test_removing_the_baseline_drops_the_whole_review(self):
        self.settings = replace(self.settings, baseline_scan=self.index["scan_id"])
        self.load()
        original = self.config.read_text()
        self.config.write_text(original + f'baseline_scan="{self.settings.baseline_scan}"\n')
        self.assertEqual(self.choose({TV: "hold"})["held"], 1)
        self.config.write_text(original)
        with self.assertRaisesRegex(ValueError, "baseline"):
            execution.run("preflight", replace(self.settings, baseline_scan=""))
        report = self.invoke(expected=1)
        self.assertTrue(report["invalidated"])
        self.assertEqual(report["held"], 0)
        self.assertEqual(read(self.state / "index.json")["baseline_run"], "")

    def test_policy_change_refreshes_the_plan_without_reusing_a_decision(self):
        self.invoke()
        with self.config.open("a") as stream:
            stream.write('naming="plex-v1"\n')
        report = self.choose({TV: "hold"}, expected=1)
        self.assertTrue(report["invalidated"])
        self.assertIn(TV, report["changes"])
        self.assertEqual(read(self.state / "plan.json")["naming"], "plex-v1")
        self.assertEqual(report["held"], 0)

    def test_undo_import_with_an_empty_replacement_restores_original_plan_not_authorization(self):
        original = (self.state / "review.html").read_bytes()
        proof = execution.run("preflight", self.settings)
        self.assertEqual(self.invoke()["groups"], 3)
        self.assertEqual(original, (self.state / "review.html").read_bytes())
        reviewed = self.choose({TV: "hold", UNKNOWN: "confirm"})
        selected = read(self.state / "plan.json")
        self.assertEqual(selected["batch_review"]["base_evidence_id"], self.plan["evidence_id"])
        self.assertEqual(selected["stats"]["proposed_moves"], 2)
        self.assertEqual(selected["entries"][MOVIE], self.plan["entries"][MOVIE])
        self.assertEqual(selected["entries"][UNKNOWN]["status"], "review")
        self.assertEqual(selected["entries"][UNKNOWN]["review_action"]["action"], "confirm")
        self.assertEqual(self.invoke()["plan_id"], reviewed["plan_id"])
        self.assertIn("stale", self.invoke("--decisions", self.decisions, expected=2))
        cleared = self.choose({}, plan_id=reviewed["plan_id"])
        self.assertEqual(cleared["plan_id"], self.plan["plan_id"])
        self.assertEqual(read(self.state / "plan.json"), self.plan)
        self.assertEqual(original, (self.state / "review.html").read_bytes())
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            execution.run("apply", self.settings, fingerprint=proof["fingerprint"])

    def test_replaying_reviewed_evidence_after_all_does_not_restore_preflight(self):
        self.choose({TV: "hold"})
        reviewed = read(self.state / "plan.json")
        proof = execution.run("preflight", self.settings)
        pipeline.run("all", self.settings)
        self.assertNotIn("batch_review", read(self.state / "plan.json"))
        pipeline.run("dry-run", self.settings, evidence_id=reviewed["evidence_id"])
        self.assertEqual(read(self.state / "plan.json"), reviewed)
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            execution.run("apply", self.settings, fingerprint=proof["fingerprint"])
        self.assertTrue((self.media / MOVIE).is_file())

    def test_switching_to_reviewed_evidence_also_cancels_the_original_proof(self):
        self.choose({TV: "hold"})
        reviewed = read(self.state / "plan.json")
        pipeline.run("dry-run", self.settings, evidence_id=self.plan["evidence_id"])
        proof = execution.run("preflight", self.settings)
        pipeline.run("dry-run", self.settings, evidence_id=self.plan["evidence_id"])
        self.assertEqual(read(self.state / "preflight.json"), proof)
        pipeline.run("dry-run", self.settings, evidence_id=reviewed["evidence_id"])
        self.assertIsNone(read(self.state / "preflight.json")["fingerprint"])

    def test_legacy_preflight_also_expires_on_removing_reviewed_evidence(self):
        self.choose({TV: "hold"})
        proof = execution.run("preflight", self.settings)
        prior = {key: proof[key] for key in ("plan_id", "scan_id", "fingerprint")}
        write(self.state / "preflight.json", prior)
        pipeline.run("all", self.settings)
        self.assertIsNone(read(self.state / "preflight.json")["fingerprint"])

    def test_cannot_move_an_unidentified_item_by_editing_the_download(self):
        data = dict(schema=1, plan_id=self.plan["plan_id"], actions={self.ids[UNKNOWN]: "hold"})
        for request in (
            dict(data, schema=True),
            dict(data, target="Movies/Override.mkv"),
            dict(data, actions={"a" * 64: "confirm"}),
            dict(data, actions={self.ids[TV]: ["confirm"]}),
            dict(data, actions={self.ids[UNKNOWN]: "move"}),
            dict(data, actions={TV: "hold"}),
            dict(data, actions=None),
        ):
            with self.subTest(request=request):
                write(self.decisions, request)
                self.invoke("--decisions", self.decisions, expected=2)
                self.assertEqual(read(self.state / "plan.json"), self.plan)
        self.decisions.write_text(json.dumps(data)[:-1] + ',"actions":{}}')
        self.assertIn("duplicate", self.invoke("--decisions", self.decisions, expected=2))

    def test_remote_review_requires_separate_authorization_before_any_ssh_read(self):
        remote = replace(self.settings, host="synthetic-server")
        with patch.object(inventory, "_remote", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "allow-ssh"):
                batch_review.command(remote)
        self.assertFalse((self.state / "batch.html").exists())

    def test_never_replace_a_linked_report_or_accept_it_as_a_decision_file(self):
        sentinel = self.base / "untouched"
        sentinel.write_text("prior")
        page = self.state / "batch.html"
        page.symlink_to(sentinel)
        self.invoke(expected=2)
        self.assertEqual(sentinel.read_text(), "prior")
        page.unlink()
        self.invoke()
        self.invoke("--decisions", page, expected=2)
        self.assertEqual(read(self.state / "plan.json"), self.plan)

    def test_complete_disc_hold_with_empty_directories_has_no_partial_moves(self):
        root = self.media / "_Incoming/July (2020)"
        for relative in BLURAY:
            item = root / relative
            item.parent.mkdir(parents=True, exist_ok=True)
            item.write_text(relative)
        (root / "BDMV/BACKUP").mkdir()
        (root / "movie.nfo").write_text(movie("July", 701))
        self.load()
        self.assertTrue(self.plan["disc_dirs"])
        report = self.choose({"_Incoming/July (2020)/movie.nfo": "hold"})
        self.assertTrue(report["verification"]["review_retained"])
        held = read(self.state / "plan.json")
        self.assertFalse(held.get("disc_dirs"))
        self.assertFalse(any("July" in path for path in held["create_dirs"]))
        for path, entry in held["entries"].items():
            if "July" in path:
                self.assertEqual(entry["target"], path)
        self.assertEqual(held["stats"]["proposed_moves"], 4)
