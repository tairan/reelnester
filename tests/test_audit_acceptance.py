"""Verify independently labeled audit findings and exact denominators."""

import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester.config import Settings
from tests import audit_acceptance as sample


class AuditAcceptance(unittest.TestCase):
    def test_slot_path_and_duplicate_are_scored_individually(self):
        expected = [
            ("missing_episode", "A", 1, 2),
            ("missing_episode", "B", 2, 1),
            ("unreadable", "broken", None, None),
        ]
        one = dict(code="missing_episode", path="A", season=1, episode=2)
        observed = [
            one,
            one,
            dict(one, path="B"),
            dict(one, season=2, episode=1),
            dict(code="other", path="broken"),
        ]
        result = sample.score(expected, observed)["by_code"]
        self.assertEqual(result["missing_episode"], dict(tp=1, fp=3, fn=1, precision=0.25, recall=0.5))
        self.assertEqual(result["unreadable"], dict(tp=0, fp=0, fn=1, precision=None, recall=0))
        self.assertEqual(result["other"], dict(tp=0, fp=1, fn=0, precision=0, recall=None))
        self.assertEqual(result["unreleased"], dict(tp=0, fp=0, fn=0, precision=None, recall=None))

    def test_changes_to_either_media_or_existing_plan_fail_verification(self):
        with TemporaryDirectory() as tmp:
            root, state = Path(tmp) / "library", Path(tmp) / "state"
            root.mkdir()
            state.mkdir()
            settings = Settings(root=str(root), state=state)
            for path in (root / "film.mkv", state / "plan.json"):
                path.write_bytes(b"before")
                with (
                    self.subTest(name=path.name),
                    patch(
                        "reelnester.audit.run",
                        side_effect=lambda *_args, **_kwargs: path.write_bytes(b"edited"),
                    ),
                ):
                    with self.assertRaisesRegex(AssertionError, "audit changed"):
                        sample._scan(settings, "quick")

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg and ffprobe"
    )
    def test_real_library_and_staged_rescans(self):
        with (
            patch("socket.socket.connect", side_effect=AssertionError("unexpected network")),
            patch(
                "reelnester.providers.Store._credential", side_effect=AssertionError("credential lookup")
            ),
        ):
            result = sample.evaluate()
        for stage, count in {"quick": 10, "deep": 12, "partial": 6, "repaired": 2}.items():
            with self.subTest(stage=stage):
                data = result["stages"][stage]
                self.assertIsNone(data["by_code"]["identity_unknown"]["recall"])
                self.assertEqual(
                    data["total"], dict(tp=count, fp=0, fn=0, precision=1, recall=1), data["by_code"]
                )
        self.assertTrue(result["ok"])
