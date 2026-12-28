"""检查离线健康验收的分母、写入边界和可分享结果。"""

import io
import json
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester.config import Settings
from reelnester.io import read
from tests import health_acceptance as sample


class HealthAcceptance(unittest.TestCase):
    def test_refuses_existing_output_before_encoding(self):
        with TemporaryDirectory() as tmp, patch("subprocess.run") as run, redirect_stderr(io.StringIO()):
            existing = Path(tmp) / "library.toml"
            existing.write_bytes(b"keep")
            with self.assertRaises(SystemExit) as error:
                sample.main(["--out", tmp])
            self.assertEqual(error.exception.code, 2)
            self.assertEqual(existing.read_bytes(), b"keep")
            run.assert_not_called()

    def test_missing_decisions_do_not_shrink_coverage(self):
        metrics = sample.score({"entries": {}})
        self.assertEqual(metrics["M2"]["denominator"], 2)
        self.assertEqual(metrics["M2"]["numerator"], 0)
        self.assertIsNone(metrics["M9"]["value"])

    def test_checks_every_original_path_and_unexpected_writes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, link = root / "video", root / "link"
            source.write_bytes(b"one")
            link.hardlink_to(source)
            before = sample.audit._snapshot(root)
            self.assertEqual(sample._unchanged(before, sample.audit._snapshot(root)), (0, 2))
            link.unlink()
            link.write_bytes(b"one")
            with self.assertRaisesRegex(ValueError, "M3 1/2"):
                sample._unchanged(before, sample.audit._snapshot(root))
            source.write_bytes(b"two")
            with self.assertRaisesRegex(ValueError, "M3 2/2"):
                sample._unchanged(before, sample.audit._snapshot(root))
            before = sample.audit._snapshot(root)
            (root / "unexpected").mkdir()
            with self.assertRaisesRegex(ValueError, "unexpected filesystem write"):
                sample._unchanged(before, sample.audit._snapshot(root))

    def test_report_may_not_change_the_plan(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root, state = base / "library", base / "state"
            for path in (*sample.ARCHIVE, *sample.REVIEW, sample.INCOMING):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).touch()
            state.mkdir()
            plan = state / "plan.json"
            plan.write_bytes(b"before")
            with (
                patch(
                    "reelnester.health.command",
                    side_effect=lambda *_a, **_kw: plan.write_bytes(b"after"),
                ),
                self.assertRaisesRegex(ValueError, "unexpected plan write"),
            ):
                sample._scan(Settings(root=str(root), state=state), "initial")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_offline_scans_and_public_results(self):
        with (
            TemporaryDirectory() as tmp,
            patch("socket.socket.connect", side_effect=AssertionError("network")),
            patch("reelnester.providers.Store._credential", side_effect=AssertionError("credential")),
            redirect_stdout(io.StringIO()) as output,
        ):
            out = Path(tmp).resolve() / "sample"
            self.assertEqual(sample.main(["--out", str(out)]), 0)
            result = read(out / "results.json")
            self.assertTrue(result["ok"])
            self.assertEqual(json.loads(output.getvalue()), result)
            summary = (out / "results.md").read_text(encoding="utf-8")
            state = out / "state"
            self.assertEqual(len(list((state / "health").glob("*/index.html"))), 3)
            for label in ("initial", "changed", "refreshed"):
                self.assertIn(label, summary)
            for marker in (str(out.parent), "Opal Orchard", "Copper Reef", "_Review", ".mkv"):
                self.assertNotIn(marker, output.getvalue() + summary)
            self.assertEqual([s["review_groups"] for s in result["stages"].values()], [1, None, 1])
            self.assertEqual(result["stages"]["changed"]["fixed"], 2)
            self.assertEqual(result["stages"]["changed"]["new"], 1)
            self.assertEqual(result["stages"]["changed"]["first_seen"], 1)
            self.assertEqual(result["stages"]["refreshed"]["unverified"], 1)
            self.assertEqual(result["stages"]["refreshed"]["upgrades"], 3)
            for key, pair in {"M2": (1, 2), "M3": (0, 35), "M9": (1, 1)}.items():
                self.assertEqual((result[key]["numerator"], result[key]["denominator"]), pair)
            latest = read(state / "health/latest.json")["id"]
            report = read(state / "health" / latest / "report.json")
            trend = report["trend"]
            trend["fixed"] = trend["unverified"]
            trend["unverified"] = []
            with self.assertRaisesRegex(ValueError, "refreshed fixed"):
                sample._details(report, "refreshed")
            plan = read(state / "plan.json")
            movie = plan["entries"][sample.INCOMING]
            movie["evidence"] = []
            self.assertEqual(sample.score(plan)["M9"]["numerator"], 0)
            movie["target"] = "wrong"
            self.assertEqual(sample.score(plan)["M2"]["numerator"], 0)
            plan["entries"][sample.PENDING]["status"] = "move"
            self.assertEqual(sample.score(plan)["M9"]["denominator"], 2)
