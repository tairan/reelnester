"""Test the read-only review, including exclusions, replay and preservation of execution proof."""

import io
import json
import os
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import cli, demo, execution, picture, picture_pairs, pipeline, probe, quality
from reelnester.config import configure
from reelnester.io import read, write, write_text
from tests import picture_example
from tests.test_selection import probe as technical

A, B, C = [f"_Incoming/{name}/Night.Ferry.S01E01.mkv" for name in "ABC"]
HEADER = dict(transfer="bt709", range="tv")


def evidence():
    return dict(
        seconds=[2400, 2400],
        windows=[
            dict(start=start, duration=6, offset=0.05, audio=0.92, video=0.99)
            for start in (0.5, 600, 1200, 1800, 2393.5)
        ],
    )


def measurements(left, right, windows, probes):
    return [
        dict(
            start=w["start"] + 2,
            duration=2,
            offset=w["offset"],
            attempts=2,
            decoded_frames=8,
            frames=4,
            ok=True,
            reason="有效",
            detail="实测",
            metrics=[
                dict(focus=f, texture=t, noise=0, block=1, halo=0, clipped=0)
                for f, t in ((0.3, 5), (0.08, 1))
            ],
        )
        for w in windows
    ]


def _call(*args, expected=0):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli.main(list(map(str, args)))
    if rc != expected:
        raise AssertionError((rc, err.getvalue(), out.getvalue()[:200]))
    return json.loads(out.getvalue()) if not expected else err.getvalue()


class PictureTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.base)))
        self.state = self.base / "state"
        self.root = Path(demo.prepare(self.state).root)
        shutil.rmtree(self.root / "_Incoming")
        for p, data in [(A, b"record-A"), (B, b"media-B")]:
            (self.root / p).parent.mkdir(parents=True)
            (self.root / p).write_bytes(data)
        self.config = self.base / "library.toml"
        write_text(
            self.config,
            'state="state"\nroot="state/sample-media"\nbest_version=true\ncompare_content=true\n',
        )
        self.st = configure(self.config)
        self.streams = {
            A: technical(1280, seconds=2400),
            B: technical(1920, seconds=2400, codec="h264", bit_depth=8),
        }
        self.enterContext(patch("reelnester.providers.Store._json", side_effect=AssertionError))
        self.enterContext(patch("reelnester.providers.Store._credential", side_effect=AssertionError))
        self.enterContext(patch("reelnester.probe.measure", return_value=self.streams))
        self.enterContext(patch("reelnester.probe.measure_quality", return_value=self.streams))
        self.content = self.enterContext(patch("reelnester.avmatch.measure", return_value=evidence()))
        self.tool = self.enterContext(patch.object(picture, "_tool", return_value="test"))
        self.header = self.enterContext(patch.object(probe, "picture_stream", return_value=HEADER))
        self.measure = self.enterContext(
            patch("reelnester.picture_signal.measure", side_effect=measurements)
        )

    def preview(self, st=None):
        self.measure.reset_mock()
        pipeline.run("all", st or self.st)
        self.assertFalse(self.measure.called)

    def result(self, st=None):
        info = picture.command(st or self.st)
        return read(self.state / info["report"])

    def test_a_different_suggestion_preserves_plan_preflight_apply_and_rollback(self):
        self.preview()
        proof = execution.run("preflight", self.st)
        before = {p: p.read_bytes() for p in self.state.rglob("*") if p.is_file()}
        report = self.result()
        self.assertEqual(len(report["pairs"]), 1)
        item = report["pairs"][0]
        self.assertEqual((item["left"], item["right"], item["primary"], item["winner"]), (A, B, B, A))
        self.assertIn("疑似放大", str(item["notes"]))
        self.assertEqual([v["compatible"] for v in item["versions"]], ["未匹配", "匹配"])
        self.assertEqual(self.measure.call_args.args[2], evidence()["windows"][1:-1])
        self.assertEqual([w["offset"] for w in item["windows"]], [0.05] * 3)
        self.assertEqual(report["summary"]["disagreements"], 1)
        self.assertEqual(report["cost"]["decoded_frames"], 24)
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        applied = execution.run("apply", self.st, fingerprint=proof["fingerprint"])
        self.assertTrue(applied["ok"])
        self.assertEqual((self.root / item["primary_target"]).read_bytes(), b"media-B")
        self.assertTrue(execution.run("rollback", self.st, run_id=applied["run_id"])["ok"])
        self.assertEqual((self.root / A).read_bytes(), b"record-A")

    def test_no_timing_evidence_never_invokes_ffmpeg_or_ffprobe(self):
        st = replace(self.st, compare_content=False)
        self.preview(st)
        report = self.result(st)
        self.assertFalse(report["compared"])
        self.assertEqual(report["summary"]["fallback"], 1)
        self.assertEqual(report["pairs"][0]["primary"], B)
        self.tool.assert_not_called()
        self.header.assert_not_called()
        self.measure.assert_not_called()

    def test_byte_twins_and_low_information_are_never_resampled(self):
        self.content.return_value = dict(error="low_information")
        self.preview()
        self.assertIn("不足", self.result()["pairs"][0]["reason"])
        (self.root / A).write_bytes((self.root / B).read_bytes())
        self.preview()
        self.assertIn("字节一致", self.result()["pairs"][0]["reason"])
        self.header.assert_not_called()
        self.measure.assert_not_called()

    def test_three_versions_cannot_be_ranked_via_two_or_three_direct_pairs(self):
        self.streams[C] = technical(480, seconds=2400)
        (self.root / C).parent.mkdir()
        (self.root / C).write_bytes(b"third")
        self.preview()
        report = self.result()
        self.assertEqual(report["summary"]["large_groups"], 1)
        self.assertEqual(report["summary"]["fallback"], 3)
        self.assertEqual(report["larger"][0]["primary"], B)
        self.measure.assert_not_called()

    def test_eligibility_replays_the_direct_evidence_and_cut_assignment(self):
        self.preview()
        originals = picture_pairs.collect(*execution.reviewed_preview(self.st))
        original = originals["pairs"][0]
        self.assertEqual(len(picture_pairs.anchors(original)[0]), 3)
        for verdict in ("cut", "intro", "tail", "partial", "different", "uncertain"):
            pair = deepcopy(original)
            pair["comparison"]["verdict"] = verdict
            self.assertFalse(picture_pairs.anchors(pair)[0])
        for action in (
            lambda p: p["comparison"].update(cut_conflict=True),
            lambda p: p["comparison"].update(cuts=["extended", "extended"]),
            lambda p: p["comparison"]["av"]["windows"][2].update(video=0.3),
            lambda p: p["comparison"]["av"]["windows"][1].update(start=30),
            lambda p: p["files"][0].update(native=False),
            lambda p: p["slots"].__setitem__(0, ("tv/901", 1, 2)),
            lambda p: p.update(primary=None),
        ):
            pair = deepcopy(original)
            action(pair)
            self.assertFalse(picture_pairs.anchors(pair)[0])
            self.assertIsNone(picture._compare(pair)["winner"])

    def test_hdr_unknown_and_different_geometry_fall_back_before_extracting_frames(self):
        for change in (dict(hdr="PQ"), dict(hdr=""), dict(height=480), dict(width=9600, height=5400)):
            with self.subTest(change=change):
                self.streams[B] = technical(1920, seconds=2400)
                self.streams[B].update(change)
                self.preview()
                item = self.result()["pairs"][0]
                self.assertEqual(item["decision"], "fallback")
                self.assertTrue(item["reason"])
        self.header.assert_not_called()
        self.measure.assert_not_called()

    def test_playback_uses_the_same_three_state_policy_and_unknowns_are_explicit(self):
        for change, expected in (
            ({}, True),
            ({"hdr": ""}, None),
            ({"hdr": "PQ"}, False),
            ({"bit_depth": 0}, None),
            ({"width": 2048}, False),
        ):
            probe_info = dict(self.streams[B], **change)
            self.assertIs(quality._compatible(probe_info), expected)
            self.assertEqual(
                picture_pairs.version(probe_info)["compatible"],
                {True: "匹配", False: "未匹配", None: "未测"}[expected],
            )
        self.assertEqual(picture_pairs.version({})["compatible"], "未测")

    def test_explicit_compatibility_preference_cannot_be_displaced_by_a_picture_vote(self):
        self.preview()
        rule = self.base / "device.toml"
        write_text(
            rule,
            'schema=1\nversion="1"\nscope=["tv/901"]\npreference="compatibility"\ntemplate="inherit"\n',
        )
        args = ("policy", "--config", self.config, "--rules", rule)
        trial = _call(*args)
        active = _call(*args, "--enable", trial["fingerprint"])
        self.assertTrue(active["enabled"])
        result = self.result()
        self.assertEqual(result["plan_id"], active["plan_id"])
        pair = result["pairs"][0]
        self.assertEqual(pair["preference"], "播放兼容性优先")
        self.assertEqual(pair["primary"], B)
        self.assertIn("偏好冲突", pair["reason"])
        self.assertIn("左版", str(pair["notes"]))
        self.assertIsNone(pair["winner"])
        self.assertEqual(pair["decision"], "fallback")

    def test_only_the_reviewed_single_primary_can_supply_samples(self):
        self.preview()
        self.header.side_effect = [{"error": "主视频流不唯一"}, HEADER]
        self.assertIn("不唯一", self.result()["pairs"][0]["reason"])
        self.header.side_effect = [HEADER, dict(transfer="bt709", range="pc")]
        self.assertIn("范围不同", self.result()["pairs"][0]["reason"])
        self.header.side_effect = FileNotFoundError()
        self.assertIn("ffprobe", self.result()["pairs"][0]["reason"])
        self.measure.assert_not_called()

    def test_removed_or_changed_source_and_untrusted_exports_abort_before_decoding(self):
        self.preview()
        with self.assertRaisesRegex(ValueError, "mirror"):
            picture.command(replace(self.st, probe_root=self.base / "mirror"))
        with self.assertRaisesRegex(ValueError, "local library"):
            picture.command(replace(self.st, host="nas", probe_root=self.root))
        with self.assertRaisesRegex(ValueError, "best_version"):
            picture.command(replace(self.st, best_version=False))
        with self.assertRaisesRegex(ValueError, "policy changed"):
            picture.command(replace(self.st, compare_content=False))
        export = self.state / "selections.json"
        old = export.read_bytes()
        write(export, {})
        with self.assertRaisesRegex(ValueError, "published selections"):
            picture.command(self.st)
        export.write_bytes(old)
        (self.root / B).unlink()
        with self.assertRaises(ValueError):
            picture.command(self.st)
        self.measure.assert_not_called()
        self.assertFalse((self.state / "picture").exists())

    def test_replaced_bytes_with_old_length_and_mtime_invalidate_frozen_evidence(self):
        self.preview()
        source = self.root / A
        st = source.stat()
        source.write_bytes(b"record-Z")
        os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns))
        with self.assertRaises(ValueError):
            self.result()
        self.measure.assert_not_called()

    def test_replaced_byte_twin_cannot_keep_an_obsolete_compatibility_label(self):
        (self.root / B).write_bytes((self.root / A).read_bytes())
        self.preview()
        self.assertEqual(read(self.state / "plan.json")["content"]["pairs"][0]["verdict"], "exact")
        source = self.root / B
        st = source.stat()
        source.write_bytes(bytes(st.st_size))
        os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, "identity changed"):
            self.result()
        self.assertFalse((self.state / "picture").exists())
        self.tool.assert_not_called()

    def test_unmeasured_hdr_pair_is_still_revalidated_before_publication(self):
        self.streams[A]["hdr"] = "PQ"
        self.preview()
        render = picture.picture_report.render

        def replace_source(report):
            source = self.root / A
            st = source.stat()
            source.write_bytes(bytes(st.st_size))
            os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns))
            return render(report)

        with patch.object(picture.picture_report, "render", side_effect=replace_source):
            with self.assertRaisesRegex(ValueError, "identity changed"):
                self.result()
        self.tool.assert_not_called()
        self.assertFalse(list((self.state / "picture").iterdir()))

    def test_media_or_plan_change_during_sampling_leaves_no_new_report(self):
        self.preview()
        old = self.result()
        home = self.state / "picture"

        def mutate(*args):
            result = measurements(*args)
            (self.root / A).write_bytes(b"other")
            return result

        self.measure.side_effect = mutate
        with self.assertRaises(ValueError):
            self.result()
        self.assertEqual(list(home.iterdir()), [home / old["id"]])
        self.preview()
        self.measure.side_effect = measurements
        render = picture.picture_report.render

        def changed(report):
            write(self.state / "review.json", {})
            return render(report)

        with patch.object(picture.picture_report, "render", side_effect=changed):
            with self.assertRaises(ValueError):
                self.result()
        self.assertEqual(list(home.iterdir()), [home / old["id"]])

    def test_replay_needs_only_the_saved_snapshot_and_detects_tampering(self):
        self.preview()
        args = ("picture", "--config", self.config)
        result = _call(*args)
        self.root.rename(self.base / "offline")
        (self.state / "catalog.sqlite").unlink()
        (self.state / "plan.json").unlink()
        folder = self.state / "picture" / result["id"]
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        with (
            patch("subprocess.run", side_effect=AssertionError),
            patch.object(execution, "reviewed_preview", side_effect=AssertionError),
        ):
            replay = (*args, "--replay", result["id"])
            self.assertEqual(_call(*replay), dict(result, replayed=True))
            self.assertIn("invalid", _call(*args, "--replay", "../plan.json", expected=2))
            for path in folder.iterdir():
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                old = path.read_bytes()
                path.write_bytes(b"{}")
                self.assertIn("differ", _call(*replay, expected=2))
                path.unlink()
                path.symlink_to(self.config)
                self.assertIn("unsafe", _call(*replay, expected=2))
                path.unlink()
                path.write_bytes(old)
            self.assertEqual(_call(*replay), dict(result, replayed=True))

    def test_symlink_output_is_rejected_and_busy_catalog_is_not_used(self):
        self.preview()
        home = self.state / "picture"
        home.symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            self.result()
        home.unlink()
        (self.state / "catalog.sqlite-wal").write_bytes(b"active")
        with self.assertRaisesRegex(ValueError, "busy"):
            self.result()
        self.measure.assert_not_called()


class StreamVerification(unittest.TestCase):
    def test_default_video_is_not_necessarily_the_first_sampled_video(self):
        data = dict(
            format=dict(duration="2400"),
            streams=[
                dict(
                    codec_type="video",
                    width=640,
                    height=360,
                    codec_name="h264",
                    disposition=dict(default=1),
                    color_transfer="bt709",
                    pix_fmt="yuv420p",
                ),
                dict(codec_type="audio", codec_name="aac", channels=2),
            ],
        )
        record = probe.clean_quality(data)
        with patch.object(probe, "_inspect", return_value=data):
            self.assertNotIn("error", probe.picture_stream(Path("mock"), record))
            data["streams"].insert(0, dict(data["streams"][0], disposition={}))
            self.assertEqual(probe.clean_quality(data), record)
            self.assertIn("不唯一", probe.picture_stream(Path("mock"), record)["error"])
            data["streams"][0].update(disposition=dict(attached_pic=1))
            self.assertNotIn("error", probe.picture_stream(Path("mock"), record))
            data["streams"][1].update(sample_aspect_ratio="2:1")
            self.assertIn("非方形", probe.picture_stream(Path("mock"), record)["error"])
            data["streams"][1].update(sample_aspect_ratio="1:1", side_data_list=[dict(rotation=90)])
            self.assertIn("旋转", probe.picture_stream(Path("mock"), record)["error"])
            self.assertIn("不一致", probe.picture_stream(Path("mock"), dict(record, width=320))["error"])

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg and ffprobe"
    )
    def test_real_source_and_soft_enlargement_offline(self):
        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(base)))
        config = picture_example.prepare(base / "scenario")
        state = config.parent / "state"
        _call("all", "--config", config)
        result = _call("picture", "--config", config)
        report = read(state / result["report"])
        pair = report["pairs"][0]
        self.assertEqual(
            (pair["primary"], pair["winner"]), (picture_example.RIGHT, picture_example.LEFT)
        )
        self.assertEqual(report["cost"]["valid_windows"], 3)
        self.assertEqual(report["cost"]["decoded_frames"], 24)
        self.assertIn("疑似放大", str(pair["notes"]))
        (config.parent / "library").rename(base / "offline")
        with patch("subprocess.run", side_effect=AssertionError):
            replay = _call("picture", "--config", config, "--replay", report["id"])
        self.assertEqual(replay, dict(result, replayed=True))
