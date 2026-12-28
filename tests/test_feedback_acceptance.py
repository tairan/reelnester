"""Keep the independently labeled cases and their negative control in CI."""

import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester.io import read
from tests import feedback_acceptance


class FeedbackAcceptance(unittest.TestCase):
    def test_frozen_inputs_and_explicit_manual_decisions(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, HOME=tmp),
            patch("socket.socket.connect", side_effect=AssertionError("unexpected network")),
            patch("reelnester.providers.Store._credential", side_effect=AssertionError("credential")),
            patch.object(sys, "argv", ["feedback_acceptance", "--out", tmp]),
        ):
            self.assertEqual(feedback_acceptance.main(), 0)
            path = Path(tmp) / "results.json"
            saved = path.read_bytes()
            summary = read(path)
            self.assertTrue(summary["checks"])
            self.assertTrue(all(summary["checks"].values()))
            self.assertEqual(
                summary["misassignment_free"],
                dict(base=True, unconfirmed=True, misconfirmed=False, excepted=True),
            )
            self.assertEqual(len(summary["rejections"]), 16)
            for stage in summary["stages"].values():
                metrics = stage["metrics"]
                self.assertEqual(metrics["M1"]["denominator"], 2)
                self.assertEqual(metrics["M2"]["numerator"], 2)
                self.assertEqual(metrics["M2"]["denominator"], 19)
            final = summary["stages"]["excepted"]["metrics"]["counts"]
            self.assertEqual(
                (final["manual_correct"], final["manual_wrong"], final["review"]), (4, 0, 13)
            )
            with self.assertRaisesRegex(ValueError, "empty"):
                feedback_acceptance.main()
            self.assertEqual(path.read_bytes(), saved)
