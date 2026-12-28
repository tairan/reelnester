"""Accounting, uncertainty and release decisions for the public benchmark."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reelnester.io import read
from tests import benchmark as bench


def observation(key, **changes):
    return dict(
        dict(
            id=key,
            split="holdout",
            stratum="movie",
            automatic=True,
            supported=True,
            correct=True,
            replayed=True,
            explained=True,
            review=False,
            error=False,
            files=1,
        ),
        **changes,
    )


def safety():
    cases = bench.benchmark_safety
    scenarios = {name: dict(injections=int(name in cases.FAULTS)) for name in cases.CASES}
    scenarios["during-recovery"]["injections"] = 2
    scenarios["occupied"]["refused"] = True
    tests = {"scenarios": scenarios}
    for key, names in cases.MATRIX.items():
        expected = int(key in ("M6", "M7"))
        for name in names:
            scenarios[name][key] = expected
        tests[key] = dict(
            numerator=expected * len(names),
            denominator=len(names) * (cases.FILES_PER_CASE if key == "M3" else 1),
            failures=[],
            untested=[],
        )
    return tests


class Accounting(unittest.TestCase):
    def test_review_error_and_false_acceptance_cannot_inflate_rates(self):
        rows = [
            observation("a"),
            observation("b", automatic=False, correct=False, review=True, files=5),
            observation("c", automatic=False, correct=False, error=True, replayed=False),
            observation("d", supported=False, explained=False),
            observation("e", split="dev", stratum="episode", automatic=False, review=True),
        ]
        report = bench.score(rows, safety())
        m = report["metrics"]
        self.assertEqual(m["M1"]["value"], 1 / 2)
        self.assertEqual(m["M1"]["failures"], ["d"])
        self.assertEqual(m["M2"]["value"], 1 / 4)
        self.assertEqual(m["M8"]["value"], 4 / 5)
        self.assertEqual(m["M9"]["value"], 1 / 2)
        self.assertEqual(report["counts"], dict(objects=5, files=9, review=2, unsupported=1, error=1))
        self.assertEqual(report["splits"]["holdout"]["M2"]["denominator"], 3)
        self.assertIsNone(report["strata"]["episode"]["M1"]["value"])
        self.assertIsNone(report["strata"]["episode"]["M1"]["ci95"])
        self.assertEqual(report["strata"]["episode"]["M2"]["value"], 0)
        self.assertLess(bench.score(rows[:1], safety())["metrics"]["M1"]["ci95"][0], 0.21)

    def test_missing_or_failed_safety_evidence_blocks_distribution(self):
        self.assertTrue(bench.score([observation("a")], safety())["safe"])
        for metric, changes in [
            ("M3", {"numerator": 1}),
            ("M4", {"denominator": 0}),
            ("M5", {"numerator": None}),
            ("M6", {"untested": ["resume"]}),
            ("M7", {"numerator": 0}),
            ("M7", {"failures": ["reverse"]}),
        ]:
            with self.subTest(metric=metric, changes=changes):
                tests = safety()
                tests[metric].update(changes)
                self.assertFalse(bench.score([], tests)["safe"])
        self.assertFalse(bench.score([], {})["safe"])
        self.assertIsNone(bench.score([], {})["metrics"]["M4"]["value"])

    def test_failed_measurement_leaves_redacted_reports_and_nonzero_status(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("builtins.print"),
            patch.object(
                bench.benchmark_safety, "evaluate", side_effect=OSError("do not echo this path")
            ),
            patch.object(bench.benchmark_corpus, "evaluate", return_value=[observation("a")]),
        ):
            folder = Path(tmp)
            self.assertEqual(bench.main(["--out", tmp]), 1)
            self.assertFalse(read(folder / "results.json")["safe"])
            for name in ("results.json", "results.md"):
                text = (folder / name).read_text(encoding="utf-8")
                self.assertNotIn("do not echo", text)
                self.assertNotIn(tmp, text)

    def test_missing_result_cannot_shrink_support_or_pass(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("builtins.print"),
            patch.object(bench.benchmark_corpus, "evaluate", return_value=[]),
            patch.object(bench.benchmark_safety, "evaluate", return_value=safety()),
        ):
            self.assertEqual(bench.main(["--out", tmp]), 1)
            data = read(Path(tmp) / "results.json")
            self.assertFalse(data["ok"])
            self.assertEqual(data["metrics"]["M2"]["denominator"], 18)
            self.assertEqual(data["counts"]["error"], 22)
            self.assertIn("corpus", data["errors"])

    def test_missing_scenario_or_second_interruption_invalidates_passing_totals(self):
        for missing in (True, False):
            tests = safety()
            if missing:
                del tests["scenarios"]["during-recovery"]
            else:
                tests["scenarios"]["during-recovery"]["injections"] = 1
            result = bench.score([observation("a")], tests)
            self.assertFalse(result["safe"])
            self.assertIn("during-recovery", result["metrics"]["M6"]["untested"])
