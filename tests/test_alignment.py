"""Offline checks for the narrowly scoped same-episode runtime exception."""

import random
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reelnester import alignment
from reelnester.quality import choose
from tests.test_selection import probe


class AlignmentTests(unittest.TestCase):
    def setUp(self):
        self.pair = ("short.mkv", "long.mkv")
        self.probes = {"short.mkv": probe(seconds=3000), "long.mkv": probe(width=1280, seconds=3060)}
        self.match = dict(
            shorter="short.mkv",
            longer="long.mkv",
            offsets=[60, 60.1, 59.9],
            correlations=[0.93, 0.9, 0.98],
        )

    def test_offset_refinement_and_silence(self):
        rng = random.Random(612)
        reference = [rng.randint(-1000, 1000) for _ in range(4800)]
        search = [0] * 5123 + reference + [0] * 200
        value, offset = alignment._correlate(reference, search)
        self.assertEqual((value, offset), (1, 0.123))
        self.assertLess(alignment._correlate([0] * 500, [0] * 800)[0], 0.85)

    def test_scope_and_required_windows(self):
        self.assertFalse(alignment.needs_alignment(3000, 3030))
        self.assertTrue(alignment.needs_alignment(3000, 3120))
        self.assertFalse(alignment.needs_alignment(3000, 3121))
        self.assertFalse(alignment.needs_alignment(1000, 1041))
        self.assertIsNone(choose(self.pair, (), self.probes, {}).winner)
        self.assertEqual(choose(self.pair, (), self.probes, {}, [self.match]).winner, self.pair[0])
        for changes in (
            dict(offsets=[60, 60]),
            dict(offsets=[0, 0, 60]),
            dict(offsets=[30, 30, 30]),
            dict(correlations=[1, 1, 0.84]),
            dict(shorter="unrelated.mkv"),
            dict(longer="other.mkv"),
        ):
            with self.subTest(changes=changes):
                check = [dict(self.match, **changes)]
                self.assertIsNone(choose(self.pair, (), self.probes, {}, check).winner)

    def test_incomplete_observations_cannot_authorize_a_duration_exception(self):
        for value in ({"width": 1920}, {"seconds": "n/a"}, {"seconds": 0}, [3000]):
            with self.subTest(value=value):
                probes = {**self.probes, self.pair[0]: value}
                self.assertEqual(alignment.measure({}, [self.pair], probes, Path("."), native=True), [])
        for check in (
            {},
            dict(self.match, offsets=None),
            dict(self.match, correlations=[True] * 3),
            dict(self.match, offsets=["60"] * 3),
        ):
            with self.subTest(check=check):
                self.assertIsNone(choose(self.pair, (), self.probes, {}, [check]).winner)

    def test_collection_is_bounded_and_drops_changed_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            rows = {}
            for p in self.pair:
                (root / p).touch()
                st = (root / p).stat()
                rows[p] = dict(inode=st.st_ino, size=st.st_size, mtime=st.st_mtime_ns)

            def measure():
                return alignment.measure(
                    rows, [self.pair, (*self.pair, "other.mkv")], self.probes, root, native=True
                )

            with (
                patch.object(alignment, "_samples", return_value=[]) as sample,
                patch.object(alignment, "_correlate", return_value=(1.0, 60.0)),
            ):
                self.assertEqual(measure(), [dict(self.match, offsets=[60] * 3, correlations=[1] * 3)])
                self.assertEqual(sample.call_count, 6)
                sample.side_effect = subprocess.TimeoutExpired("ffmpeg", 1)
                self.assertEqual(measure(), [])

                def mutate(*args):
                    (root / self.pair[0]).write_bytes(b"new")
                    return []

                sample.side_effect = mutate
                self.assertEqual(measure(), [])
