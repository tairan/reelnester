"""Keep the original post-disclosure corpus and its full denominator in CI."""

import unittest
from unittest.mock import patch

from tests.episode_holdout import evaluate


class EpisodeRegression(unittest.TestCase):
    def test_offline_orders_and_ambiguities(self):
        with patch("socket.socket.connect", side_effect=AssertionError("unexpected network")):
            result = evaluate()
        self.assertEqual((len(result["works"]), len(result["strata"])), (5, 11))
        scores = result["summary"]
        counts = scores["counts"]
        self.assertEqual(
            (counts["objects"], counts["automatic"], counts["expected_review"]), (28, 11, 17)
        )
        for kind in (
            "mismatched",
            "unexpected_auto",
            "unresolved",
            "blocked_assignment",
            "error",
            "unexpected_provider_error",
        ):
            self.assertEqual(counts[kind], 0, kind)
        for kind in ("network", "miss", "empty"):
            self.assertEqual(counts[kind], 1, kind)
        for metric, pair in {"M1": (11, 11), "M2": (11, 28), "M8": (28, 28), "M9": (11, 11)}.items():
            score = scores[metric]
            self.assertEqual((score["numerator"], score["denominator"]), pair, score["failures"])
        rows = {r["id"]: r for r in result["objects"]}
        self.assertIn("S01E03", rows["q17"]["target"])
        self.assertTrue(rows["q18"]["review"])
        self.assertIn("顺序表", rows["q18"]["reason"])
