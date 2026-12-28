"""Exercise actual audio and video decoding on deterministic disposable edits."""

import json
import shutil
import subprocess
import tempfile
import unittest
from itertools import pairwise
from pathlib import Path

from tests.content_samples import generate


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg and ffprobe")
class ContentMedia(unittest.TestCase):
    def test_window_evidence_and_offline_classification(self):
        from reelnester import avmatch, probe

        # Each expected class follows the edits in the generator. No measurements
        # or current classifier output are used to build the reference labels.
        cases = ("transcode", "intro", "partial", "cut", "tail", "different", "uncertain", "mismatch")
        records = {}
        with tempfile.TemporaryDirectory() as tmp:
            clips = generate(Path(tmp) / "素材")
            # The first stream matches. A second, unrelated non-default angle
            # prevents ranking but must not suppress advisory first-stream sampling.
            angles = Path(tmp) / "angles.mkv"
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-nostdin",
                    "-i",
                    clips["base"],
                    "-i",
                    clips["different"],
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:v:0",
                    "-map",
                    "0:a:0",
                    "-c",
                    "copy",
                    "-disposition:v:0",
                    "0",
                    "-disposition:v:1",
                    "0",
                    "-default_mode",
                    "passthrough",
                    angles,
                ],
                check=True,
                timeout=30,
            )
            self.assertFalse(probe.read_quality(angles))
            first_stream = avmatch.measure(angles, clips["transcode"])
            self.assertEqual(avmatch.classify(first_stream), "transcode")
            self.assertEqual(len(first_stream["windows"]), 5)
            # Both use the same pictures, one with a replacement audio track.
            same_picture = avmatch.measure(clips["different"], clips["mismatch"])
            for number, kind in enumerate(cases):
                with self.subTest(measure=kind):
                    left = clips["black" if kind == "uncertain" else "base"]
                    # Keep edit labels out of the paths supplied to the matcher.
                    right = clips[kind].rename(clips[kind].with_stem(f"take-{number}"))
                    record = avmatch.measure(left, right)
                    frozen = json.dumps(record, allow_nan=False)
                    self.assertNotIn(tmp, frozen)
                    records[kind] = json.loads(frozen)

        # Replay after deleting the sources. A low-information pair must never
        # look like a transcode just because both screens and tracks are blank.
        self.assertEqual(avmatch.classify(same_picture), "uncertain")
        self.assertEqual(len(same_picture["windows"]), 5)
        for window in same_picture["windows"]:
            self.assertLess(window["audio"], 0.85)
            self.assertGreaterEqual(window["video"], 0.90)
        for kind, record in records.items():
            with self.subTest(expected=kind):
                expected_class = "uncertain" if kind == "mismatch" else kind
                self.assertEqual(avmatch.classify(record), expected_class, record)
                self.assertTrue(record.get("uncertainty"))
                if kind == "uncertain":
                    self.assertTrue(record.get("error"))
                    continue
                self.assertFalse(record.get("error"))
                duration = {"intro": 39, "cut": 39, "tail": 33}.get(kind, 36)
                for observed, expected in zip(record["seconds"], (36, duration), strict=True):
                    self.assertAlmostEqual(observed, expected, delta=0.2)
                windows = record["windows"]
                self.assertEqual(len(windows), 5)
                for first, second in pairwise(windows):
                    self.assertLessEqual(first["start"] + first["duration"], second["start"])
                if kind == "intro":
                    left, right = record["uncovered_head"]
                    self.assertAlmostEqual(right - left, 3, delta=0.15)
                if kind == "tail":
                    left, right = record["uncovered_tail"]
                    self.assertAlmostEqual(left - right, 3, delta=0.15)
                if kind == "different":
                    continue
                if kind == "mismatch":
                    for window in windows:
                        self.assertGreaterEqual(window["audio"], 0.85)
                        self.assertLess(window["video"], 0.90)
                elif kind == "partial":
                    self.assert_match(windows[2], 0)
                elif kind == "cut":
                    self.assert_match(windows[0], 0)
                    self.assert_match(windows[-1], 3)
                else:
                    for window in windows:
                        self.assert_match(window, 3 if kind == "intro" else 0)

    def assert_match(self, window, offset):
        self.assertAlmostEqual(window["offset"], offset, delta=0.15)
        self.assertGreaterEqual(window["audio"], 0.85)
        self.assertGreaterEqual(window["video"], 0.90)
