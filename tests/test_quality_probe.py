"""Technical evidence for already approved duplicate candidates. No external tools required."""

import json
import os
import subprocess
import tempfile
import time
import unittest
from itertools import permutations
from pathlib import Path
from unittest.mock import patch

from reelnester import probe, quality
from tests.test_planner import snapshot
from tests.test_selection import build
from tests.test_selection import probe as measurement


def movie(**kwargs):
    track = dict(codec_type="video", codec_name="hevc", width=3840, height=1600)
    return {**track, **kwargs}


def result(*streams, duration="7234.6", bitrate="51000000"):
    return {
        "format": {"duration": duration, "bit_rate": bitrate, "tags": {"title": "discard this"}},
        "streams": list(streams),
    }


class QualityTests(unittest.TestCase):
    def test_tracks_cover_art_and_untrusted_text(self):
        payload = result(
            movie(disposition={"attached_pic": 1}, codec_name="mjpeg"),
            movie(pix_fmt="yuv420p10le", color_transfer="smpte2084", bit_rate="46000000"),
            dict(codec_type="audio", codec_name="aac", channels=2, tags={"language": "ENG"}),
            dict(codec_type="audio", codec_name="ac3", channels=6, bit_rate="384000"),
            dict(codec_type="subtitle", tags={"language": "fra", "title": "discard this"}),
            dict(codec_type="subtitle", tags={"language": "not a language"}),
        )
        self.assertEqual(
            probe.clean_quality(payload),
            dict(
                codec="hevc",
                seconds=7235,
                width=3840,
                height=1600,
                bit_depth=10,
                hdr="PQ",
                video_bitrate=46000000,
                bitrate=51000000,
                audio=[
                    dict(codec="aac", channels=2, language="eng", bitrate=0),
                    dict(codec="ac3", channels=6, language="und", bitrate=384000),
                ],
                subtitles=["fra", "und"],
            ),
        )

    def test_only_independent_audio_tracks(self):
        audio = dict(codec_type="audio", codec_name="aac", channels=8)
        ignore = [
            "comment",
            "dependent",
            "disabled",
            "metadata",
            "descriptions",
            "visual_impaired",
            "clean_effects",
        ]
        streams = [dict(audio, disposition={name: 1}) for name in ignore]
        streams += [dict(audio, channels=0), dict(audio, codec_name="unknown")]
        streams.append(dict(audio, channels=2, disposition={"default": 0}, tags={"BPS": "128000"}))
        data = probe.clean_quality(result(movie(), *streams))
        self.assertEqual(data["audio"], [dict(codec="aac", channels=2, language="und", bitrate=128000)])

    def test_unknown_data_stays_unknown_and_bitrate_belongs_to_the_stream(self):
        info = probe.clean_quality(result(movie()))
        self.assertEqual((info["video_bitrate"], info["bitrate"]), (0, 51000000))
        self.assertEqual((info["bit_depth"], info["hdr"]), (0, ""))
        for tag in ("BPS", "BPS-eng"):
            data = probe.clean_quality(result(movie(tags={tag: "12500000"})))
            self.assertEqual(data["video_bitrate"], 12500000)
        for stream, expected in [
            (movie(tags={"BPS": "garbage"}), 0),
            (movie(tags={"BPS": "-1"}), 0),
            (movie(tags={"BPS": "22000", "BPS-eng": "44000"}), 0),
            (movie(bit_rate="10000", tags={"BPS": "22000"}), 10000),
        ]:
            data = probe.clean_quality(result(stream, bitrate="N/A"))
            self.assertEqual((data["video_bitrate"], data["bitrate"]), (expected, 0))

    def test_depth_and_hdr_require_explicit_metadata(self):
        for fmt, depth in (("yuv420p", 8), ("yuv422p12le", 12), ("p010le", 10), ("unknown", 0)):
            self.assertEqual(probe.clean_quality(result(movie(pix_fmt=fmt)))["bit_depth"], depth)
        for trc, side, hdr in [
            ("bt709", "", "SDR"),
            ("arib-std-b67", "", "HLG"),
            ("unknown", "", ""),
            ("smpte2084", "DOVI configuration record", "DV"),
            ("smpte2084", "HDR Dynamic Metadata SMPTE2094-40 (HDR10+)", "HDR10+"),
        ]:
            stream = movie(
                bits_per_raw_sample="10", color_transfer=trc, side_data_list=[{"side_data_type": side}]
            )
            info = probe.clean_quality(result(stream))
            self.assertEqual((info["hdr"], info["bit_depth"]), (hdr, 10))

    def test_implausible_matroska_track_statistic_is_not_used_for_ranking(self):
        # Track statistics can survive a remux or a re-encode.
        stream = movie(tags={"BPS": "20000000"})
        info = probe.clean_quality(result(stream, bitrate="2000000"))
        self.assertEqual((info["video_bitrate"], info["bitrate"]), (0, 2000000))

    def test_refuse_missing_or_ambiguous_main_video(self):
        for obj in [
            {},
            result(),
            result(movie(width=0)),
            result(movie(height=None)),
            result(movie(codec_name="")),
            result(movie(), duration="inf"),
            result(movie(), duration="-22"),
            result(movie(), duration="N/A"),
            result(movie(), duration=True),
            result(movie(disposition={"attached_pic": 1})),
            result(movie(), movie()),
            result(None),
            result(movie(disposition={"default": 1}), movie(disposition={"default": 1})),
        ]:
            with self.subTest(obj=obj):
                self.assertEqual(probe.clean_quality(obj), {})
        selected = movie(codec_name="h264", disposition={"default": 1})
        self.assertEqual(probe.clean_quality(result(movie(), selected))["codec"], "h264")


class ComparisonTests(unittest.TestCase):
    def test_malformed_evidence_holds_the_group_before_ranking_or_reporting(self):
        a, b = "_Incoming/A/Aurora.S01E02.mkv", "_Incoming/B/Aurora.S01E02.mkv"
        ix = snapshot(a, b)
        missing_subtitles = measurement(3840)
        del missing_subtitles["subtitles"]
        track = dict(codec="aac", channels=2)
        for bad in (
            missing_subtitles,
            measurement(3840, subtitles="eng"),
            measurement(3840, subtitles=[None]),
            measurement(3840, codec=["hevc"]),
            measurement(3840, codec="unknown"),
            measurement(3840, audio="aac"),
            measurement(3840, audio=[None]),
            measurement(3840, audio=[track]),
            measurement(3840, audio=[dict(track, language="")]),
            measurement(3840, audio=[dict(track, language="und", codec=1)]),
        ):
            with self.subTest(bad=bad):
                plan, review = build(ix, {a: measurement(), b: bad}, streams={})
                self.assertFalse(plan["selections"])
                self.assertEqual(set(review["items"]), {a, b})

    def test_only_comparable_measurements_can_break_a_tie(self):
        base = measurement(hdr="PQ", bit_depth=10)
        for other, reason in (
            (measurement(hdr="SDR", bit_depth=12), "高动态范围"),
            (measurement(hdr="HLG", bit_depth=8, rate=9000000), "视频位深"),
            (measurement(hdr="DV", bit_depth=10, rate=1000000), "同编码视频码率"),
        ):
            with self.subTest(other=other):
                choice = quality.choose(("a", "b"), (), {"a": base, "b": other}, {})
                self.assertEqual(choice, quality.Choice("a", reason + "优先"))
        cross_codec = measurement(codec="h264", hdr="PQ", rate=9000000)
        self.assertIsNone(quality.choose(("a", "b"), (), {"a": base, "b": cross_codec}, {}).winner)

    def test_eliminated_copy_cannot_disable_a_later_metric_in_any_order(self):
        for old, new, third, reason in (
            (
                measurement(rate=9000000),
                measurement(rate=4000000, subtitles=["eng"]),
                measurement(1280, codec="h264"),
                "实测画面像素、同编码视频码率优先",
            ),
            (
                measurement(hdr="PQ"),
                measurement(hdr="SDR", bit_depth=12),
                measurement(1280, hdr=""),
                "实测画面像素、高动态范围优先",
            ),
            (
                measurement(hdr="PQ", bit_depth=12),
                measurement(hdr="HLG", bit_depth=10, rate=9000000),
                measurement(hdr="SDR", bit_depth=0),
                "高动态范围、视频位深优先",
            ),
            (
                measurement(bitrate=6500000),
                measurement(bitrate=5500000),
                measurement(1280, codec="h264"),
                "实测画面像素、同编码同档总码率优先",
            ),
        ):
            probes = {"old": old, "new": new, "third": third}
            for members in permutations(probes):
                with self.subTest(reason=reason, members=members):
                    choice = quality.choose(members, ("old",), probes, {})
                    self.assertEqual(choice, quality.Choice("old", reason))

    def test_lower_resolution_copy_must_still_pass_group_checks(self):
        for third in (measurement(1280, audio=[]), measurement(1280, seconds=2200)):
            probes = {"old": measurement(rate=9000000), "new": measurement(), "third": third}
            self.assertIsNone(quality.choose(tuple(probes), ("old",), probes, {}).winner)

    def test_missing_optional_metrics_do_not_penalize_a_version(self):
        minimal = measurement(subtitles=["eng"])
        for key in ("hdr", "bit_depth", "video_bitrate", "bitrate"):
            del minimal[key]
        self.assertIn("视频码率 未知", quality.summary(minimal))
        for fields in (
            {},
            dict(hdr="", bit_depth=0, video_bitrate=0),
            dict(hdr=["PQ"], bit_depth=1, video_bitrate="N/A", bitrate=-1),
        ):
            with self.subTest(fields=fields):
                other = dict(minimal, **fields)
                choice = quality.choose(("a", "b"), (), {"a": measurement(hdr="PQ"), "b": other}, {})
                self.assertEqual(choice, quality.Choice("b", "内封字幕数量优先"))
                self.assertEqual(quality.summary(other), quality.summary(minimal))

    def test_summary_reports_the_measured_range_depth_and_total_bitrate(self):
        record = measurement(hdr="HDR10+", bit_depth=10, bitrate=6200000)
        other = dict(record, bitrate=5700000)
        choice = quality.choose(("a", "b"), (), {"a": record, "b": other}, {})
        self.assertEqual(choice, quality.Choice("a", "同编码同档总码率优先"))
        evidence = quality.summary(record)
        for label in ("HDR10+", "10 bit", "视频码率 5.00 Mbps", "总码率 6.20 Mbps"):
            self.assertIn(label, evidence)

    def test_exact_tie_requires_positive_integer_total_rates_for_both_files(self):
        for rates in ((0, 0), (-1, -1), ("1", "1"), (True, True), (1, True), (1, 1.0)):
            with self.subTest(rates=rates):
                probes = {"a": measurement(bitrate=rates[0]), "b": measurement(bitrate=rates[1])}
                self.assertIsNone(quality.choose(("a", "b"), ("b",), probes, {}).winner)


class QualityAdapterTests(unittest.TestCase):
    def setUp(self):
        space = tempfile.TemporaryDirectory()
        self.addCleanup(space.cleanup)
        self.root = Path(space.name) / "media"
        self.root.mkdir()
        self.cache = Path(space.name) / "state" / "probe"
        self.video = self.root / "example.mkv"
        self.video.write_bytes(b"sample")
        self.st = self.video.stat()
        self.row = dict(
            kind="file", inode=self.st.st_ino, size=self.st.st_size, mtime=self.st.st_mtime_ns
        )
        self.expected = probe.clean_quality(result(movie(pix_fmt="yuv420p10le")))

    def read(self, row=None, native=True):
        name = self.video.name
        rows = {name: self.row if row is None else row}
        return probe.measure_quality(rows, [name], self.root, self.cache, native=native)[name]

    def test_only_requested_files_once_including_unchanged_copies(self):
        prior = self.root / "archive.mkv"
        prior.write_bytes(b"archive")
        st = prior.stat()
        rows = {
            prior.name: dict(
                kind="file", change="unchanged", inode=st.st_ino, size=st.st_size, mtime=st.st_mtime_ns
            ),
            self.video.name: self.row,
            "other.mkv": self.row,
        }
        paths = [self.video.name, prior.name, self.video.name]
        with patch.object(probe, "read_quality", return_value=self.expected) as read:
            measured = probe.measure_quality(rows, iter(paths), self.root, self.cache)
            self.assertEqual(list(measured), paths[:2])
            self.assertEqual(read.call_count, 2)
            self.assertEqual({call.args[0] for call in read.call_args_list}, {self.video, prior})
            self.assertEqual(probe.measure_quality(rows, [], self.root, self.cache), {})
            self.assertEqual(read.call_count, 2)

    def test_cache_isolated_by_profile_and_checks_full_measurement(self):
        brief = {"width": 1920, "height": 1080, "seconds": 7200, "codec": "hevc"}
        rows = {self.video.name: self.row}
        with (
            patch.object(probe, "read_info", return_value=brief) as light,
            patch.object(probe, "read_quality", return_value=self.expected) as rich,
        ):
            for _ in range(2):
                self.assertEqual(
                    probe.measure(rows, rows, self.root, self.cache)[self.video.name], brief
                )
                self.assertEqual(self.read(), self.expected)
            light.assert_called_once()
            rich.assert_called_once()
            self.assertEqual(len(list(self.cache.glob("*.json"))), 2)
            item = next(self.cache.glob("quality-v1-*.json"))
            stored = json.loads(item.read_bytes())
            stored["value"]["video_bitrate"] += 1
            for bad in ("{", json.dumps(brief), json.dumps(stored)):
                item.write_text(bad)
                self.assertEqual(self.read(), self.expected)
            self.assertEqual(rich.call_count, 4)
            self.assertEqual(self.read(native=False), self.expected)
            self.assertEqual(rich.call_count, 5)
            self.assertNotIn(self.video.name, item.read_text())

    def test_local_identity_rechecked_on_cache_hit_and_native_vs_smb(self):
        row = dict(self.row, inode=self.st.st_ino + 1)
        row["mtime"] = self.st.st_mtime_ns // 100 * 100
        with patch.object(probe, "read_quality", return_value=self.expected) as read:
            self.assertEqual(self.read(row), {})
            self.assertEqual(self.read(row, native=False), self.expected)
            self.assertEqual(self.read(dict(row, mtime=row["mtime"] + 100), native=False), {})
            self.assertEqual(self.read(), self.expected)
            self.video.rename(self.root / "retired")
            self.video.write_bytes(b"sample")
            os.utime(self.video, ns=(self.st.st_atime_ns, self.st.st_mtime_ns))
            self.assertEqual(self.read(), {})
            self.assertEqual(read.call_count, 2)

    def rewrite_same_size(self):
        # Allow the next ctime tick on filesystems with coarse update intervals.
        time.sleep(0.025)
        self.video.write_bytes(b"second")
        os.utime(self.video, ns=(self.st.st_atime_ns, self.st.st_mtime_ns))
        current = self.video.stat()
        self.assertEqual(current.st_ino, self.st.st_ino)
        self.assertEqual(current.st_size, self.st.st_size)
        self.assertEqual(current.st_mtime_ns, self.st.st_mtime_ns)
        self.assertNotEqual(current.st_ctime_ns, self.st.st_ctime_ns)

    def test_native_repreview_measures_both_profiles_again_after_in_place_rewrite(self):
        name = self.video.name
        rows = {name: self.row}
        for adapter, expected, measure in (
            (
                "read_info",
                {"width": 1920},
                lambda: probe.measure(rows, rows, self.root, self.cache)[name],
            ),
            ("read_quality", self.expected, self.read),
        ):
            with (
                self.subTest(adapter=adapter),
                patch.object(probe, adapter, side_effect=[expected, dict(expected, width=160)]),
            ):
                self.st = self.video.stat()
                self.assertEqual(measure(), expected)
                self.rewrite_same_size()
                self.assertEqual(measure(), dict(expected, width=160))
                self.assertEqual(measure(), dict(expected, width=160))

    def test_offline_brief_mirror_cache_keeps_its_inventory_key(self):
        brief = {"width": 1920}
        with patch.object(probe, "read_info", return_value=brief) as read:
            for _ in range(2):
                self.assertEqual(
                    probe.probe(self.video.name, self.row, self.root, self.cache, native=False),
                    brief,
                )
                self.video.unlink(missing_ok=True)
            read.assert_called_once()
            self.assertEqual(probe.probe(self.video.name, self.row, self.root, self.cache), {})

    def test_rewrite_during_native_quality_probe_is_not_cached(self):
        def replace(_):
            self.rewrite_same_size()
            return self.expected

        with patch.object(probe, "read_quality", side_effect=replace):
            self.assertEqual(self.read(), {})
        self.assertFalse(self.cache.exists())

    def test_pre_and_post_probe_check_prevents_caching_a_replacement(self):
        def swap(video):
            video.rename(self.root / "retired")
            video.write_bytes(b"sample")
            os.utime(video, ns=(self.st.st_atime_ns, self.st.st_mtime_ns))
            return self.expected

        with patch.object(probe, "read_quality", side_effect=swap):
            self.assertEqual(self.read(native=False), {})
        self.assertFalse(self.cache.exists())

    def test_skip_missing_unsafe_and_non_file_inputs(self):
        link = self.root / "linked"
        link.symlink_to(self.video)
        (self.root / "sub").mkdir()
        (self.root / "sub" / self.video.name).hardlink_to(self.video)
        (self.root / "linked-parent").symlink_to(self.root / "sub", target_is_directory=True)
        unsafe = [
            link.name,
            "../example.mkv",
            str(self.video),
            "linked-parent/example.mkv",
            "not-indexed",
        ]
        rows = {k: self.row for k in unsafe[:-1]}
        with patch.object(probe, "read_quality") as read:
            self.assertEqual(
                probe.measure_quality(rows, unsafe, self.root, self.cache), dict.fromkeys(unsafe, {})
            )
            for override in (dict(change="system"), dict(kind="dir"), dict(size=100), dict(mtime=0)):
                self.assertEqual(self.read(dict(self.row, **override)), {})
            read.assert_not_called()

    def test_ffprobe_failure_is_retriable_and_cached_fields_are_minimal(self):
        failures = [
            FileNotFoundError(),
            subprocess.TimeoutExpired("ffprobe", 16),
            subprocess.CompletedProcess([], 0, stdout=b"not json"),
            subprocess.CompletedProcess([], 0, stdout=b"{}"),
        ]
        good = subprocess.CompletedProcess(
            [], 0, stdout=json.dumps(result(movie(pix_fmt="yuv420p10le"))).encode()
        )
        with patch.object(probe.subprocess, "run", side_effect=[*failures, good]) as run:
            for _ in failures:
                self.assertEqual(self.read(), {})
                self.assertFalse(self.cache.exists())
            self.assertEqual(self.read(), self.expected)
            args = run.call_args.args[0]
            self.assertEqual(args[0], "ffprobe")
            self.assertEqual(args[args.index("-protocol_whitelist") + 1], "file")
            self.assertIn("-format_whitelist", args)
            self.assertEqual(run.call_args.kwargs["timeout"], 16)
            entries = args[args.index("-show_entries") + 1]
            self.assertNotIn("title", entries)
            self.assertNotIn("filename", entries)
            self.assertIn("attached_pic", entries)
            self.assertEqual(args[-1], str(self.video))
            self.assertNotIn("discard this", next(self.cache.iterdir()).read_text())

    def test_cache_directory_link_must_not_write_into_the_library(self):
        self.cache.parent.mkdir()
        self.cache.symlink_to(self.root, target_is_directory=True)
        with patch.object(probe, "read_quality", return_value=self.expected):
            self.read()
        self.assertEqual(list(self.root.iterdir()), [self.video])
