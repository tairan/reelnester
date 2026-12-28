"""Check the disposable arrival drills and their evidence, including missing evidence."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests import arrivals_acceptance as trial


class ArrivalDrills(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.out = self.home / "evidence"

    def invoke(self, code, *args):
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(trial.main(["--out", str(self.out), *args]), code)
        self.assertNotIn(str(self.home), stdout.getvalue())
        self.assertNotIn(".mkv", stdout.getvalue())
        return json.loads(stdout.getvalue())

    def test_same_volume_matrix_and_exclusive_output(self):
        result = self.invoke(0)
        self.assertEqual(result, json.loads((self.out / "report.json").read_text()))
        self.assertTrue(result["ok"])
        self.assertFalse(result["cross_device"])
        for key, expected in dict(M3=(0, 16), M4=(0, 1), M5=(0, 7), M6=(3, 3)).items():
            score = result[key]
            self.assertEqual((score["numerator"], score["denominator"]), expected)
            self.assertEqual(score["failures"] + score["untested"], [])
        self.assertEqual(result["scenarios"]["same-auto"]["method"], "hardlink")
        self.assertEqual(result["scenarios"]["same-copy"]["method"], "copy")
        self.assertEqual(result["scenarios"]["same-auto"]["triggers"], 2)
        self.assertFalse(self.invoke(1)["ok"])
        self.assertEqual(result, json.loads((self.out / "report.json").read_text()))

    def test_same_device_cannot_be_claimed_as_cross_volume(self):
        invalid = self.invoke(1, "--target-temp", str(self.home))
        self.assertFalse(invalid["ok"] or invalid["cross_device"])
        self.assertEqual(invalid["stage"], "target-temp")
        self.assertEqual(list(self.home.iterdir()), [self.out])

    def test_same_bytes_replacement_and_extra_operations_are_measured(self):
        command = trial.arrivals.command
        src, dst = next(iter(trial.FILES.items()))

        def interfere(settings, policy, **options):
            result = command(settings, policy, **options)
            if options.get("run") and row["stage"] == stage:
                if metric == "M5":
                    (target / "extra").mkdir()
                    (target / dst).rename(target / "extra" / "unexpected")
                else:
                    path = target / dst if metric == "M4" else Path(settings.root) / src
                    duplicate = base / "duplicate"
                    duplicate.write_bytes(path.read_bytes())
                    duplicate.replace(path)
            return result

        for case, stage, metric, count in (
            ("occupied", "collision", "M4", 1),
            ("copy", "transfer", "M3", 1),
            ("copy", "repeat", "M5", 2),
        ):
            with self.subTest(metric=metric), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp).resolve()
                target = base / "library"
                target.mkdir()
                row = dict(case=case, strategy="copy", cross_device=False)
                with patch.object(trial.arrivals, "command", interfere), self.assertRaises(ValueError):
                    trial.exercise(row, base, target, None)
                self.assertEqual(row[metric], count)

    def test_missing_crash_does_not_count_as_recovered(self):
        trigger = trial.trigger

        def skip_interruptions(base, fault=None):
            if not fault:
                return trigger(base)

        with patch.object(trial, "trigger", skip_interruptions):
            report = self.invoke(1)
        self.assertIsNone(report["M6"]["numerator"])
        self.assertEqual(report["M6"]["untested"], [f"same-{case}" for case in trial.FAULTS])
        self.assertEqual(report["M5"]["denominator"], 4)

    def test_failed_preparation_does_not_fabricate_measured_zero_or_leak_paths(self):
        with patch.object(trial, "prepare", side_effect=OSError(str(self.home / "private.mkv"))):
            result = self.invoke(1)
        for key in ("M3", "M4", "M5", "M6"):
            self.assertIsNone(result[key]["numerator"])
            self.assertTrue(result[key]["untested"])
        self.assertEqual(result["M6"]["denominator"], 3)
        self.assertEqual(result["M5"]["denominator"], 0)


if __name__ == "__main__":
    unittest.main()
