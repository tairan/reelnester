"""Real remux acceptance on small synthetic media, with no online provider."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester.io import read
from tests import remux_acceptance as sample


class RemuxAcceptance(unittest.TestCase):
    def test_never_reuses_an_occupied_sample_directory(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            existing = base / "library.toml"
            existing.write_bytes(b"keep")
            with self.assertRaisesRegex(ValueError, "empty"):
                sample.prepare(base)
            self.assertEqual(list(base.iterdir()), [existing])
            self.assertEqual(existing.read_bytes(), b"keep")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_offline_proposal_collision_retry_playback_and_rollback(self):
        with (
            TemporaryDirectory() as tmp,
            patch("socket.socket.connect", side_effect=AssertionError("network")),
            patch("reelnester.providers.Store._credential", side_effect=AssertionError("credentials")),
            redirect_stdout(io.StringIO()) as out,
        ):
            base = Path(tmp).resolve() / "演示 库"
            self.assertEqual(sample.main(["--out", str(base)]), 0, out.getvalue())
            result = read(base / "results.json")
            summary = (base / "results.md").read_text(encoding="utf-8")
            self.assertEqual(json.loads(out.getvalue()), result)
            self.assertNotIn(str(base), out.getvalue() + summary)
            self.assertTrue(result["ok"] and result["decoded"])
            self.assertEqual(result["offsets"], [0.0] * 5)
            self.assertEqual(result["packets"][0], 288)
            self.assertEqual(result["packets"][-1], 2)
            for key, expected in (("M3", (0, 2)), ("M4", (0, 1)), ("M7", (1, 1)), ("M9", (1, 1))):
                metric = result[key]
                self.assertEqual((metric["numerator"], metric["denominator"]), expected)
                self.assertEqual(metric["failures"], [])
                self.assertIn(key, summary)
            (job,) = (base / "state/remux").iterdir()
            self.assertEqual(read(job / "receipt.json")["record"]["phase"], "rolled_back")
            self.assertEqual(
                set(base.rglob("*.mkv")),
                {base / "library" / path for path in (sample.LEFT, sample.RIGHT)},
            )
