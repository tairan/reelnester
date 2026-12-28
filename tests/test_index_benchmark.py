"""Only run the small physical index fixture in the regular test suite."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from reelnester.io import read
from tests import index_benchmark as bench


class IndexBenchmark(unittest.TestCase):
    def run_small(self, status):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(bench.main(["--out", tmp, "--nodes", "1000"]), status)
            report = read(Path(tmp) / "results.json")
            self.assertEqual(json.loads(stdout.getvalue()), report)
            self.assertNotIn(tmp, stdout.getvalue())
            self.assertNotIn(".mkv", stdout.getvalue())
            return report

    def test_real_cli_reconciles_and_rebuilds_independently(self):
        report = self.run_small(0)
        self.assertTrue(report["ok"])
        (run,) = report["runs"]
        self.assertTrue(run["rows_equal"] and run["tree_id_equal"] and run["changes_equal"])
        self.assertEqual(run["injected"], dict(new=1, moved=1, modified=1, missing=1))
        self.assertEqual(run["incremental"]["changes"], run["injected"])
        self.assertEqual(run["repeat"]["changes"], dict(new=0, moved=0, modified=0, missing=0))
        for phase, hits in (("first", 0), ("incremental", 99), ("rebuild", 0), ("repeat", 100)):
            stage = run[phase]
            self.assertEqual(stage["nodes"], 1000)
            self.assertGreater(stage["wall_seconds"], 0)
            self.assertGreater(stage["peak_rss_bytes"], 0)
            self.assertEqual(stage["cache"], dict(hits=hits, eligible=100, rate=hits / 100))

    def test_comparison_rejects_wrong_move_source_or_unequal_lengths(self):
        labels = [("target", "moved", "before")]
        self.assertFalse(bench.equal_rows(iter(labels), iter([("target", "moved", "elsewhere")]), 1))
        self.assertFalse(bench.equal_rows(iter(labels), iter([]), 1))
        self.assertFalse(bench.equal_rows(iter(labels), iter(labels), 2))

    def test_failed_stage_is_redacted_and_exits_unsuccessfully(self):
        with patch.object(bench, "generate", side_effect=OSError("/private/sample.mkv")):
            report = self.run_small(1)
        self.assertFalse(report["ok"])
        self.assertEqual(report["runs"][0]["error"], "OSError")

    def test_unwritable_report_still_returns_redacted_failure(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as stdout:
            output = Path(tmp) / "private"
            output.touch()
            with patch.object(bench, "run", return_value={"ok": True}):
                self.assertEqual(bench.main(["--out", str(output), "--nodes", "1000"]), 1)
            self.assertNotIn(tmp, stdout.getvalue())
            report = json.loads(stdout.getvalue())
            self.assertFalse(report["ok"])
            self.assertEqual(report["stage"], "report")

    def test_too_small_is_rejected_before_generation(self):
        with patch.object(bench, "generate") as generate, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                bench.main(["--nodes", "999"])
            self.assertEqual(error.exception.code, 2)
            generate.assert_not_called()
