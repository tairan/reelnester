"""Only a user-selected work can participate in an offline policy suggestion."""

import json
import os
import shutil
import tomllib
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import demo, execution, extension_policy, inventory, pipeline, policy, policy_compare
from reelnester.io import read
from tests import policy_acceptance as sample
from tests.test_batch_review import MOVIE, SUB, TV
from tests.test_policy_rules import rules


def frozen(state):
    return tuple(read(state / f"{name}.json") for name in ("index", "plan", "evidence"))


def files(base):
    return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in base.rglob("*") if p.is_file()}


class ExtensionPolicyTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.base)))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network")))
        self.enterContext(patch("reelnester.providers.Store._credential", side_effect=AssertionError))
        self.state = self.base / "state"
        self.settings = replace(demo.prepare(self.state), best_version=True)
        self.root = Path(self.settings.root)
        for path in self.root.rglob("*"):
            if path.is_file():
                path.write_bytes(path.name.encode())
        with patch("reelnester.probe.measure", return_value={}):
            self.assertTrue(pipeline.run("all", self.settings)["verification"]["ok"])
        self.inputs = frozen(self.state)
        self.items = [dict(work="tv/901", members=1)]
        self.recipe = rules(scope=["tv/901"], template="plex-v1", version="影院.1")

    def trial(self, **changes):
        return extension_policy.evaluate(
            self.state, *self.inputs, self.items, dict(self.recipe, **changes)
        )

    def test_selection_only_emits_sorted_confirmed_video_counts(self):
        works = ["tv/901", "movie/902"]
        expected = [dict(work="movie/902", members=1), *self.items]
        self.assertEqual(extension_policy.select(*self.inputs, works), expected)
        self.assertEqual(works, ["tv/901", "movie/902"])
        for keys in (None, [], "tv/901", [1], [[]], ["*"], ["tv/0901"], ["movie/901"], ["tv/901"] * 2):
            with self.subTest(keys=keys), self.assertRaises(ValueError):
                extension_policy.select(*self.inputs, keys)

    def test_a_quality_baseline_cannot_have_another_active_rule(self):
        index, plan, bundle = self.inputs
        with self.assertRaises(ValueError):
            extension_policy.select(
                index, plan, {k: v for k, v in bundle.items() if k != "quality"}, ["tv/901"]
            )
        for name in ("policy", "feedback", "batch_review"):
            for p, b in ((dict(plan, **{name: {}}), bundle), (plan, dict(bundle, **{name: {}}))):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    extension_policy.select(index, p, b, ["tv/901"])
        for quality in (
            None,
            {},
            dict(bundle["quality"], policy="unknown"),
            dict(bundle["quality"], rules={}),
        ):
            with self.subTest(quality=quality), self.assertRaises(ValueError):
                extension_policy.select(index, plan, dict(bundle, quality=quality), ["tv/901"])

    def test_multiple_works_require_the_whole_scope(self):
        items = extension_policy.select(*self.inputs, ["tv/901", "movie/902"])
        with self.assertRaises(ValueError):
            extension_policy.evaluate(self.state, *self.inputs, items, self.recipe)
        recipe = dict(self.recipe, scope=["movie/902", "tv/901"])
        result = extension_policy.evaluate(self.state, *self.inputs, items, recipe)
        self.assertEqual(result["blockers"], [])
        self.assertEqual({c["source"] for c in result["changes"]}, {TV, SUB, MOVIE})

    def test_scope_and_canonical_rules_are_checked_before_replay(self):
        with patch.object(policy, "_snapshot", side_effect=AssertionError):
            for changes in (
                dict(scope=["*"]),
                dict(scope=["movie/902"]),
                dict(scope=["movie/902", "tv/901"]),
                dict(schema=True),
                dict(preference="language", languages=["zh"]),
                dict(target="Movies/forged"),
                dict(template="../{title}"),
            ):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    self.trial(**changes)
            for items in (
                None,
                [],
                [None],
                [dict(self.items[0], target=TV)],
                self.items * 2,
                *([dict(self.items[0], members=n)] for n in (True, 1.0, 0, 2)),
            ):
                with self.subTest(items=items), self.assertRaises(ValueError):
                    extension_policy.evaluate(self.state, *self.inputs, items, self.recipe)

    def test_trial_reads_only_cache_and_keeps_the_preflight_and_active_plan(self):
        execution.run("preflight", self.settings)
        self.root.rename(self.base / "offline")
        before = files(self.base)
        inputs = deepcopy(self.inputs)
        original = Path.open

        def cache_only(path, mode="r", *args, **kwargs):
            self.assertEqual(path.parent, self.state / "cache")
            self.assertEqual(mode, "r")
            return original(path, mode, *args, **kwargs)

        with (
            patch.object(Path, "open", cache_only),
            patch.object(inventory, "verify", side_effect=AssertionError),
            patch("sqlite3.connect", side_effect=AssertionError),
            patch("subprocess.Popen", side_effect=AssertionError),
        ):
            result = self.trial()
            self.assertEqual(result, self.trial())
            self.assertEqual(self.trial(template="inherit")["changes"], [])
        self.assertEqual(files(self.base), before)
        self.assertEqual(self.inputs, inputs)
        self.assertEqual(set(result), {"rules", "toml", "changes", "blockers", "replayed"})
        self.assertEqual(json.loads(json.dumps(result)), result)
        self.assertEqual(result["rules"], tomllib.loads(result["toml"]))
        self.assertEqual(result["rules"], self.recipe)
        self.assertIs(result["replayed"], True)
        self.assertEqual(result["blockers"], [])
        self.assertEqual([c["source"] for c in result["changes"]], sorted((TV, SUB)))
        for change in result["changes"]:
            self.assertEqual(set(change), {"source", "before", "after", "reason"})
            self.assertEqual(change["before"], inputs[1]["entries"][change["source"]]["target"])
            self.assertIn("{tmdb-901}", change["after"])
            self.assertTrue(change["reason"])

    def test_native_policy_accepts_the_toml_and_only_explicit_approval_can_enable_or_revert(self):
        suggestion = self.trial()
        path = self.base / "rules.toml"
        path.write_text(suggestion["toml"], encoding="utf-8")
        trial = policy.command(self.settings, rules=path)
        self.assertTrue(trial["ok"])
        self.assertEqual(frozen(self.state), self.inputs)
        active = policy.command(self.settings, rules=path, enable=trial["fingerprint"])
        self.assertTrue(active["enabled"])
        updated = read(self.state / "plan.json")
        for item in suggestion["changes"]:
            self.assertEqual(updated["entries"][item["source"]]["target"], item["after"])
        self.assertEqual(updated["entries"][MOVIE], self.inputs[1]["entries"][MOVIE])
        self.assertTrue(policy.command(self.settings, revert=active["plan_id"])["reverted"])
        self.assertEqual(frozen(self.state), self.inputs)

    def test_links_are_rejected_before_reading_a_cache_entry(self):
        cache = self.state / "cache"
        item = cache / self.inputs[2]["queries"][0]["cache"]
        for path in (item, cache):
            original = path.rename(self.base / path.name)
            path.symlink_to(original)
            with (
                patch("reelnester.providers.read", side_effect=AssertionError),
                self.assertRaises(ValueError),
            ):
                self.trial()
            path.unlink()
            original.rename(path)

    def test_missing_offline_evidence_blocks_without_creating_a_new_cache(self):
        (self.state / "cache").rename(self.base / "unavailable")
        result = self.trial()
        self.assertIs(result["replayed"], False)
        self.assertEqual(result["changes"], [])
        self.assertEqual([b["code"] for b in result["blockers"]], ["validation"])
        self.assertFalse((self.state / "cache").exists())

    def test_out_of_scope_changes_block_without_disclosing_paths_or_diagnostics(self):
        compare = policy_compare.compare

        def unsafe(*args):
            report = compare(*args)
            movie = dict(work="movie/902", target=MOVIE, reason=MOVIE)
            report["changes"][MOVIE] = dict(before=movie, after=movie)
            report["blockers"].append(dict(code="scope", source=MOVIE, reason=MOVIE))
            return report

        with (
            patch.object(policy_compare, "compare", unsafe),
            patch.object(pipeline, "projection_checks", side_effect=ValueError(MOVIE)),
        ):
            result = self.trial()
        self.assertNotIn(MOVIE, json.dumps(result))
        self.assertEqual([b["code"] for b in result["blockers"]], ["scope", "validation"])
        for item in result["blockers"]:
            self.assertEqual(set(item), {"source", "code", "reason"})
            self.assertEqual(item["source"], "")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_measured_versions_and_disc_keep_companions_with_the_correct_owner(self):
        settings, _ = sample.prepare(self.base / "versions")
        sample.add_movie(Path(settings.root))
        self.assertTrue(pipeline.run("all", settings)["verification"]["ok"])
        inputs = frozen(settings.state)
        items = extension_policy.select(*inputs, ["tv/901"])
        self.assertEqual(items, [dict(work="tv/901", members=4)])
        recipe = rules("language", scope=["tv/901"])
        result = extension_policy.evaluate(settings.state, *inputs, items, recipe)
        self.assertEqual(tomllib.loads(result["toml"]), recipe)
        self.assertTrue(result["replayed"])
        self.assertFalse(result["blockers"])
        changes = {c["source"]: c for c in result["changes"]}
        expected = sample.targets("language")
        self.assertEqual(set(changes), {*sample.VERSIONS, sample.SUB})
        for source, change in changes.items():
            self.assertEqual(change["after"], expected[source])
        self.assertEqual(changes[sample.PICTURE]["before"], changes[sample.LANGUAGE]["after"])
        self.assertIn("zho", changes[sample.LANGUAGE]["reason"])
        fallback = extension_policy.evaluate(
            settings.state, *inputs, items, dict(recipe, languages=["fra"])
        )
        self.assertTrue(fallback["replayed"])
        self.assertFalse(fallback["blockers"])
        self.assertEqual({c["source"] for c in fallback["changes"]}, set(sample.VERSIONS))
        for change in fallback["changes"]:
            self.assertEqual(change["before"], change["after"])
            self.assertIn("回退画质", change["reason"])
        blocked = extension_policy.evaluate(
            settings.state, *inputs, items, dict(recipe, template="jellyfin-v1")
        )
        self.assertTrue(blocked["replayed"])
        self.assertEqual({b["code"] for b in blocked["blockers"]}, {"destination"})
        self.assertEqual({b["source"] for b in blocked["blockers"]}, set(changes))
        self.assertEqual(frozen(settings.state), inputs)

        sample.add_disc(Path(settings.root))
        self.assertTrue(pipeline.run("all", settings)["verification"]["ok"])
        inputs = frozen(settings.state)
        items = extension_policy.select(*inputs, ["movie/902"])
        result = extension_policy.evaluate(
            settings.state, *inputs, items, rules("original", scope=["movie/902"])
        )
        self.assertTrue(result["replayed"])
        self.assertFalse(result["blockers"])
        expected = sample.targets("original")
        sources = {sample.MOVIE, sample.CAPTION} | {f"{sample.DISC}/{name}" for name in sample.FILES}
        self.assertEqual(
            {c["source"]: c["after"] for c in result["changes"]}, {p: expected[p] for p in sources}
        )
