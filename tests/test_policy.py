"""Bind authorization to frozen input, explicit scope, labels and all replayed controls."""

import os
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import (
    batch_review,
    demo,
    execution,
    inventory,
    pipeline,
    policy,
    policy_compare,
    repository,
)
from reelnester.io import read, write
from reelnester.naming import TAGS
from tests.test_batch_review import MOVIE, SUB, TV, UNKNOWN
from tests.test_disc_workflow import BLURAY, movie


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.base)))
        self.enterContext(patch("reelnester.providers.Store._json", side_effect=AssertionError))
        self.enterContext(patch("reelnester.probe.measure", return_value={}))
        self.state = self.base / "state"
        self.settings = replace(demo.prepare(self.state), best_version=True)
        self.root = Path(self.settings.root)
        for p in self.root.rglob("*"):
            if p.is_file():
                p.write_bytes(p.name.encode())
        self.rules = self.base / "rules.toml"
        self.truth = self.base / "truth.json"
        self.rule()
        self.control = self.scan()

    def rule(self, template="plex-v1", *, version="1.0", key="tv/901"):
        self.rules.write_text(
            f'schema=1\nversion="{version}"\nscope=["{key}"]\n'
            f'preference="picture"\ntemplate="{template}"\n'
        )

    def scan(self):
        report = pipeline.run("all", self.settings)
        self.assertTrue(report["verification"]["ok"])
        return self.read_plan()

    def read_plan(self):
        return read(self.state / "plan.json")

    def trial(self, **options):
        return policy.command(self.settings, rules=self.rules, **options)

    def enable(self, **options):
        proposal = self.trial(**options)
        self.assertTrue(proposal["ok"])
        active = self.trial(**options, enable=proposal["fingerprint"])
        self.assertTrue(active["enabled"])
        self.assertEqual(active["plan_id"], proposal["candidate_id"])
        self.assertEqual(self.read_plan()["plan_id"], active["plan_id"])
        return self.read_plan()

    def revert(self, plan):
        restored = policy.command(self.settings, revert=plan["plan_id"])
        self.assertTrue(restored["reverted"])
        self.assertTrue(restored["ok"])
        self.assertEqual(self.read_plan(), self.control)

    def test_all_presets_are_scoped_and_reversible_including_companions(self):
        for name, tag in TAGS.items():
            with self.subTest(name=name):
                self.rule(name)
                active = self.enable()
                for p in (TV, SUB):
                    self.assertIn(tag % 901, active["entries"][p]["target"])
                for p in (MOVIE, UNKNOWN):
                    self.assertEqual(active["entries"][p], self.control["entries"][p])
                self.assertEqual(active["entries"][SUB]["related"], TV)
                self.assertNotIn("batch_review", active)
                self.assertTrue(execution.run("preflight", self.settings)["fingerprint"])
                self.revert(active)
                self.assertIsNone(read(self.state / "preflight.json")["fingerprint"])

    def test_trial_does_not_publish_or_retire_preflight_and_cannot_be_replayed_as_activation(self):
        proof = execution.run("preflight", self.settings)
        before = {p: p.read_bytes() for p in self.state.glob("*.json")}
        a = self.trial()
        b = self.trial()
        self.assertEqual(a, b)
        self.assertEqual(before, {p: p.read_bytes() for p in self.state.glob("*.json")})
        self.assertGreater(read(Path(a["report"]))["snapshots"][0]["unlabelled"], 0)
        with repository.catalog_db(self.state / "catalog.sqlite") as db:
            with self.assertRaisesRegex(ValueError, "unknown plan"):
                repository.load_plan(db, a["candidate_id"])
        active = self.enable()
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            execution.run("apply", self.settings, fingerprint=proof["fingerprint"])
        self.assertEqual(pipeline.run("dry-run", self.settings)["plan_id"], active["plan_id"])
        self.revert(active)
        self.assertEqual(pipeline.run("dry-run", self.settings)["plan_id"], self.control["plan_id"])
        with self.assertRaisesRegex(ValueError, "inactive policy"):
            pipeline.run("dry-run", self.settings, evidence_id=active["evidence_id"])
        self.assertEqual(self.read_plan(), self.control)

    def test_stale_report_rules_history_labels_or_source_never_replace_the_active_plan(self):
        old = self.control
        (self.root / MOVIE).write_bytes(b"new movie")
        self.control = self.scan()
        args = dict(history=[old["plan_id"]])
        offer = self.trial(**args)
        fingerprint = offer["fingerprint"]
        with self.assertRaisesRegex(ValueError, "stale"):
            self.trial(enable=fingerprint)
        with self.assertRaisesRegex(ValueError, "once"):
            self.trial(history=[old["plan_id"]] * 2)
        write(self.truth, dict(schema=1, plans={old["plan_id"]: {SUB: dict(related=TV)}}))
        with self.assertRaisesRegex(ValueError, "stale"):
            self.trial(enable=fingerprint, truth=self.truth, **args)
        self.rule(version="1.1")
        with self.assertRaisesRegex(ValueError, "stale"):
            self.trial(enable=fingerprint, **args)
        self.rule()
        Path(offer["page"]).write_text("preview from a different trial")
        with self.assertRaisesRegex(ValueError, "stale"):
            self.trial(enable=fingerprint, **args)
        self.trial(**args)
        write(Path(offer["report"]), {"ok": True})
        with self.assertRaisesRegex(ValueError, "stale"):
            self.trial(enable=fingerprint, **args)
        self.trial(**args)
        (self.root / SUB).write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.trial(enable=fingerprint, **args)
        self.assertEqual(self.read_plan(), self.control)

    def change_during_last_check(self, submit, active, candidate=None):
        execution.run("preflight", self.settings)
        files = {
            p: p.read_bytes()
            for p in self.state.rglob("*")
            if p.suffix in {".html", ".json"} and p.is_file()
        }
        publish = pipeline.publish_revision

        def change(*args):
            (self.root / SUB).write_text("changed during final verification")
            return publish(*args)

        with patch.object(pipeline, "publish_revision", side_effect=change) as revision:
            result = submit()
        revision.assert_called_once()
        self.assertFalse(result["ok"])
        self.assertFalse(result.get("enabled", result.get("reverted")))
        self.assertEqual(result["verification"]["live"]["changed"], [SUB])
        self.assertEqual(self.read_plan(), active)
        self.assertEqual(result["plan_id"], active["plan_id"])
        for path, data in files.items():
            self.assertEqual(path.read_bytes(), data, path.name)
        if candidate:
            with repository.catalog_db(self.state / "catalog.sqlite") as db:
                with self.assertRaisesRegex(ValueError, "unknown plan"):
                    repository.load_plan(db, candidate)
        with self.assertRaisesRegex(ValueError, "live verification failed"):
            execution.run("preflight", self.settings)

    def test_failed_final_check_does_not_activate_or_record_the_candidate(self):
        trial = self.trial()
        self.change_during_last_check(
            lambda: self.trial(enable=trial["fingerprint"]), self.control, trial["candidate_id"]
        )

    def test_failed_final_check_does_not_revert_the_active_policy(self):
        active = self.enable()
        self.change_during_last_check(
            lambda: policy.command(self.settings, revert=active["plan_id"]), active
        )

    def test_unknown_template_cannot_write_and_ssh_needs_read_authorization(self):
        self.rule("../{title}")
        with self.assertRaisesRegex(ValueError, "template"):
            self.trial()
        self.assertFalse((self.state / "policy").exists())
        with patch.object(inventory, "_remote", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "allow-ssh"):
                policy.command(replace(self.settings, host="sample"), rules=self.rules)
        self.rule()
        outside = self.base / "unrelated"
        outside.mkdir()
        (self.state / "policy").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "state output is a symbolic link"):
            self.trial()
        self.assertFalse(list(outside.iterdir()))

    def test_occupied_template_target_is_not_reported_as_an_attachment_reassignment(self):
        (self.root / "TV Shows/NIGHT Ferry (2019) {tmdb-901}").mkdir(parents=True)
        self.control = self.scan()
        offer = self.trial()
        self.assertFalse(offer["ok"])
        problems = read(Path(offer["report"]))["snapshots"][0]["blockers"]
        self.assertCountEqual(
            [(b["source"], b["code"]) for b in problems], [(TV, "destination"), (SUB, "destination")]
        )
        self.assertFalse(self.trial(enable=offer["fingerprint"])["enabled"])
        self.assertEqual(self.read_plan(), self.control)

    def add_disc(self, name, ident):
        root = self.root / f"_Incoming/{name} (2020)"
        for part in BLURAY:
            (root / part).parent.mkdir(parents=True, exist_ok=True)
            (root / part).write_text(part)
        (root / "movie.nfo").write_text(movie(name, ident))

    def test_occupied_standalone_disc_blocks_each_scoped_preference(self):
        self.add_disc("July", 701)
        (self.root / "Movies/July (2020)").mkdir(parents=True)
        self.control = self.scan()
        self.revert(self.enable())
        for preference in ("original", "picture", "space", "compatibility", "language"):
            with self.subTest(preference=preference):
                self.rules.write_text(
                    f'schema=1\nversion="1"\npreference="{preference}"\nscope=["movie/701"]\n'
                    + ('languages=["en"]\n' if preference == "language" else "")
                )
                offer = self.trial()
                self.assertFalse(offer["ok"])
                errors = read(Path(offer["report"]))["snapshots"][0]["blockers"]
                self.assertTrue(any("占用" in row["reason"] for row in errors))
                self.assertFalse(self.trial(enable=offer["fingerprint"])["enabled"])
                self.assertEqual(self.read_plan(), self.control)

    def shared_artwork(self):
        paths = []
        for folder, cut, art in (("X", "", "poster.jpg"), ("Y", ".Extended", "Poster.JPG")):
            release = self.root / f"_Incoming/{folder}/Blue Observatory (2020)"
            release.mkdir(parents=True)
            (release / f"Blue.Observatory.2020{cut}.mkv").write_text(folder)
            (release / art).write_text(folder)
            paths.append((release / art).relative_to(self.root).as_posix())
        (self.root / MOVIE).unlink()
        return paths

    def assert_artwork_blocked(self, paths, **options):
        offer = self.trial(**options)
        self.assertFalse(offer["ok"])
        reports = read(Path(offer["report"]))["snapshots"]
        if options:
            self.assertFalse(reports[0]["blockers"])
        blocked = {b["source"] for b in reports[-1]["blockers"] if b["code"] == "destination"}
        self.assertTrue(set(paths) <= blocked, blocked)
        self.assertFalse(self.trial(**options, enable=offer["fingerprint"])["enabled"])
        self.assertEqual(self.read_plan(), self.control)

    def test_shared_artwork_conflict_blocks_only_its_work_in_current_or_history(self):
        posters = self.shared_artwork()
        self.control = self.scan()
        self.revert(self.enable())
        self.rule(key="movie/902")
        self.assert_artwork_blocked(posters)
        old = self.control["plan_id"]
        (self.root / posters[1]).unlink()
        self.control = self.scan()
        self.assert_artwork_blocked(posters, history=[old])
        active = self.enable()
        self.assertIn("{tmdb-902}/poster.jpg", active["entries"][posters[0]]["target"])
        self.revert(active)

    def test_conflicting_artwork_cannot_be_separated_from_loose_cuts_by_original_priority(self):
        posters = self.shared_artwork()
        self.add_disc("Blue Observatory", 902)
        self.control = self.scan()
        self.rules.write_text('schema=1\nversion="1"\npreference="original"\nscope=["*"]\n')
        self.assert_artwork_blocked(posters)

    def test_competing_season_artwork_is_distinct_from_unbound_files(self):
        season = self.root / "_Incoming/Night Ferry/Season 01"
        season.mkdir(parents=True)
        (self.root / TV).rename(season / Path(TV).name)
        (self.root / SUB).unlink()
        (season / "poster.jpg").write_text("season")
        (self.root / "_Incoming/Box/Leaf/poster.jpg").write_text("unknown")
        self.control = self.scan()
        active = self.enable()
        path = (season / "poster.jpg").relative_to(self.root).as_posix()
        self.assertIn("Season 01/poster.jpg", active["entries"][path]["target"])
        self.revert(active)
        dst = self.root / active["entries"][path]["target"]
        dst.parent.mkdir(parents=True)
        dst.write_text("existing")
        self.control = self.scan()
        self.assert_artwork_blocked([path])

    def test_malformed_or_unbound_labels_are_refused(self):
        valid = dict(work="tv/901", season=1, episode=1, edition="")
        for source, expected in (
            (TV, dict(valid, episode=True)),
            (TV, dict(valid, primary=1)),
            (TV, dict(valid, target="elsewhere")),
            ("absent", valid),
            (SUB, {"related": None}),
            (TV, {"status": "system"}),
            (TV, {}),
        ):
            with self.subTest(source=source, expected=expected):
                write(self.truth, dict(schema=1, plans={self.control["plan_id"]: {source: expected}}))
                with self.assertRaises(ValueError):
                    self.trial(truth=self.truth)
        self.truth.write_text('{"schema":1,"schema":1,"plans":{}}')
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.trial(truth=self.truth)
        self.assertEqual(self.read_plan(), self.control)

    def test_reviewed_decisions_cannot_be_silently_discarded(self):
        active = self.enable()
        index, bundle = read(self.state / "index.json"), read(self.state / "evidence.json")
        _, _, groups = batch_review._base(index, bundle)
        group = next(g for g in groups if any(m["source"] == TV for m in g["members"]))
        request = self.base / "local.json"
        write(request, dict(schema=1, plan_id=active["plan_id"], actions={group["id"]: "hold"}))
        review = batch_review.command(self.settings, decisions=request)
        self.assertEqual(self.read_plan()["entries"][SUB]["target"], SUB)
        with self.assertRaisesRegex(ValueError, "batch review"):
            policy.command(self.settings, revert=review["plan_id"])
        with self.assertRaisesRegex(ValueError, "batch review"):
            self.trial()
        write(request, dict(schema=1, plan_id=review["plan_id"], actions={}))
        self.assertEqual(
            batch_review.command(self.settings, decisions=request)["plan_id"], active["plan_id"]
        )
        self.revert(active)

    def test_mistaken_identity_outside_scope_review_and_owner_are_independent_blockers(self):
        candidate = self.enable()
        forged = deepcopy(candidate)
        entries = forged["entries"]
        entries[TV]["media"]["episode"] = 10
        entries[MOVIE]["target"] = "Movies/Unexpected.mkv"
        entries[SUB]["related"] = MOVIE
        entries[UNKNOWN]["status"] = "move"
        report = policy_compare.compare(
            read(self.state / "index.json"),
            read(self.state / "evidence.json"),
            self.control,
            forged,
            {TV: dict(work="tv/901", season=1, episode=1, edition="")},
        )
        errors = {(e["source"], e["code"]) for e in report["blockers"]}
        self.assertTrue(
            {(TV, "identity"), (TV, "truth"), (MOVIE, "scope"), (SUB, "owner"), (UNKNOWN, "promotion")}
            <= errors
        )

    def test_projected_move_or_lost_review_blocks_activation(self):
        original = pipeline.projection_checks
        for field, value in [
            ("projected_moves", 1),
            ("review_retained", False),
            ("projected_unavailable", 1),
        ]:

            def changed(result, bundle, settings):
                projected, checks = original(result, bundle, settings)
                if "policy" in result.plan:
                    checks[field] = value
                return projected, checks

            with self.subTest(field=field), patch.object(pipeline, "projection_checks", changed):
                offer = self.trial()
                self.assertGreater(offer["blocked"], 0)
                self.assertFalse(self.trial(enable=offer["fingerprint"])["enabled"])
                self.assertEqual(self.read_plan(), self.control)
