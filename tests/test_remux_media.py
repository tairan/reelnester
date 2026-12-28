"""Real, disposable MKVs covering stream identity, Matroska defaults and B frames."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import remux_media as media


def _encode(path, *args):
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-n", *args, "-threads", "1", path], check=True, timeout=20
    )


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class RemuxMedia(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = Path(cls.enterClassContext(TemporaryDirectory()))
        cls.primary, cls.donor = folder / "main.mkv", folder / "other.mkv"
        text, chapters = folder / "text.srt", folder / "chapters.ffmeta"
        text.write_text("1\n00:00:00,500 --> 00:00:01,100\nSynthetic cue\n", encoding="utf-8")
        chapters.write_text(
            ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1000\ntitle=First\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=1000\nEND=2000\ntitle=Last\n",
            encoding="utf-8",
        )
        _encode(
            cls.primary,
            *"-f lavfi -i testsrc2=size=128x96:rate=24000/1001:duration=2".split(),
            *"-f lavfi -i sine=frequency=305:sample_rate=48000:duration=2".split(),
            "-i",
            chapters,
            *"-map 0:v -map 1:a -map_chapters 2 -c:v libx264 -bf 3 -c:a aac".split(),
            *"-metadata:s:a language=eng -disposition:0 0 -disposition:1 0".split(),
        )
        _encode(
            cls.donor,
            "-i",
            cls.primary,
            *"-f lavfi -i sine=frequency=365:sample_rate=48000:duration=2".split(),
            "-i",
            text,
            *"-map 0 -map 1:a -map 2:s -map_chapters 0 -c copy -c:a:1 flac".split(),
            *"-metadata:s:a:1 language=fra -metadata:s:s language=zh-Hant-HK -metadata:s:s title=繁體".split(),
            *"-disposition:0 0 -disposition:1 0 -disposition:2 0 -disposition:3 forced+hearing_impaired".split(),
        )

    def test_no_chapters_or_subtitles_and_only_donor_audio_is_default(self):
        main, other, output = (
            self.primary.with_name(name) for name in ("first.mkv", "second.mkv", "video.partial")
        )
        _encode(
            main,
            *"-f lavfi -i testsrc2=size=128x96:rate=12:duration=3".split(),
            *"-f lavfi -i sine=frequency=305:sample_rate=8000:duration=3".split(),
            *"-c:v ffv1 -c:a flac -disposition:0 0 -disposition:1 0".split(),
        )
        _encode(
            other,
            "-i",
            main,
            *"-f lavfi -i sine=frequency=380:sample_rate=8000:duration=3".split(),
            *"-map 0 -map 1:a -c copy -c:a:1 flac -disposition:0 0 -disposition:1 0 -disposition:2 default".split(),
        )
        proof = media.plan(main, other, [2])
        with output.open("xb") as handle:
            media.mux(main, other, [2], handle.fileno(), proof)
        result = media.verify(output, proof)
        self.assertEqual(result["chapters"], [])
        self.assertEqual([s["default"] for s in result["streams"]], [False, False, True])
        self.assertEqual([s["codec"] for s in result["streams"]], ["ffv1", "flac", "flac"])

    def test_reordered_donor_tracks_preserve_every_stream_and_chapter(self):
        tracks = [3, 2]
        proof = media.plan(self.primary, self.donor, tracks)
        frozen = json.dumps(proof, allow_nan=False)
        self.assertNotIn(str(self.primary.parent), frozen)
        self.assertNotIn("Synthetic cue", frozen)
        output = self.primary.with_name("new.partial")
        with output.open("xb") as handle:
            media.mux(self.primary, self.donor, tracks, handle.fileno(), json.loads(frozen))
        result = media.verify(output, proof)
        self.assertTrue(result["decoded"])
        streams = result["streams"]
        self.assertEqual([s["index"] for s in streams], [0, 1, 2, 3])
        self.assertEqual([s["codec"] for s in streams], ["h264", "aac", "subrip", "flac"])
        self.assertEqual([s["language"] for s in streams], ["", "eng", "zh-Hant-HK", "fra"])
        self.assertFalse(any(s["default"] for s in streams))
        self.assertEqual(streams[2]["title"], "繁體")
        self.assertTrue(streams[2]["forced"])
        self.assertIn("hearing_impaired", streams[2]["disposition"])
        self.assertEqual([c["title"] for c in result["chapters"]], ["First", "Last"])
        expected = proof["primary"]["measurements"] + [proof["donor"]["measurements"][i] for i in tracks]
        self.assertEqual(result["measurements"], expected)
        # An otherwise playable stream with different packet contents is not an approved result.
        changed = json.loads(frozen)
        changed["primary"]["measurements"][0]["packet_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            media.verify(output, changed)
        with self.assertRaises(ValueError):
            media.verify(self.donor, proof)

    def test_existing_output_and_different_selection_are_refused(self):
        proof = media.plan(self.primary, self.donor, [2])
        output = self.primary.with_name("occupied.mkv")
        with output.open("xb") as handle, self.assertRaises(ValueError):
            media.mux(self.primary, self.donor, [3], handle.fileno(), proof)
        self.assertEqual(output.read_bytes(), b"")
        output.write_bytes(b"keep")
        with output.open("r+b") as handle, self.assertRaises(ValueError):
            media.mux(self.primary, self.donor, [2], handle.fileno(), proof)
        self.assertEqual(output.read_bytes(), b"keep")

    def test_matching_subtitle_packets_that_do_not_decode_are_rejected(self):
        # Copying the exact payload and timestamps is insufficient for playable output.
        broken = self.donor.with_name("bad-text.mkv")
        source = self.donor.read_bytes()
        self.assertEqual(source.count(b"Synthetic cue"), 1)
        broken.write_bytes(source.replace(b"Synthetic cue", b"\xffynthetic cue"))
        proof = media.plan(self.primary, broken, [3])
        output = self.donor.with_name("bad-text.partial")
        with output.open("xb") as handle:
            media.mux(self.primary, broken, [3], handle.fileno(), proof)
        with self.assertRaisesRegex(ValueError, "media tool"):
            media.verify(output, proof)

    def test_unsupported_output_protocol_cannot_fall_back_to_a_filename(self):
        proof = media.plan(self.primary, self.donor, [2])
        output = self.primary.with_name("protected.partial")
        stray = self.primary.with_name("unexpected.mkv")
        capture = media.capture
        for target in ("unsupported:", str(stray)):

            def change_output(args, **kwargs):
                self.assertEqual(
                    args[-5:], ["-protocol_whitelist", "fd", "-fd", str(handle.fileno()), "fd:"]
                )
                return capture([*args[:-1], target], **kwargs)

            with (
                self.subTest(target=target),
                output.open("wb") as handle,
                patch.object(media, "capture", side_effect=change_output),
                self.assertRaises(ValueError),
            ):
                media.mux(self.primary, self.donor, [2], handle.fileno(), proof)
            self.assertEqual(output.read_bytes(), b"")
            self.assertFalse(stray.exists())

    def test_selection_must_use_unique_global_audio_or_subtitle_indices(self):
        for tracks in ([], [0], [-1], [2, 2], [True], [4]):
            with self.subTest(tracks=tracks), self.assertRaises(ValueError):
                media.plan(self.primary, self.donor, tracks)

    def test_conflicting_headers_are_rejected_before_mux(self):
        revised = self.primary.with_name("revised.ffmeta")
        original = self.primary.with_name("chapters.ffmeta").read_text(encoding="utf-8")
        revised.write_text(original.replace("=1000\n", "=1001\n"), encoding="utf-8")
        for label, flags in (
            ("missing", ["-map_chapters", "-1"]),
            ("defaults", ["-disposition:1", "default", "-disposition:2", "default"]),
            ("ass", ["-c:s", "ass"]),
            ("shifted", ["-map_chapters", "1"]),
        ):
            with self.subTest(label=label):
                other = self.donor.with_name(f"{label}.mkv")
                _encode(other, "-i", self.donor, "-i", revised, "-map", "0", "-c", "copy", *flags)
                with self.assertRaises(ValueError):
                    media.plan(self.primary, other, [1, 2, 3])
