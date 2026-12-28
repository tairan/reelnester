"""Synthetic, disposable subtitle files and streams. No library content or provider calls."""

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import probe, subtitle_text
from reelnester import subtitle_media as media

STARTS = (5, 18, 29, 41, 54, 68, 81, 94, 110)


def dialogue(starts=STARTS):
    def stamp(sec):
        return f"00:{sec // 60:02}:{sec % 60:02},000"

    return (
        "\n\n".join(
            f"{i}\n{stamp(t)} --> {stamp(t + 1)}\nThe ferry found a lantern near station {i}."
            for i, t in enumerate(starts, 1)
        ).encode()
        + b"\n"
    )


def record(path):
    st = path.stat()
    return dict(kind="file", size=st.st_size, inode=st.st_ino, mtime=st.st_mtime_ns)


def header(*streams):
    return json.dumps(
        dict(format=dict(format_name="matroska,webm", duration="150"), streams=streams)
    ).encode()


VIDEO = dict(index=0, codec_type="video", tags={"DURATION": "00:02:00.123456789"})
TEXT = dict(index=3, codec_type="subtitle", codec_name="subrip", tags={"language": "zh-Hans"})


class SubtitleMedia(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.video = self.root / "feature.mkv"
        self.video.write_bytes(b"sample")

    def inspect(self):
        return media.inspect_video(self.root, self.video.name, record(self.video), native=True)

    def test_only_the_exact_file_or_matching_mirror_is_read(self):
        sub = self.root / "feature.zh.srt"
        sub.write_bytes(dialogue())
        row = record(sub)
        self.assertEqual(media.read_external(self.root, sub.name, row, native=True), dialogue())
        mirror = dict(row, inode=-1, mtime=row["mtime"] // 100 * 100)
        self.assertEqual(media.read_external(self.root, sub.name, mirror, native=False), dialogue())
        with self.assertRaises(ValueError):
            media.read_external(self.root, sub.name, mirror, native=True)
        with self.assertRaises(ValueError):
            media.read_external(
                self.root, sub.name, dict(mirror, mtime=mirror["mtime"] + 100), native=False
            )
        link = self.root / "link.srt"
        link.symlink_to(sub)
        branch = self.root / "Subs"
        branch.symlink_to(self.root, target_is_directory=True)
        for p in (str(sub), "../" + sub.name, link.name, "Subs/" + sub.name):
            with self.subTest(p=p), self.assertRaises((OSError, ValueError)):
                media.read_external(self.root, p, row, native=True)

    def test_external_byte_limit_and_replacement_during_read(self):
        sub = self.root / "large.srt"
        with sub.open("wb") as out:
            out.truncate(8 * 1024 * 1024 + 1)
        with self.assertRaises(ValueError):
            media.read_external(self.root, sub.name, record(sub), native=True)
        with sub.open("rb+") as out:
            out.truncate(8 * 1024 * 1024)
        self.assertEqual(
            len(media.read_external(self.root, sub.name, record(sub), native=True)), 8 * 1024 * 1024
        )
        sub.write_bytes(dialogue())
        row = record(sub)
        original = os.open

        def swap(*args, **kwargs):
            fd = original(*args, **kwargs)
            sub.rename(self.root / "previous")
            sub.write_bytes(dialogue())
            os.utime(sub, ns=(row["mtime"], row["mtime"]))
            return fd

        with patch.object(os, "open", side_effect=swap), self.assertRaises(ValueError):
            media.read_external(self.root, sub.name, row, native=True)

    def test_only_identified_text_tracks_are_mapped_without_video_or_audio(self):
        image = dict(TEXT, index=1, codec_name="hdmv_pgs_subtitle")
        unknown = dict(TEXT, index=2, codec_name="mystery", tags=dict(language="path/private"))
        cover = dict(VIDEO, index=4, disposition={"attached_pic": 1})
        with patch.object(
            media, "_capture", side_effect=[header(VIDEO, image, unknown, TEXT, cover), dialogue()]
        ) as read:
            info, tracks = self.inspect()
        self.assertEqual(info["status"], "ok")
        self.assertEqual(info["duration_ms"], 120123)
        self.assertEqual([t["status"] for t in info["tracks"]], ["image", "unsupported", "text"])
        self.assertEqual(set(tracks), {3})
        self.assertEqual(len(tracks[3]), 9)
        self.assertNotIn("lantern", json.dumps(info))
        self.assertNotIn("private", json.dumps(info))
        self.assertEqual(read.call_count, 2)
        for call in read.call_args_list:
            cmd = call.args[0]
            self.assertEqual(cmd[cmd.index("-protocol_whitelist") + 1], "file")
            self.assertEqual(cmd[cmd.index("-format_whitelist") + 1], probe.FORMATS)
            self.assertGreater(call.kwargs["timeout"], 0)
            self.assertGreater(call.kwargs["limit"], 0)
        cmd = read.call_args.args[0]
        for flag in ("-nostdin", "-vn", "-an", "-dn"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[cmd.index("-map") + 1], "0:3")
        self.assertEqual(cmd[cmd.index("-c:s") + 1], "srt")
        self.assertEqual(cmd[-3:], ["-f", "srt", "pipe:1"])

    def test_ambiguous_or_missing_video_duration_cannot_inherit_the_container_length(self):
        for video in (
            [],
            [VIDEO, dict(VIDEO, index=1, disposition={"default": 1})],
            [dict(VIDEO, tags={})],
            [dict(VIDEO, tags=dict(DURATION="00:61:00.250"))],
        ):
            with (
                self.subTest(video=video),
                patch.object(media, "_capture", return_value=header(*video, TEXT)) as read,
            ):
                info, tracks = self.inspect()
                self.assertEqual(info["status"], "unsupported")
                self.assertEqual(info["duration_ms"], 0)
                self.assertFalse(tracks)
                self.assertEqual(read.call_count, 1)

    def test_changed_source_or_unavailable_reader_does_not_publish_evidence(self):
        row = record(self.video)
        for root, source, status in (
            (None, row, "unavailable"),
            (self.root, dict(row, size=99), "changed"),
        ):
            with self.subTest(status=status), patch.object(media, "_capture") as run:
                info, tracks = media.inspect_video(root, self.video.name, source, native=True)
                self.assertEqual(info["status"], status)
                self.assertFalse(tracks)
                run.assert_not_called()

        def mutate(cmd, **options):
            if cmd[0] == "ffprobe":
                return header(VIDEO, TEXT)
            self.video.write_bytes(b"changed")
            return dialogue()

        with patch.object(media, "_capture", side_effect=mutate):
            info, tracks = self.inspect()
        self.assertEqual(info["status"], "changed")
        self.assertEqual(info["tracks"], [])
        self.assertFalse(tracks)

    def test_failed_tools_never_expose_a_partial_transcript(self):
        for error in (FileNotFoundError("private"), subprocess.TimeoutExpired("private", 1)):
            with self.subTest(error=error), patch.object(media, "_capture", side_effect=error):
                info, tracks = self.inspect()
                self.assertEqual(info["status"], "unavailable")
                self.assertFalse(tracks)
                self.assertNotIn("private", json.dumps(info))
        with patch.object(media, "_capture", side_effect=[header(VIDEO, TEXT), b"private text"]):
            info, tracks = self.inspect()
            self.assertNotEqual(info["tracks"][0]["status"], "text")
            self.assertFalse(tracks)
            self.assertNotIn("private", json.dumps(info))

    def test_failed_second_track_cannot_leave_a_partial_set_eligible(self):
        streams = header(VIDEO, TEXT, dict(TEXT, index=4))
        for failure in (
            ValueError("oversize"),
            FileNotFoundError("private"),
            subprocess.TimeoutExpired("ffmpeg", 1),
        ):
            with (
                self.subTest(failure=failure),
                patch.object(media, "_capture", side_effect=[streams, dialogue(), failure]),
            ):
                info, tracks = self.inspect()
                self.assertEqual(info["status"], "unavailable")
                self.assertFalse(tracks)
                self.assertTrue(all(track["status"] != "text" for track in info["tracks"]))
                self.assertNotIn("private", json.dumps(info))

    def test_invalid_indices_and_overlarge_stream_lists_never_launch_ffmpeg(self):
        for streams in (
            [VIDEO, TEXT, TEXT],
            [VIDEO, dict(TEXT, index=True)],
            [VIDEO, dict(TEXT, index=-1)],
            [VIDEO, *(dict(TEXT, index=n) for n in range(1, 34))],
        ):
            with (
                self.subTest(count=len(streams)),
                patch.object(media, "_capture", return_value=header(*streams)) as read,
            ):
                info, tracks = self.inspect()
                self.assertNotEqual(info["status"], "ok")
                self.assertFalse(tracks)
                self.assertEqual(read.call_count, 1)

    def test_capture_stops_on_excessive_output_stderr_or_timeout(self):
        for script in (
            "import os; os.write(1, b'x' * 2000000)",
            "import os; os.write(2, b'x' * 2000000)",
            "import time; time.sleep(10)",
        ):
            with (
                self.subTest(script=script),
                self.assertRaises((ValueError, subprocess.SubprocessError)),
            ):
                media._capture([sys.executable, "-B", "-c", script], limit=8192, timeout=0.2)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_real_dual_tracks_and_a_subtitle_beyond_the_video_end(self):
        first, second = self.root / "first.srt", self.root / "second.srt"
        first.write_bytes(dialogue())
        second.write_bytes(dialogue(STARTS[:-1] + (131,)))
        for suffix, codec, language in (("mkv", "subrip", "zh-Hans"), ("mp4", "mov_text", "zho")):
            with self.subTest(suffix=suffix):
                output = self.root / f"dual.{suffix}"
                subprocess.run(
                    [
                        "ffmpeg",
                        "-nostdin",
                        "-v",
                        "error",
                        "-f",
                        "lavfi",
                        "-i",
                        "color=c=blue:s=128x96:r=1:d=120",
                        "-i",
                        str(first),
                        "-i",
                        str(second),
                        "-map",
                        "0:v:0",
                        "-map",
                        "1:s:0",
                        "-map",
                        "2:s:0",
                        "-c:v",
                        "mpeg4",
                        "-threads",
                        "1",
                        "-c:s",
                        codec,
                        "-metadata:s:s:0",
                        "language=eng",
                        "-metadata:s:s:1",
                        "language=" + language,
                        "-disposition:s:0",
                        "default+forced",
                        "-disposition:s:1",
                        "hearing_impaired",
                        str(output),
                    ],
                    check=True,
                    timeout=30,
                )
                before = {p.name: record(p) for p in self.root.iterdir()}
                info, cues = media.inspect_video(
                    self.root, output.name, before[output.name], native=True
                )
                self.assertEqual(info["status"], "ok")
                self.assertEqual(info["duration_ms"], 120000)
                self.assertEqual([t["codec"] for t in info["tracks"]], [codec, codec])
                self.assertEqual([t["language"] for t in info["tracks"]], ["eng", language])
                self.assertEqual([t["forced"] for t in info["tracks"]], [True, False])
                self.assertEqual([t["sdh"] for t in info["tracks"]], [False, True])
                self.assertEqual([t["default"] for t in info["tracks"]], [True, False])
                self.assertEqual([t[0] for t in cues[1]], [sec * 1000 for sec in STARTS])
                self.assertEqual(cues[2][-1][1], 132000)
                external = media.read_external(self.root, first.name, before[first.name], native=True)
                _, parsed = subtitle_text.parse(external, ".srt")
                result = subtitle_text.compare(parsed, cues[1])
                self.assertEqual((result["status"], result["anchors"]), ("aligned", 9))
                with self.assertRaises(ValueError):
                    subtitle_text.render_srt(cues[2], 0, info["duration_ms"])
                self.assertNotIn("lantern", json.dumps(info))
                self.assertEqual({p.name: record(p) for p in self.root.iterdir()}, before)
