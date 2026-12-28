"""核对离线批量复核流程、计数口径和演示库恢复。"""

import io
import os
import shutil
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester.io import read
from tests import batch_acceptance as sample


class BatchAcceptance(unittest.TestCase):
    def test_refuses_existing_data_before_encoding(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            file = base / "library.toml"
            file.write_bytes(b"existing")
            with self.assertRaisesRegex(ValueError, "empty"):
                sample.prepare(base)
            self.assertEqual(list(base.iterdir()), [file])
            self.assertEqual(file.read_bytes(), b"existing")

    def test_loss_counts_changed_identity_and_content_once_per_source(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path in sample.TARGETS:
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_bytes(b"same")
            before = sample.snapshot(root)
            applied = {p if p in sample.HELD else dst: before[p] for p, dst in sample.TARGETS.items()}
            restored = dict(before)
            self.assertEqual(sample._lost(before, applied, restored), [])
            # 同样内容、不同 inode。回滚时再丢失一次，只算一条原始路径。
            applied[sample.PRIMARY] = before[sample.COPIES[0]]
            del restored[sample.PRIMARY]
            (root / sample.MOVIE).write_bytes(b"changed")
            restored[sample.MOVIE] = sample.snapshot(root)[sample.MOVIE]
            self.assertEqual(
                sample._lost(before, applied, restored), sorted([sample.PRIMARY, sample.MOVIE])
            )

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_offline_import_execution_replay_and_demo_restore(self):
        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, HOME=tmp),
            patch("socket.socket.connect", side_effect=AssertionError("network")),
            patch("reelnester.providers.Store._credential", side_effect=AssertionError("credentials")),
            redirect_stdout(io.StringIO()) as output,
        ):
            base = Path(tmp).resolve() / "demo"
            self.assertEqual(sample.main(["--out", str(base)]), 0, output.getvalue())
            result = read(base / "results.json")
            self.assertEqual(list(base.parent.iterdir()), [base])
            summary = (base / "results.md").read_text(encoding="utf-8")
            self.assertIn("M3 意外丢失 0/8", summary)
            self.assertNotIn(str(base), output.getvalue() + summary + str(result))
            self.assertTrue(result["ok"])
            self.assertEqual(result["review"], dict(groups=4, confirmed=2, held=1, unresolved=1))
            for stage, count in (("automatic", 5), ("unselected", 1)):
                for key in ("M1", "M9"):
                    metric = result[stage][key]
                    self.assertEqual((metric["numerator"], metric["denominator"]), (count, count))
            self.assertEqual(result["M3"], dict(numerator=0, denominator=8, failures=[]))
            self.assertEqual(result["moved"], 4)
            self.assertTrue(result["rolled_back"])
            plan = read(base / "state/plan.json")
            self.assertNotIn("batch_review", plan)
            self.assertEqual(read(base / "decisions.json")["plan_id"], plan["plan_id"])
            self.assertTrue((base / "state/batch.html").is_file())
            self.assertTrue(read(base / "state/verification.json")["ok"])

            # 错集、证据缺失、错绑字幕分别扣分。
            entries = plan["entries"]
            entries[sample.NEXT]["media"]["episode_id"] = 903
            entries[sample.MOVIE]["evidence"] = []
            entries[sample.SUBTITLE]["related"] = sample.COPIES[0]
            metrics = sample.score(plan)
            self.assertEqual(metrics["M1"]["numerator"], 3)
            self.assertIn(sample.MOVIE, metrics["M9"]["failures"])
            self.assertIn(sample.PRIMARY, metrics["M9"]["failures"])

            entries[sample.PENDING]["status"] = "move"
            self.assertEqual(sample.score(plan)["M1"]["denominator"], 6)
            for item in entries.values():
                item["status"] = "review"
            for metric in sample.score(plan).values():
                self.assertEqual(metric["denominator"], 0)
                self.assertIsNone(metric["value"])
