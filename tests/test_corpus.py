"""Check the public synthetic labels and the boundaries of object scoring."""

import json
import unittest
from unittest.mock import patch

from reelnester import pipeline
from tests import benchmark_corpus as corpus


class Corpus(unittest.TestCase):
    def test_fixed_inputs_and_disjoint_families(self):
        data = corpus.manifest()
        self.assertEqual(json.loads(json.dumps(data)), corpus.manifest())
        self.assertEqual(set(data["sets"]), {"dev", "holdout"})
        families = []
        for batch in data["sets"].values():
            objects = batch["objects"]
            families.append({r["family"] for r in objects})
            self.assertTrue(
                {"remake", "wrong-season", "disc", "sample", "cuts", "attachments", "unicode"}
                <= {r["stratum"] for r in objects}
            )
            paths = [p for obj in objects for p in obj["paths"]]
            self.assertCountEqual(
                paths, [p for p, row in batch["index"]["rows"].items() if row["kind"] == "file"]
            )
            self.assertFalse(any(p.startswith("/") for p in paths))
        self.assertTrue(families[0].isdisjoint(families[1]))

    def test_offline_baseline_includes_reviews_and_each_disc_only_once(self):
        with (
            patch("reelnester.providers.Store._credential", side_effect=AssertionError),
            patch("reelnester.providers.Store._json", side_effect=AssertionError),
        ):
            rows = corpus.evaluate()
        self.assertEqual(len({r["id"] for r in rows}), len(rows))
        self.assertTrue(rows)
        self.assertTrue(all(r["replayed"] and not r["error"] for r in rows))
        for r in rows:
            with self.subTest(key=r["id"]):
                self.assertEqual(r["supported"], r["stratum"] not in {"disc", "sample"})
                self.assertEqual(r["review"], r["stratum"] in {"disc", "wrong-season", "sample"})
                self.assertEqual(r["automatic"], not r["review"])
                if r["automatic"]:
                    self.assertTrue(r["correct"] and r["explained"])
                if r["stratum"] in {"disc", "attachments"}:
                    self.assertGreater(r["files"], 2)
        self.assertEqual(sum(r["stratum"] == "disc" for r in rows), 2)

    def test_mutated_automatic_decisions_cannot_validate_themselves(self):
        original = pipeline.calculate

        def changed(index, bundle):
            result = original(index, bundle)
            for src, entry in result.plan["entries"].items():
                if ".sample." in src:
                    entry.update(status="move", target="Movies/unverified.mkv")
                elif src.endswith(".srt"):
                    entry["related"] = "other.mkv"
                elif entry.get("media", {}).get("version"):
                    entry["media"]["version"] = "Uncut"
                elif entry.get("media", {}).get("season"):
                    entry["media"]["episode"] = 99
                elif entry.get("media"):
                    entry["media"]["id"] = 0
            return result

        with patch.object(pipeline, "calculate", changed):
            rows = corpus.evaluate()
        automated = [r for r in rows if r["automatic"]]
        self.assertTrue(any(not r["supported"] for r in automated))
        self.assertFalse(any(r["correct"] or r["replayed"] or r["explained"] for r in automated))

    def test_unmodified_evidence_cannot_explain_a_changed_work_id(self):
        original = pipeline.calculate

        def changed(index, bundle):
            result = original(index, bundle)
            for entry in result.plan["entries"].values():
                if entry.get("media"):
                    entry["media"]["id"] = 999999
            return result

        with patch.object(pipeline, "calculate", changed):
            rows = corpus.evaluate()
        self.assertEqual(sum(r["automatic"] for r in rows), 16)
        self.assertEqual(sum(r["explained"] for r in rows), 0)

    def test_wrong_companion_destination_and_duplicate_owner_are_detected(self):
        original = pipeline.calculate

        def changed(index, bundle):
            result = original(index, bundle)
            for src, entry in result.plan["entries"].items():
                if src.endswith(".ass"):
                    entry["target"] = "Movies/other.ass"
                if entry["status"] == "duplicate":
                    entry["winner"] = src
            return result

        with patch.object(pipeline, "calculate", changed):
            rows = corpus.evaluate()
        failures = [r["id"] for r in rows if r["automatic"] and not r["correct"]]
        self.assertCountEqual(failures, ["dev-episode", "holdout-episode", "dev-720p", "holdout-720p"])
        self.assertEqual(failures, [r["id"] for r in rows if not r["replayed"]])
        self.assertEqual(failures, [r["id"] for r in rows if r["automatic"] and not r["explained"]])

    def test_reference_assignment_and_frozen_review_are_distinct(self):
        batch = corpus.manifest()["sets"]["dev"]
        conflict = next(obj for obj in batch["objects"] if obj["stratum"] == "wrong-season")
        truth = conflict["truth"]
        decision = {
            conflict["paths"][0]: dict(
                kind="file", status="move", media=truth["media"], target=truth["targets"][0]
            )
        }
        result = corpus._score("dev", conflict, decision, decision)
        self.assertTrue(result["correct"])
        self.assertFalse(result["replayed"])

    def test_missing_provider_input_is_counted_only_in_the_affected_split(self):
        data = corpus.manifest()
        data["sets"]["dev"]["cache"].pop()
        with patch.object(corpus, "manifest", return_value=data):
            rows = corpus.evaluate()
        self.assertEqual(len(rows), 22)
        for row in rows:
            self.assertEqual(row["error"], row["split"] == "dev")
            self.assertEqual(row["replayed"], row["split"] == "holdout")

    def test_missing_proof_and_failed_replay_are_not_passes(self):
        original = pipeline.calculate

        def no_proof(index, bundle):
            result = original(index, bundle)
            for e in result.plan["entries"].values():
                e.pop("evidence", None)
            return result

        with patch.object(pipeline, "calculate", no_proof):
            rows = corpus.evaluate()
        self.assertTrue(any(r["automatic"] for r in rows))
        self.assertFalse(any(r["explained"] for r in rows if r["automatic"]))
        with patch.object(pipeline, "_replay", side_effect=ValueError("offline mismatch")):
            failed = corpus.evaluate()
        self.assertEqual(len(rows), len(failed))
        self.assertTrue(all(r["error"] and not r["replayed"] for r in failed))
        self.assertEqual(sum(r["automatic"] for r in rows), sum(r["automatic"] for r in failed))
