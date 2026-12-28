"""The current preview, training evidence and approval must travel together."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import batch_review, cli, demo, execution, pipeline, policy, repository
from reelnester.catalog import fingerprint
from reelnester.io import read, write
from reelnester.providers import cache_name


def episode(i):
    return f"_Incoming/Willow.S01E{i:02d}.mkv"


CONTROL = "_Incoming/Season 1/Willow.S01E06.mkv"
SUB = "_Incoming/Willow.S01E05.zh.srt"
PROOF = '发行册 A · <img src="bad"> & 独立核对'


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch("reelnester.providers.Store._json", side_effect=AssertionError))
        self.state = self.base / "state"
        self.notes = self.base / "manual.json"
        self.settings = replace(demo.prepare(self.state), corrections=self.notes)
        self.root = Path(self.settings.root)
        self.config = self.base / "library.toml"
        self.config.write_text('state="state"\nroot="state/sample-media"\ncorrections="manual.json"\n')
        for p in [*(episode(i) for i in range(2, 6)), SUB, CONTROL]:
            f = self.root / p
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(p.encode())
        for p in self.root.rglob("*"):
            if p.is_file() and not p.stat().st_size:
                p.write_bytes(p.name.encode())

        def cache(*args):
            return self.state / "cache" / cache_name(args)

        detail = read(cache("detail", "tv", 901))
        detail["value"]["seasons"] = {"1": 6}
        write(cache(*detail["key"]), detail)
        season = read(cache("season", 901, 1))
        season["value"] = [
            dict(season["value"][0], episode=i, id=902 + i, name=f"Visit {i}") for i in range(1, 7)
        ]
        write(cache(*season["key"]), season)
        lookup = ("search", "tv", "Willow", "", 1)
        write(cache(*lookup), dict(key=lookup, value=dict(pages=0, items=[])))
        pipeline.run("scan", self.settings)
        rows = read(self.state / "index.json")["rows"]
        write(
            self.notes,
            {
                episode(i): dict(
                    fingerprint=fingerprint(rows[episode(i)]),
                    source=PROOF + str(i),
                    kind="tv",
                    id=901,
                    season=1,
                    episode=i,
                )
                for i in (2, 3)
            },
        )
        report = pipeline.run("all", self.settings)
        self.assertTrue(report["verification"]["ok"], report)
        self.assertFalse(report["unavailable"], read(self.state / "evidence.json")["queries"])
        self.control = self.plan()
        self.truth = self.base / "holdout.json"
        self.labels = {
            episode(4): dict(work="tv/901", season=1, episode=4, edition=""),
            CONTROL: dict(status="review"),
        }
        self.save_labels()
        self.args = ["--example", episode(2), "--truth", str(self.truth)]

    def save_labels(self):
        write(self.truth, dict(schema=1, plans={self.control["plan_id"]: self.labels}))

    def plan(self):
        return read(self.state / "plan.json")

    def call(self, *args, code=0):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            actual = cli.main(["feedback", "--config", str(self.config), *args])
        self.assertEqual(actual, code, err.getvalue() or out.getvalue())
        return json.loads(out.getvalue()) if code != 2 else err.getvalue()

    def enable(self):
        fp = self.call(*self.args)["fingerprint"]
        return self.call(*self.args, "--enable", fp, "--confirm", episode(5))

    def test_trial_without_publication_then_approval_and_revert(self):
        old = execution.run("preflight", self.settings)
        data = self.call(*self.args)
        self.assertFalse(data["enabled"])
        self.assertEqual(self.plan(), self.control)
        self.assertEqual(read(self.state / "preflight.json")["fingerprint"], old["fingerprint"])
        report = read(Path(data["report"]))
        self.assertEqual(set(report["rule"]["sources"]), {episode(2), episode(3)})
        self.assertEqual(report["labels"][episode(4)]["category"], "new_correct")
        self.assertEqual(report["labels"][CONTROL]["category"], "counterexample")
        self.assertEqual(report["unlabelled"], [episode(5)])
        self.assertEqual(report["changes"][SUB]["after"]["related"], episode(5))
        self.assertNotIn(CONTROL, report["changes"])
        page = Path(data["page"]).read_text()
        self.assertNotIn("<img src=", page)
        self.assertIn("&lt;img", page)
        warning = page.split("核对后如何启用")[0]
        for path in (episode(5), SUB):
            self.assertIn(path, warning)
            self.assertIn(report["changes"][path]["after"]["target"], warning)
        with repository.catalog_db(self.state / "catalog.sqlite") as db:
            with self.assertRaisesRegex(ValueError, "unknown plan"):
                repository.load_plan(db, data["candidate_id"])
        active = self.call(*self.args, "--enable", data["fingerprint"], "--confirm", episode(5))
        self.assertTrue(active["enabled"])
        self.assertEqual(active["plan_id"], data["candidate_id"])
        self.assertEqual(read(self.state / "preflight.json")["status"], "superseded")
        new = self.plan()
        self.assertEqual(new["entries"][CONTROL], self.control["entries"][CONTROL])
        self.assertEqual(new["entries"][episode(5)]["media"]["id"], 901)
        self.assertEqual(new["entries"][SUB]["related"], episode(5))
        self.assertTrue(pipeline.run("verify", self.settings, live=True)["ok"])
        execution.run("preflight", self.settings)
        self.assertIn("active", self.call("--revert", self.control["plan_id"], code=2))
        self.assertTrue(self.call("--revert", active["plan_id"])["reverted"])
        self.assertEqual(self.plan(), self.control)
        self.assertEqual(read(self.state / "preflight.json")["status"], "superseded")
        with self.assertRaisesRegex(ValueError, "inactive feedback"):
            pipeline.run("dry-run", self.settings, evidence_id=new["evidence_id"])
        self.assertEqual(pipeline.run("dry-run", self.settings)["plan_id"], self.control["plan_id"])

    def test_bad_holdout_is_visible_and_never_applied_even_with_its_fingerprint(self):
        original = execution.run("preflight", self.settings)
        self.labels[episode(5)] = dict(work="tv/999", season=1, episode=5, edition="")
        self.save_labels()
        trial = self.call(*self.args, code=1)
        report = read(Path(trial["report"]))
        self.assertIn("truth", {row["code"] for row in report["blockers"]})
        self.assertEqual(report["labels"][episode(5)]["category"], "new_error")
        page = Path(trial["page"]).read_text()
        for text in ("已阻断启用", "新增误配 · 1", "正确挡住的反例 · 1", "tv/999"):
            self.assertIn(text, page)
        self.assertIn("原计划　待复核<br>候选　拟移动 · <bdi>tv/901</bdi>", page)
        self.assertNotIn("--enable", page)
        refused = self.call(*self.args, "--enable", trial["fingerprint"], code=1)
        self.assertFalse(refused["enabled"])
        self.assertEqual(self.plan(), self.control)
        self.assertEqual(read(self.state / "preflight.json"), original)
        # Exempting the other work does not turn a missed positive into success.
        args = [*self.args, "--exclude", episode(5), "另一个剧组 <b>"]
        offer = self.call(*args)
        report = read(Path(offer["report"]))
        self.assertEqual(report["labels"][episode(5)]["category"], "unresolved")
        self.assertIn(episode(5), report["rule"]["exceptions"])
        self.assertIn("另一个剧组 &lt;b&gt;", Path(offer["page"]).read_text())
        active = self.call(*args, "--enable", offer["fingerprint"])
        self.assertTrue(active["enabled"])
        for path in (episode(5), SUB):
            self.assertEqual(self.plan()["entries"][path], self.control["entries"][path])

    def test_explicit_approval_requires_fresh_artifacts_labels_and_inputs(self):
        trial = self.call(*self.args)
        fp = trial["fingerprint"]
        for key in ("report", "page"):
            artifact = Path(trial[key])
            artifact.write_text("{}")
            self.assertIn("stale", self.call(*self.args, "--enable", fp, code=2))
            artifact.unlink()
            artifact.symlink_to(self.truth)
            self.assertIn("stale", self.call(*self.args, "--enable", fp, code=2))
            artifact.unlink()
            self.assertEqual(self.call(*self.args), trial)
        self.labels[episode(4)]["primary"] = True
        self.save_labels()
        self.assertIn("stale", self.call(*self.args, "--enable", fp, code=2))
        self.labels[episode(4)].pop("primary")
        self.save_labels()
        self.assertIn(
            "stale",
            self.call(*self.args, "--exclude", episode(5), "跳过", "--enable", fp, code=2),
        )
        notes = read(self.notes)
        notes[episode(2)]["source"] += " 修订"
        write(self.notes, notes)
        self.assertIn("corrections changed", self.call(*self.args, "--enable", fp, code=2))
        self.assertEqual(self.plan(), self.control)

    def test_only_one_correction_is_explained_but_never_proposed(self):
        notes = read(self.notes)
        del notes[episode(3)]
        write(self.notes, notes)
        pipeline.run("all", self.settings)
        self.control = self.plan()
        self.save_labels()
        trial = self.call(*self.args, code=1)
        report = read(Path(trial["report"]))
        self.assertFalse(report["ok"])
        self.assertIsNone(trial["candidate_id"])
        self.assertFalse(report["checks"])
        self.assertFalse(report["changes"])
        self.assertFalse(report["labels"])
        self.assertIn("insufficient", {item["code"] for item in report["blockers"]})
        self.assertIn("未生成候选", Path(trial["page"]).read_text())
        self.assertEqual(self.plan(), self.control)

    def test_no_composition_with_another_approval_or_expired_preflight(self):
        old = execution.run("preflight", self.settings)
        active = self.enable()
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            execution.run("apply", self.settings, fingerprint=old["fingerprint"])
        with self.assertRaisesRegex(ValueError, "feedback"):
            batch_review.command(self.settings)
        with self.assertRaisesRegex(ValueError, "feedback"):
            policy.command(self.settings, revert=active["plan_id"])
        self.assertIn("revert", self.call(*self.args, code=2))
        self.assertEqual(self.plan()["plan_id"], active["plan_id"])
        with self.assertRaisesRegex(ValueError, "review evidence policy"):
            execution.run("preflight", replace(self.settings, web=True))
        current = execution.run("preflight", self.settings)
        self.assertTrue(self.call("--disable", active["plan_id"])["reverted"])
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            execution.run("apply", self.settings, fingerprint=current["fingerprint"])

    def test_no_reviving_an_old_trial_after_refresh(self):
        self.enable()
        active = self.plan()
        execution.run("preflight", self.settings)
        self.assertEqual(pipeline.run("dry-run", self.settings)["plan_id"], active["plan_id"])
        pipeline.run("all", self.settings)
        self.assertNotIn("feedback", self.plan())
        self.assertIsNone(read(self.state / "preflight.json")["fingerprint"])
        with self.assertRaisesRegex(ValueError, "inactive feedback"):
            pipeline.run("dry-run", self.settings, evidence_id=active["evidence_id"])

    def test_malformed_or_unsafe_parameters(self):
        from reelnester import feedback

        with self.assertRaisesRegex(ValueError, "allow-ssh"):
            feedback.command(replace(self.settings, host="test"), example=episode(2), truth=self.truth)
        self.assertIn("truth", self.call("--example", episode(2), code=2))
        self.assertIn("only accepts", self.call("--revert", "stale", "--truth", str(self.truth), code=2))
        self.assertIn("reason", self.call(*self.args, "--exclude", episode(4), "  ", code=2))
        pair = ["--exclude", episode(4), "例外"]
        self.assertIn("duplicate", self.call(*self.args, *pair, *pair, code=2))
        self.assertIn("expected", self.call("--example", CONTROL, "--truth", str(self.truth), code=2))
        (self.state / "feedback").symlink_to(self.base, target_is_directory=True)
        self.assertIn("symbolic link", self.call(*self.args, code=2))
        self.assertEqual(self.plan(), self.control)

    def test_failed_last_live_check_keeps_the_previous_plan(self):
        trial = self.call(*self.args)
        proof = execution.run("preflight", self.settings)
        original = pipeline.publish_revision

        def change(*args):
            (self.root / episode(5)).write_text("changed after trial")
            return original(*args)

        with patch.object(pipeline, "publish_revision", side_effect=change):
            response = self.call(
                *self.args, "--enable", trial["fingerprint"], "--confirm", episode(5), code=1
            )
        self.assertFalse(response["enabled"])
        self.assertEqual(response["verification"]["live"]["changed"], [episode(5)])
        self.assertEqual(self.plan(), self.control)
        self.assertEqual(read(self.state / "preflight.json"), proof)

    def test_real_apply_recovery_does_not_add_permanent_corrections(self):
        files = {
            str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*") if p.is_file()
        }
        self.enable()
        active = self.plan()
        proof = execution.run("preflight", self.settings)
        applied = execution.run("apply", self.settings, fingerprint=proof["fingerprint"])
        try:
            self.assertTrue(applied["ok"])
            for p, data in files.items():
                self.assertEqual((self.root / active["entries"][p]["target"]).read_bytes(), data)
            held = read(self.state / "execution" / applied["run_id"] / "corrections.json")
            self.assertFalse(held)
            self.assertNotIn(episode(5), read(self.notes))
        finally:
            reverted = execution.run("rollback", self.settings, run_id=applied["run_id"])
        self.assertTrue(reverted["ok"])
        self.assertEqual(
            {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*") if p.is_file()},
            files,
        )
        self.assertTrue(self.call("--revert", active["plan_id"])["reverted"])
        self.assertEqual(self.plan(), self.control)

    def rewrite(self, relative):
        import os

        path = self.root / relative
        before = path.stat()
        path.write_bytes(b"!" * before.st_size)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = path.stat()
        self.assertEqual(
            (before.st_ino, before.st_mtime_ns, before.st_size),
            (after.st_ino, after.st_mtime_ns, after.st_size),
        )
        self.assertNotEqual(before.st_ctime_ns, after.st_ctime_ns)

    def test_same_size_restored_time_expires_the_trial_for_every_role(self):
        for path in (episode(2), episode(4), CONTROL, episode(5), SUB):
            with self.subTest(path=path):
                trial = self.call(*self.args)
                self.rewrite(path)
                self.assertIn("stale", self.call(*self.args, "--enable", trial["fingerprint"], code=2))
                self.assertEqual(self.plan(), self.control)

    def test_same_size_restored_time_blocks_both_preflight_and_apply_but_not_revert(self):
        active = self.enable()
        proof = execution.run("preflight", self.settings)
        self.rewrite(episode(5))
        report = pipeline.run("verify", self.settings, live=True)
        self.assertFalse(report["ok"])
        self.assertEqual(report["live"]["changed"], [episode(5)])
        with self.assertRaisesRegex(ValueError, "live verification failed"):
            execution.run("apply", self.settings, fingerprint=proof["fingerprint"])
        with self.assertRaisesRegex(ValueError, "live verification failed"):
            execution.run("preflight", self.settings)
        self.assertTrue((self.root / episode(5)).is_file())
        self.assertTrue(self.call("--revert", active["plan_id"])["reverted"])
        self.assertEqual(self.plan(), self.control)

    def test_whole_report_approval_alone_cannot_promote_unlabelled_episodes(self):
        trial = self.call(*self.args)
        request = [*self.args, "--enable", trial["fingerprint"]]
        self.assertIn("--confirm", self.call(*request, code=2))
        self.assertEqual(self.plan(), self.control)

    def test_confirmations_cover_only_unlabelled_promotions_once(self):
        self.labels[episode(5)] = dict(status="move")
        self.save_labels()
        trial = self.call(*self.args)
        request = [*self.args, "--enable", trial["fingerprint"]]
        self.assertEqual(read(Path(trial["report"]))["confirmation_required"], [episode(5)])
        self.assertIn("--enable", self.call(*self.args, "--confirm", episode(5), code=2))
        for extra in (episode(2), episode(4), episode(5), SUB, CONTROL, "*"):
            with self.subTest(extra=extra):
                self.assertIn(
                    "--confirm", self.call(*request, "--confirm", episode(5), "--confirm", extra, code=2)
                )
                self.assertEqual(self.plan(), self.control)
        approved = self.call(*request, "--confirm", episode(5))
        self.assertTrue(approved["enabled"])
        self.assertEqual(self.plan()["feedback"]["confirmation_required"], [episode(5)])
        self.assertNotIn(episode(5), read(self.state / "evidence.json")["facts"]["corrections"])

    def test_a_full_identity_needs_no_second_confirmation(self):
        self.labels[episode(5)] = dict(work="tv/901", season=1, episode=5, edition="")
        self.save_labels()
        trial = self.call(*self.args)
        self.assertFalse(read(Path(trial["report"]))["confirmation_required"])
        request = [*self.args, "--enable", trial["fingerprint"]]
        self.assertIn("--confirm", self.call(*request, "--confirm", episode(5), code=2))
        self.assertTrue(self.call(*request)["enabled"])

    def test_an_episode_renamed_using_its_season_directory_cannot_be_the_only_negative(self):
        copy = "_Incoming/Season 1/Willow.E02.mkv"
        (self.root / copy).write_bytes((self.root / episode(2)).read_bytes())
        pipeline.run("all", self.settings)
        self.control = self.plan()
        self.labels[copy] = self.labels.pop(CONTROL)
        self.save_labels()
        proof = execution.run("preflight", self.settings)
        trial = self.call(*self.args, code=1)
        report = read(Path(trial["report"]))
        self.assertEqual(report["labels"][copy]["category"], "excluded")
        self.assertTrue({"negative", "overlap"} <= {b["code"] for b in report["blockers"]})
        refused = self.call(
            *self.args, "--enable", trial["fingerprint"], "--confirm", episode(5), code=1
        )
        self.assertFalse(refused["enabled"])
        self.assertEqual(self.plan(), self.control)
        self.assertEqual(read(self.state / "preflight.json"), proof)

    def conflict_preview(self, *paths):
        for path in paths:
            (self.root / path).with_suffix(".nfo").write_text(
                "<episodedetails><season>1</season><episode>3</episode></episodedetails>"
            )
        pipeline.run("all", self.settings)
        self.control = self.plan()
        self.save_labels()

    def filtered_note(self, path, **ref):
        rows = read(self.state / "index.json")["rows"]
        note = dict(fingerprint=fingerprint(rows[path]), source="manual review", **ref)
        write(self.notes, {**read(self.notes), path: note})

    def test_inactive_holds_are_not_independent_negative_labels(self):
        self.conflict_preview(CONTROL)
        self.filtered_note(CONTROL, hold=True)
        pipeline.run("all", self.settings)
        self.assertNotIn(CONTROL, read(self.state / "evidence.json")["facts"]["corrections"])
        trial = self.call(*self.args, code=1)
        report = read(Path(trial["report"]))
        self.assertEqual(report["labels"][CONTROL]["category"], "excluded")
        self.assertTrue({"negative", "overlap"} <= {b["code"] for b in report["blockers"]})
        self.assertEqual(self.plan(), self.control)

    def test_inactive_conflicting_notes_in_scope_and_in_other_containers(self):
        other = str(Path(episode(5)).with_suffix(".mp4"))
        (self.root / other).write_bytes(b"alternate")
        self.conflict_preview(episode(5))
        cases = [
            (episode(5), dict(hold=True)),
            (episode(5), dict(kind="tv", id=902, season=1, episode=5)),
            (episode(5), dict(kind="tv", id=901, season=1, episode=6)),
            (other, dict(hold=True)),
        ]
        original = read(self.notes)
        for path, note in cases:
            with self.subTest(path=path, note=note):
                write(self.notes, original)
                self.filtered_note(path, **note)
                trial = self.call(*self.args, code=1)
                report = read(Path(trial["report"]))
                self.assertIn(("conflict", path), {(b["code"], b["source"]) for b in report["blockers"]})
                self.assertFalse(
                    self.call(*self.args, "--enable", trial["fingerprint"], code=1)["enabled"]
                )
                self.assertEqual(self.plan(), self.control)
                if path == episode(5):
                    self.assertIn(
                        "uncorrected", self.call(*self.args, "--exclude", path, "omit", code=2)
                    )

    def test_filtered_notes_expire_trial_preflight_and_first_apply(self):
        self.conflict_preview(episode(5))
        original = read(self.notes)
        trial = self.call(*self.args)
        self.filtered_note(episode(5), hold=True)
        self.assertIn("stale", self.call(*self.args, "--enable", trial["fingerprint"], code=2))
        write(self.notes, original)
        approved = self.call(*self.args, "--enable", trial["fingerprint"])
        self.assertTrue(approved["enabled"])
        proof = execution.run("preflight", self.settings)
        self.filtered_note(episode(5), hold=True)
        with self.assertRaisesRegex(ValueError, "corrections changed"):
            execution.run("preflight", self.settings)
        with self.assertRaisesRegex(ValueError, "corrections changed"):
            execution.run("apply", self.settings, fingerprint=proof["fingerprint"])
        self.assertTrue((self.root / episode(4)).is_file())
        write(self.notes, original)
        self.assertTrue(self.call("--revert", approved["plan_id"])["reverted"])

    def test_unrelated_inactive_note_is_frozen_but_never_a_training_source(self):
        other = "_Incoming/Season 1/Willow.S01E07.mkv"
        (self.root / other).write_bytes(b"another episode")
        self.conflict_preview(other)
        trial = self.call(*self.args)
        original = read(self.notes)
        self.filtered_note(other, hold=True)
        execution.run("preflight", self.settings)
        self.assertIn("stale", self.call(*self.args, "--enable", trial["fingerprint"], code=2))
        approved = self.enable()
        self.assertTrue(approved["enabled"])
        feedback = self.plan()["feedback"]
        self.assertIn(other, feedback["inactive_corrections"])
        self.assertNotIn(other, feedback["rule"]["sources"])
        self.assertTrue(pipeline.run("verify", self.settings, live=True)["ok"])
        execution.run("preflight", self.settings)
        updated = read(self.notes)
        write(self.notes, original)
        with self.assertRaisesRegex(ValueError, "corrections changed"):
            execution.run("preflight", self.settings)
        write(self.notes, updated)
        self.assertTrue(self.call("--revert", approved["plan_id"])["reverted"])
        self.assertEqual(self.plan(), self.control)

    def test_hold_outside_the_rule_is_still_bound_to_the_approved_file(self):
        hold = "_Incoming/Season 1/Willow.S01E09.mkv"
        (self.root / hold).write_bytes(b"preserve")
        self.conflict_preview(hold)
        self.filtered_note(hold, hold=True)
        approved = self.enable()
        proof = execution.run("preflight", self.settings)
        self.rewrite(hold)
        live = pipeline.run("verify", self.settings, live=True)
        self.assertEqual(live["live"]["changed"], [hold])
        with self.assertRaisesRegex(ValueError, "live verification failed"):
            execution.run("apply", self.settings, fingerprint=proof["fingerprint"])
        self.assertTrue(self.call("--revert", approved["plan_id"])["reverted"])
