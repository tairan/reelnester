"""Read-only comparison of synthetic audio and image windows, without any media tools."""

import json
import random
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from reelnester import avmatch


def evidence(delta=0, offsets=(0, 0, 0, 0, 0), weak=()):
    windows = []
    for i, offset in enumerate(offsets):
        score = 0.2 if i in weak else 0.96
        start = 0.5 + i * 7.25 - (offset if delta < 0 else 0)
        windows.append(dict(start=start, duration=6, offset=offset, audio=score, video=score))
    return dict(seconds=[36 - min(0, delta), 36 + max(0, delta)], windows=windows)


class ClassificationTests(unittest.TestCase):
    def test_ordered_offsets_distinguish_intro_middle_and_missing_tail_in_either_direction(self):
        for delta in (3, -3):
            for record, label in (
                (evidence(delta, [delta] * 5), "intro"),
                (evidence(delta, (0, 0, 0, delta, delta), weak=(2,)), "cut"),
                (evidence(delta), "tail"),
                (evidence(delta, (0, delta, 0, delta, 0)), "uncertain"),
            ):
                with self.subTest(delta=delta, label=label):
                    self.assertEqual(avmatch.classify(record), label)

    def test_replay_needs_audio_and_video_beyond_a_shared_fragment(self):
        for weak, label in (
            ((), "transcode"),
            ((0,), "intro"),
            ((0, 1, 3, 4), "partial"),
            ((0, 1, 2, 3, 4), "different"),
        ):
            record = json.loads(json.dumps(evidence(weak=weak)))
            self.assertEqual(avmatch.classify(record), label)
        for key in ("audio", "video"):
            record = evidence()
            for window in record["windows"]:
                window[key] = 0
            self.assertEqual(avmatch.classify(record), "uncertain")

    def test_replay_rejects_malformed_incomplete_overlapping_or_conflicting_windows(self):
        touching = evidence()["windows"][:3]
        for i, window in enumerate(touching):
            window.update(start=0.5 + 6 * i, offset=0.2 - 0.1 * i)
        for record in (
            None,
            {},
            dict(evidence(), error="timeout"),
            dict(evidence(), seconds=[0, 36]),
            dict(evidence(), windows=evidence()["windows"][:2]),
            dict(evidence(), windows=evidence()["windows"][1:4]),
            dict(evidence(), windows=evidence()["windows"][:1] * 5),
            dict(seconds=[19, 19], windows=touching),
            evidence(offsets=(0, 0, 0.7, 0, 0)),
            evidence(offsets=(0, 0, 1, 0, 0), weak=(1, 3, 4)),
        ):
            with self.subTest(record=record):
                self.assertEqual(avmatch.classify(record), "uncertain")
        for field, bad in (
            ("duration", -1),
            ("offset", float("inf")),
            ("video", 1.2),
            ("audio", True),
            ("start", float("nan")),
        ):
            record = evidence()
            record["windows"][1][field] = bad
            self.assertEqual(avmatch.classify(record), "uncertain")


class MeasurementTests(unittest.TestCase):
    def test_weak_audio_peak_must_not_shift_identical_pictures_out_of_alignment(self):
        def noise(path, start, duration):
            rng = random.Random(f"{path}-{start}")
            return [rng.randint(-2048, 2048) for _ in range(round(duration * 1000))]

        def frames(path, start, duration):
            return random.Random(start).randbytes(16 * 12 * 24)

        with (
            patch.object(avmatch.probe, "read_sample_info", return_value=dict(seconds=36, audio="aac")),
            patch.object(avmatch.alignment, "_samples", side_effect=noise),
            patch.object(avmatch.alignment, "_correlate", return_value=(0.25, -2)),
            patch.object(avmatch, "_frames", side_effect=frames),
        ):
            record = avmatch.measure(Path("a"), Path("b"))
        self.assertEqual(avmatch.classify(record), "uncertain")
        self.assertEqual(len(record["windows"]), 5)
        for window in record["windows"]:
            self.assertEqual(window["offset"], 0)
            self.assertEqual(window["video"], 1)
            self.assertLess(window["audio"], 0.85)

    def test_cover_and_no_usable_audio_do_not_authorize_sampling(self):
        cover = dict(codec_type="video", width=500, disposition={"attached_pic": 1})
        picture = dict(codec_type="video", width=128, height=96, codec_name="mpeg4")
        audio = dict(codec_type="audio", codec_name="aac")
        for streams in ([cover, audio], [picture], [picture, dict(audio, codec_name="unknown"), audio]):
            with (
                self.subTest(streams=streams),
                patch.object(
                    avmatch.probe,
                    "_inspect",
                    return_value={"format": {"duration": "36.0"}, "streams": streams},
                ),
                patch.object(avmatch.alignment, "_samples") as samples,
            ):
                record = avmatch.measure(Path("a"), Path("b"))
                self.assertEqual(record["error"], "invalid_media")
                samples.assert_not_called()

    def test_probe_or_decoder_errors_remain_private_and_cannot_support_a_match(self):
        for failure, code in (
            (FileNotFoundError("private"), "tool_missing"),
            (subprocess.TimeoutExpired("private", 10), "timeout"),
            (subprocess.CalledProcessError(1, "private"), "decode_failed"),
        ):
            with patch.object(avmatch.probe, "read_sample_info", side_effect=failure):
                record = avmatch.measure(Path("private-a"), Path("private-b"))
                self.assertEqual(record["error"], code)
                self.assertEqual(avmatch.classify(record), "uncertain")
                self.assertNotIn("private", json.dumps(record, allow_nan=False))

    def test_out_of_scope_duration_rejected_before_decoding(self):
        for lengths, code in (((9, 10), "too_short"), ((1000, 1121), "duration_gap")):
            probes = [dict(seconds=n, audio="aac") for n in lengths]
            with (
                patch.object(avmatch.probe, "read_sample_info", side_effect=probes),
                patch.object(avmatch.alignment, "_samples") as samples,
            ):
                record = avmatch.measure(Path("a"), Path("b"))
                self.assertEqual(record["error"], code)
                samples.assert_not_called()

    def test_static_black_silent_and_repeated_content_are_not_distinct_matches(self):
        rng = random.Random(91)
        audio = [rng.randint(-1270, 1270) for _ in range(6000)]
        frame = rng.randbytes(16 * 12)
        moving = rng.randbytes(16 * 12 * 24)
        for clip, frames, code in (
            ([0] * 6000, moving, "low_information"),
            (audio, bytes(len(moving)), "low_information"),
            (audio, frame * 24, "low_information"),
            (audio, moving, "repeated"),
        ):
            with (
                self.subTest(code=code),
                patch.object(
                    avmatch.probe, "read_sample_info", return_value=dict(seconds=36, audio="aac")
                ),
                patch.object(avmatch.alignment, "_samples", return_value=clip),
                patch.object(avmatch.alignment, "_correlate", return_value=(1, -5)),
                patch.object(avmatch, "_frames", return_value=frames),
            ):
                record = avmatch.measure(Path("a"), Path("b"))
                self.assertEqual(record["error"], code)
                self.assertEqual(avmatch.classify(record), "uncertain")
