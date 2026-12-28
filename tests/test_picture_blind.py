"""Fast protocol and scoring tests. Generating the corpus is an explicit separate run."""

import unittest

from tests.picture_blind import LAYERS, assess, cases, fractions, metrics


class PictureBlindTests(unittest.TestCase):
    def test_frozen_population(self):
        data = cases()
        self.assertEqual(data, cases())
        self.assertEqual(len(data), 24)
        self.assertEqual(len({c.seed for c in data}), len(data))
        self.assertEqual(len({c.name for c in data}), len(data))
        self.assertEqual({c.layer for c in data}, set(LAYERS))
        self.assertEqual(sum(c.expected is not None for c in data), 15)
        self.assertEqual({c.expected for c in data}, {"A", "B", None})

    def test_missing_duplicate_malformed_or_reversed(self):
        case = next(c for c in cases() if c.expected)
        other = "A" if case.expected == "B" else "B"
        pair = dict(
            left=case.path("B"),
            right=case.path("A"),
            decision="suggest",
            reason="ok",
            winner=case.path(case.expected),
            primary=case.path(other),
        )
        self.assertEqual(assess(case, other, [pair])["outcome"], "W")
        self.assertEqual(assess(case, other, [dict(pair, winner=case.path(other))])["outcome"], "L")
        for answers in (
            [],
            [pair, pair],
            [dict(pair, primary=None)],
            [dict(pair, winner="unknown")],
            [dict(pair, decision="fallback", winner=None)],
        ):
            self.assertEqual(assess(case, other, answers)["outcome"], "U")

    def test_controls_never_count_as_wins(self):
        case = next(c for c in cases() if not c.expected)
        pair = dict(
            left=case.path("A"),
            right=case.path("B"),
            primary=None,
            winner=None,
            decision="fallback",
            reason="low_information",
        )

        def row(answers):
            return dict(
                assess(case, None, answers),
                expected=None,
                primary=None,
                objects=[],
                replay=False,
                error=None,
            )

        rows = [row([pair]), row([dict(pair, winner=case.path("B"), decision="suggest")]), row([])]
        result = metrics(rows)
        self.assertEqual(result["R"], 3)
        self.assertEqual(
            [result[k] for k in ("abstained", "false_suggestions", "missing_controls")], [1, 1, 1]
        )
        self.assertIsNone(result["picture"]["win"])
        self.assertIsNone(result["delta_win"])
        self.assertIsNone(result["M1"]["value"])

    def test_denominators_and_baseline_are_independent(self):
        result = fractions(["W", "W", "L", "U"])
        self.assertEqual(result["win"], 0.5)
        self.assertEqual(result["coverage"], 0.75)
        self.assertEqual(result["decided_win"], 2 / 3)
        self.assertIsNone(fractions(["U"])["decided_win"])
        row = dict(expected="B", primary="A", outcome="U", objects=[], replay=False, error="missing")
        result = metrics([row])
        self.assertEqual(result["baseline"]["L"], 1)
        self.assertEqual(result["picture"]["U"], 1)
        self.assertEqual(result["errors"], 1)
