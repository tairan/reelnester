"""Packet identity, playback clocks and bounded local reads on disposable data."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reelnester import remux_media
from reelnester import remux_packets as packets
from tests.content_samples import _encode
from tests.remux_acceptance import prepare


def stream(index, kind, codec, rate="25/1", sample_rate=48000):
    return dict(
        index=index,
        type=kind,
        codec=codec,
        time_base="1/1000",
        avg_frame_rate=rate,
        r_frame_rate=rate,
        sample_rate=sample_rate,
    )


def packet(index, pts, duration, payload=0):
    return (
        f"stream_index={index}|pts={pts}|duration={duration}|size=7|data_hash=SHA256:{payload:064x}"
    ).encode()


def audio_frames(audio):
    # These fixtures use 20 ms packets at 48 kHz.
    for row in audio:
        yield row.split(b"|duration=")[0] + b"|nb_samples=960"


class PacketTests(unittest.TestCase):
    def setUp(self):
        self.streams = [
            stream(0, "video", "h264"),
            stream(1, "audio", "flac"),
            stream(2, "subtitle", "subrip"),
        ]
        self.video = [packet(0, t, 40, t) for t in range(0, 1000, 40)]
        self.audio = [packet(1, t, 20, t) for t in range(0, 1000, 20)]
        self.cues = [packet(2, 0, 100), packet(2, 800, 200)]

    def observe(self, *, video=None, audio=None, cues=None):
        rows = [
            *(self.video if video is None else video),
            *(self.audio if audio is None else audio),
            *(self.cues if cues is None else cues),
        ]
        frames = audio_frames(self.audio if audio is None else audio)
        with patch.object(packets, "_lines", side_effect=[(row for row in rows), frames]):
            return packets.measure(Path("private.mkv"), self.streams)

    def test_presentation_order_and_coded_order_are_distinct(self):
        original = self.observe()
        self.streams.reverse()
        moved = self.video.copy()
        moved[1], moved[2] = moved[2], moved[1]
        changed = self.observe(video=moved)
        packets.compare(original, changed)
        packets.compare(original, [dict(changed[0], frame_rate="50/2"), *changed[1:]])
        self.assertEqual(original[0]["pts_sha256"], changed[0]["pts_sha256"])
        for name in ("packet_sha256", "timing_sha256"):
            self.assertNotEqual(original[0][name], changed[0][name])
        self.assertEqual(original[0]["payload_bytes"], 25 * 7)
        self.assertEqual(original[0]["packet_count"], 25)
        self.assertEqual(original[1:], changed[1:])
        self.assertNotIn("private", json.dumps(original))
        for key, value in (("pts_sha256", "0" * 64), ("packet_count", 24), ("frame_rate", "24999/1000")):
            with self.subTest(field=key), self.assertRaises(ValueError):
                packets.compare(original, [dict(original[0], **{key: value}), *original[1:]])

    def test_split_rows_retain_packet_identity_and_truncation_is_fatal(self):
        body = b"\n".join(self.video + self.audio + self.cues) + b"\n"
        expected = self.observe()
        for data in (body, body[:-1]):
            blocks = (data[i : i + 73] for i in range(0, len(data), 73))
            frames = (row + b"\n" for row in audio_frames(self.audio))
            with patch.object(packets, "chunks", side_effect=[blocks, frames]):
                if data == body:
                    self.assertEqual(packets.measure(Path("private.mkv"), self.streams), expected)
                else:
                    with self.assertRaises(ValueError):
                        packets.measure(Path("private.mkv"), self.streams)

    def test_missing_truncated_or_misidentified_audio_frames_fail_closed(self):
        body = self.video + self.audio + self.cues
        frames = list(audio_frames(self.audio))
        for bad in (
            [],
            frames[1:],
            frames[:-1],
            [b"stream_index=0|pts=0|nb_samples=960"],
            [b"truncated"],
        ):
            with (
                self.subTest(count=len(bad)),
                patch.object(packets, "_lines", side_effect=[(p for p in body), (f for f in bad)]),
                self.assertRaises(ValueError),
            ):
                packets.measure(Path("private.mkv"), self.streams)

    def test_reject_variable_rate_drift_missing_or_damaged_packets(self):
        for replacement in (packet(0, 412, 40), packet(0, 400, 42), self.video[9], b"", b"truncated"):
            with self.subTest(row=replacement), self.assertRaises(ValueError):
                self.observe(video=[*self.video[:10], replacement, *self.video[11:]])
        for changes in (
            dict(avg_frame_rate="0/0"),
            dict(r_frame_rate="24/1"),
            dict(time_base="1/90000"),
        ):
            self.streams[0] = dict(stream(0, "video", "h264"), **changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.observe()

    def test_every_audio_track_including_nondefault_must_be_contiguous_and_in_sync(self):
        self.streams.append(stream(3, "audio", "flac"))
        extra = [packet(3, t, 20) for t in range(0, 1000, 20)]
        for track in ([], extra[3:], extra[:-3], extra[:20] + extra[21:], extra[:21] + extra[20:]):
            with self.subTest(length=len(track)), self.assertRaises(ValueError):
                self.observe(audio=self.audio + track)
        self.observe(audio=self.audio + [packet(3, t, 20) for t in range(50, 1050, 20)])

    def test_all_cues_must_be_positive_and_inside_video_even_if_overlapping(self):
        for cues in ([], [packet(2, -1, 10)], [packet(2, 200, 0)], [packet(2, 1, 1000), self.cues[-1]]):
            with self.subTest(cues=cues), self.assertRaises(ValueError):
                self.observe(cues=cues)

    def test_probe_failure_timeout_and_oversized_output_are_private(self):
        real = subprocess.Popen
        children = []
        for script in (
            "print('private', file=__import__('sys').stderr)",
            "import time; print('x'*5000, end='', flush=True); time.sleep(20)",
            "import time; print('invalid', flush=True); time.sleep(20)",
            "import time; time.sleep(20)",
        ):

            def spawn(args, **kwargs):
                self.assertEqual(args[args.index("-protocol_whitelist") + 1], "file")
                self.assertEqual(args[args.index("-format_whitelist") + 1], "matroska,webm")
                children.append(real([sys.executable, "-c", script], **kwargs))
                return children[-1]

            with (
                self.subTest(script=script),
                patch.object(packets, "_TIMEOUT", 0.3),
                patch.object(subprocess, "Popen", side_effect=spawn),
                self.assertRaises(ValueError) as error,
            ):
                packets.measure(Path("private.mkv"), self.streams)
            self.assertNotIn("private", str(error.exception))
            self.assertIsNotNone(children[-1].returncode)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_aac_preroll_and_fractional_b_frames_survive_copy(self):
        streams = [stream(0, "video", "h264", "24000/1001"), stream(1, "audio", "aac", sample_rate=8000)]
        with tempfile.TemporaryDirectory() as tmp:
            source, copied = Path(tmp) / "source.mkv", Path(tmp) / "copy.mkv"
            _encode(
                source,
                *"-f lavfi -i testsrc2=rate=24000/1001:size=64x64:duration=2".split(),
                *"-f lavfi -i sine=sample_rate=8000:duration=2 -c:v libx264 -bf 2 -c:a aac".split(),
            )
            _encode(
                copied, "-copyts", "-i", source, *"-map 0 -c copy -avoid_negative_ts disabled".split()
            )
            before = packets.measure(source, streams)
            self.assertEqual(before, packets.measure(copied, streams))
            self.assertEqual(before[0]["packet_count"], 48)
            self.assertEqual((before[1]["start_ms"], before[1]["end_ms"]), (0, 2000))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_donor_audio_can_drift_in_the_middle_without_moving_either_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            sample = prepare(Path(tmp))
            source = sample["root"] / sample["donor"]
            shifted = Path(tmp) / "drift.mkv"
            # The second audio stream drifts 1 ms per packet to +165 ms,
            # returns at the same pace and ends exactly on the original clock.
            _encode(
                shifted,
                "-i",
                source,
                *"-map 0 -c copy -default_mode passthrough -map_chapters 0 -bsf:a:1".split(),
                r"setts=ts=TS+max(0\,min(N\,330-N))",
            )
            original = packets.measure(source, remux_media.catalog(source)["streams"])
            self.assertEqual(original[2]["packet_count"], 500)
            with self.assertRaisesRegex(ValueError, "采样时钟"):
                packets.measure(shifted, remux_media.catalog(shifted)["streams"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_fractional_sample_periods_use_actual_frames_including_aac_trimming(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "fractional.mkv"
            _encode(
                source,
                *"-f lavfi -i color=rate=25:size=64x64:duration=12".split(),
                *"-f lavfi -i sine=sample_rate=44100:duration=12".split(),
                *"-map 0 -map 1 -map 1 -c:v ffv1 -c:a:0 aac -c:a:1 flac".split(),
            )
            evidence = packets.measure(source, remux_media.catalog(source)["streams"])
            for track in evidence[1:]:
                self.assertEqual(track["sample_count"], 12 * 44100)
