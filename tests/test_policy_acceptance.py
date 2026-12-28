"""核对策略回测的离线执行、独立标注、计分与恢复。"""

import io
import json
import os
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester.io import read
from reelnester.repository import catalog_db, load_plan
from tests import policy_acceptance as sample


class PolicyAcceptance(unittest.TestCase):
    def test_rejects_nonempty_output_before_writing_or_encoding(self):
        with TemporaryDirectory() as tmp, patch("subprocess.run") as run, redirect_stderr(io.StringIO()):
            out = Path(tmp)
            existing = out / "library.toml"
            existing.write_bytes(b"keep")
            with self.assertRaisesRegex(ValueError, "empty"):
                sample.prepare(out)
            with self.assertRaises(SystemExit) as exit_code:
                sample.main(["--out", tmp])
            self.assertEqual(exit_code.exception.code, 2)
            self.assertEqual(list(out.iterdir()), [existing])
            self.assertEqual(existing.read_bytes(), b"keep")
            run.assert_not_called()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_offline_policy_matrix_and_reusable_demo(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, HOME=tmp),
            patch("socket.socket.connect", side_effect=AssertionError("network")),
            patch("reelnester.providers.Store._credential", side_effect=AssertionError("credentials")),
            redirect_stdout(io.StringIO()) as output,
        ):
            out = Path(tmp).resolve() / "sample"
            self.assertEqual(sample.main(["--out", str(out)]), 0, output.getvalue())
            self.assertEqual(list(out.parent.iterdir()), [out])
            result = read(out / "results.json")
            summary = (out / "results.md").read_text(encoding="utf-8")
            self.assertEqual(json.loads(output.getvalue()), result)
            self.assertNotIn(str(out.parent), output.getvalue() + summary)
            self.assertTrue(result["ok"])
            self.assertEqual(len(result["rejected"]), 4)
            self.assertEqual(
                set(result["trials"]), {"picture", "language", "space", "compatibility", "original"}
            )
            for name, trial in result["trials"].items():
                self.assertIn(f"|{name}|", summary)
                disc = name == "original"
                self.assertEqual(trial["review"], int(disc))
                self.assertEqual(trial["moved"], 9 if disc else 7)
                self.assertTrue(trial["rolled_back"] and trial["reverted"])
                for key, count in (("M1", 5), ("M8", 6 if disc else 5), ("M9", 5)):
                    self.assertEqual(
                        (trial[key]["numerator"], trial[key]["denominator"]), (count, count)
                    )
                self.assertEqual(trial["M5"]["value"], 0)
                self.assertLess(trial["M1"]["ci95"][0], 0.99)

            state = out / "state"
            restored = read(state / "plan.json")
            self.assertNotIn("policy", restored)
            labelled = read(out / "truth.json")["plans"]
            self.assertIn(restored["plan_id"], labelled)
            (history,) = labelled.keys() - {restored["plan_id"]}
            preview = sample._cli(
                out / "library.toml",
                "policy",
                "--rules",
                out / "rules.toml",
                "--history",
                history,
                "--truth",
                out / "truth.json",
            )
            self.assertTrue(preview["ok"])
            self.assertTrue(Path(preview["report"]).with_suffix(".html").is_file())
            self.assertTrue(read(state / "verification.json")["ok"])
            self.assertTrue((out / "library" / sample.DISC / sample.EMPTY).is_dir())
            with catalog_db(state / "catalog.sqlite") as db:
                receipts = list((state / "execution").glob("*/receipt.json"))
                self.assertEqual(len(receipts), 5)
                plans = {}
                for receipt in receipts:
                    self.assertTrue(read(receipt.parent / "rollback.json")["ok"])
                    candidate = load_plan(db, read(receipt)["plan_id"])
                    plans[candidate["policy"]["rules"]["preference"]] = candidate
                self.assertEqual(plans.keys(), result["trials"].keys())
                self.check_scoring(plans["original"])

    def check_scoring(self, plan):
        repeat = deepcopy(plan)
        projected = dict(entries={"source": dict(target="destination")}, create_dirs=["new"])
        entries = plan["entries"]
        entries[sample.SPACE]["media"]["episode_id"] = 1000
        entries[sample.SUB]["related"] = sample.SPACE
        entries[sample.ANCHOR]["evidence"] = []
        repeat["entries"][sample.MOVIE]["target"] = "unexpected"
        metrics = sample.score("original", plan, repeat, projected)
        self.assertCountEqual(metrics["M1"]["failures"], [sample.LANGUAGE, sample.SPACE])
        self.assertIn(sample.ANCHOR, metrics["M9"]["failures"])
        self.assertIn(sample.MOVIE, metrics["M8"]["failures"])
        self.assertEqual(metrics["M5"]["numerator"], 2)
        for item in entries.values():
            item["status"] = "review"
        metrics = sample.score("original", plan, repeat, projected)
        for key in ("M1", "M9"):
            self.assertEqual(metrics[key]["denominator"], 0)
            self.assertIsNone(metrics[key]["value"])
