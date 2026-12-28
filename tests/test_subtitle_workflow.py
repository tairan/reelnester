"""Exercise the public, offline subtitle preview against generated text and a real container."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from reelnester import demo, pipeline, subtitle_text, subtitles
from reelnester.cli import main
from reelnester.config import configure
from reelnester.io import read, write
from reelnester.providers import cache_name
from tests import test_subtitle_media as samples
from tests.test_subtitle_media import STARTS, dialogue

VIDEO = "_Incoming/Night.Ferry.S01E01.mkv"
STEM = VIDEO.removesuffix(".mkv")
ORIGINAL = STEM + ".en.srt"
FIXED = STEM + ".eng.srt"
DRIFT = "_Incoming/Subs/English/Night.Ferry.S01E01.srt"
CUT = STEM + ".English.srt"
LATE = STEM + ".en-US.srt"
MISTAGGED = STEM + ".en-GB.srt"


def fixture(base):
    settings = demo.prepare(base / "state")
    root = Path(settings.root)
    shutil.rmtree(root / "_Incoming/Box")
    (root / ORIGINAL).write_bytes(dialogue())
    (root / FIXED).write_bytes(dialogue([s - 2 for s in STARTS]))
    (root / LATE).write_bytes(dialogue([s + 3 for s in STARTS]))
    (root / CUT).write_bytes(dialogue([s + (4 if s >= 54 else 0) for s in STARTS]))
    (root / DRIFT).parent.mkdir(parents=True)
    _, cues = subtitle_text.parse(dialogue(), ".srt")
    (root / DRIFT).write_bytes(
        subtitle_text.render_srt([(a + a // 50, b + b // 50, t) for a, b, t in cues], 0, 120_000)
    )
    (root / MISTAGGED).write_bytes(
        subtitle_text.render_srt(
            [(a, b, f"第{i}站的合成字幕仅供测试") for i, (a, b, _) in enumerate(cues)], 0, 120_000
        )
    )
    render(root, VIDEO, "160x90")
    config = base / "example.toml"
    config.write_text('state="state"\nroot="state/sample-media"\ncheck_subtitles=true\n')
    return config


def render(root, video, size, *, forced=False):
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=blue:size={size}:r=1/30:d=120",
            "-i",
            str(root / ORIGINAL),
            "-map",
            "0:v:0",
            "-map",
            "1:s:0",
            "-c:v",
            "ffv1",
            "-c:s",
            "srt",
            "-metadata:s:s:0",
            "language=eng",
            *(["-disposition:s:0", "forced"] if forced else []),
            str(root / video),
        ],
        check=True,
        timeout=30,
    )


class Policy(unittest.TestCase):
    def test_defaults_and_ssh_requirements(self):
        self.assertFalse(configure(state="preview").check_subtitles)
        with self.assertRaisesRegex(ValueError, "boolean"):
            configure(state="preview", check_subtitles="false")
        with self.assertRaisesRegex(ValueError, "probe_root"):
            configure(state="preview", host="storage", root="/srv/media", check_subtitles=True)
        with tempfile.TemporaryDirectory() as tmp:
            settings = demo.prepare(Path(tmp))
            with (
                patch("reelnester.subtitle_media.inspect_video", side_effect=AssertionError),
                patch("reelnester.subtitle_media.read_external", side_effect=AssertionError),
            ):
                self.assertTrue(pipeline.run("all", settings)["verification"]["ok"])
            self.assertNotIn("subtitles", read(Path(tmp) / "plan.json"))

    def test_partial_subtitles_remain_together_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = demo.prepare(Path(tmp))
            root = Path(settings.root)
            (root / VIDEO).write_bytes(b"synthetic video")
            (root / ORIGINAL).write_bytes(dialogue())
            marker = ORIGINAL + ".aria2"
            (root / marker).touch()
            with (
                patch(
                    "reelnester.subtitle_media.inspect_video",
                    return_value=(
                        dict(status="unsupported", reason="no tracks", tracks=[], duration_ms=0),
                        {},
                    ),
                ),
                patch("reelnester.subtitle_media.read_external", side_effect=AssertionError),
            ):
                pipeline.run("all", configure(state=tmp, root=str(root), check_subtitles=True))
            entries = read(Path(tmp) / "plan.json")["entries"]
            for path in (ORIGINAL, marker):
                self.assertEqual((entries[path]["status"], entries[path]["target"]), ("review", path))

    def test_only_videos_with_bound_text_subtitles_extract_dialogue(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "_Incoming").mkdir()
        rows, headers, extracted = {}, [], []
        for name in (
            "Bare.mkv",
            "Graphical.mkv",
            "Graphical.idx",
            "Graphical.sub",
            "Orphan.en.srt",
            "Bound.mkv",
            "Bound.en.SRT",
            "Bound.English.srt",
            "Ambiguous.mkv",
            "Ambiguous.mp4",
            "Ambiguous.en.srt",
        ):
            path = "_Incoming/" + name
            (root / path).write_bytes(dialogue() if name.lower().endswith(".srt") else b"fixture")
            rows[path] = dict(samples.record(root / path), change="new")

        def capture(args, **options):
            if args[0] == "ffprobe":
                headers.append(Path(args[-1]).name)
                return samples.header(samples.VIDEO, dict(samples.TEXT, tags={"language": "eng"}))
            self.assertEqual(args[0], "ffmpeg")
            extracted.append(Path(args[args.index("-i") + 1]).name)
            return dialogue()

        with patch("reelnester.subtitle_media._capture", side_effect=capture):
            result = subtitles.collect(dict(rows=rows), root, native=True, decisions={})
        self.assertCountEqual(
            headers, ["Bare.mkv", "Graphical.mkv", "Bound.mkv", "Ambiguous.mkv", "Ambiguous.mp4"]
        )
        self.assertEqual(extracted, ["Bound.mkv"])
        for path, info in result["videos"].items():
            track = info["tracks"][0]
            self.assertEqual(track["language"], "eng")
            self.assertEqual(track["status"], "text" if path == "_Incoming/Bound.mkv" else "metadata")
        self.assertEqual(result["external"]["_Incoming/Bound.en.SRT"]["status"], "aligned")
        self.assertEqual(result["external"]["_Incoming/Orphan.en.srt"]["status"], "unbound")

    def test_ambiguous_tracks_roles_translations_and_bounds(self):
        _, cues = subtitle_text.parse(dialogue(), ".srt")
        spanish = [(a, b, f"La prueba de texto del puerto {a}") for a, b, _ in cues]
        track = dict(index=1, language="eng", forced=False, sdh=False)
        info = dict(status="ok", duration_ms=120_000, tracks=[track])
        row = dict(languages=["en"], forced=False, sdh=False, end_ms=111_000)

        def check(data=row, video=info, text=cues):
            return subtitles._timing(data, text, video, {1: cues, 2: cues})["status"]

        self.assertEqual(check(), "aligned")
        self.assertEqual(check(video=dict(info, tracks=[track, dict(track, index=2)])), "insufficient")
        self.assertEqual(check(dict(row, languages=["es"]), text=spanish), "insufficient")
        self.assertEqual(check(dict(row, languages=["es"])), "language")
        multiple = dict(info, tracks=[track, dict(track, language="zh", index=2)])
        self.assertEqual(check(dict(row, languages=["fr"]), video=multiple), "language")
        self.assertEqual(
            check(dict(row, languages=["es"]), video=multiple, text=spanish), "insufficient"
        )
        # A same-label track with unrelated dialogue must not hide a proven language conflict.
        bilingual = dict(info, tracks=[track, dict(track, language="spa", index=2)])
        for text, status in ((cues, "language"), (spanish, "aligned")):
            evidence = subtitles._timing(
                dict(row, languages=["es"]), text, bilingual, {1: cues, 2: spanish}
            )
            self.assertEqual(evidence["status"], status)
        for data in (
            dict(row, forced=True),
            dict(row, sdh=True),
            dict(row, languages=["en", "zh"]),
            dict(row, languages=[]),
        ):
            self.assertEqual(check(data), "insufficient")
        self.assertEqual(check(dict(row, end_ms=122_000)), "outside")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs local FFmpeg")
class Workflow(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.base)))
        self.enterContext(patch("reelnester.providers.Store._json", side_effect=AssertionError))
        self.config = fixture(self.base)
        self.state = self.base / "state"
        self.root = self.state / "sample-media"
        self.before = self.snapshot()

    def snapshot(self):
        return {
            str(f.relative_to(self.root)): (f.stat().st_ino, f.stat().st_mtime_ns, f.read_bytes())
            for f in self.root.rglob("*")
            if f.is_file()
        }

    def run_command(self, command, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            actual = main([command, "--config", str(self.config), *args])
        self.assertEqual(actual, code, err.getvalue() or out.getvalue())
        return json.loads(out.getvalue()) if actual == 0 else err.getvalue()

    def copy(self, plan, path, code=0):
        return self.run_command("subtitle-copy", "--plan-id", plan, "--path", path, code=code)

    def test_episode_title_is_never_used_as_a_language_hint(self):
        for p in (ORIGINAL, DRIFT, LATE, MISTAGGED, CUT):
            (self.root / p).unlink()
        season = self.state / "cache" / cache_name(("season", 901, 1))
        seed = read(season)
        video, sub = VIDEO, FIXED
        for title, label, codes, status in (
            ("It", ".eng", ["en"], "fixed_offset"),
            ("Us", "", [], "insufficient"),
        ):
            seed["value"][0].update(name=title, en=title, runtime=2)
            write(season, seed)
            stem = STEM + "." + title
            new_video, new_sub = stem + ".mkv", stem + label + ".srt"
            (self.root / video).rename(self.root / new_video)
            (self.root / sub).rename(self.root / new_sub)
            video, sub = new_video, new_sub
            with self.subTest(title=title):
                run = self.run_command("all", "--probe")
                plan = read(self.state / "plan.json")
                self.assertEqual(plan["entries"][video]["media"]["episode_name"], title)
                check = plan["subtitles"]["external"][sub]
                self.assertEqual(
                    (check["suffix"], check["languages"], check["status"]), (label, codes, status)
                )
                if label:
                    self.assertEqual(plan["entries"][sub]["status"], "review")
                    self.assertEqual(self.copy(run["plan_id"], sub)["offset_ms"], 2000)
                else:
                    self.assertIn("no verified", self.copy(run["plan_id"], sub, code=2))

    def test_shared_language_word_needs_an_actual_title_boundary(self):
        season = self.state / "cache" / cache_name(("season", 901, 1))
        seed = read(season)
        seed["value"][0]["runtime"] = 2
        write(season, seed)
        render(self.root, VIDEO, "160x90", forced=True)
        for p in (ORIGINAL, DRIFT, LATE, MISTAGGED, CUT):
            (self.root / p).unlink()
        old_video, old_side = VIDEO, FIXED
        for shared, tail, label, expected in (
            (".en", ".forced", ".forced", []),
            (".en-US", ".forced", ".forced", []),
            (".pt-BR", ".forced", ".forced", []),
            (".en_US", ".forced", ".forced", []),
            (".zh-Hant", ".forced", ".zh-Hant.forced", []),
            (".eng.forced", "", ".eng.forced", []),
            (".eng.forced", ".sdh", ".eng.forced.sdh", []),
            (".zh-Hans.en", ".forced", ".zh-Hans.en.forced", ["en", "zh"]),
            (".en-US", ".en.forced", ".en.forced", ["en"]),
            (".Crossing.eng", ".forced", ".eng.forced", ["en"]),
            (".Crossing.en-US", ".forced", ".en-US.forced", ["en"]),
        ):
            video = STEM + shared + ".mkv"
            side = STEM + shared + tail + ".srt"
            (self.root / old_video).rename(self.root / video)
            (self.root / old_side).rename(self.root / side)
            old_video, old_side = video, side
            with self.subTest(shared=shared):
                result = self.run_command("all", "--probe")
                plan = read(self.state / "plan.json")
                record = plan["subtitles"]["external"][side]
                self.assertTrue(record["forced"])
                self.assertEqual(record["suffix"], label)
                self.assertEqual(record["languages"], expected)
                if expected != ["en"]:
                    self.assertEqual(record["status"], "insufficient")
                    self.assertTrue(plan["entries"][side]["target"].endswith("S01E01" + label + ".srt"))
                    self.assertNotIn("copy_sha256", record)
                    self.assertIn("no verified", self.copy(result["plan_id"], side, code=2))
                else:
                    self.assertEqual((record["status"], record["languages"]), ("fixed_offset", ["en"]))
                    self.assertEqual(self.copy(result["plan_id"], side)["offset_ms"], 2000)

        directory = self.root / "_Incoming/Subs/English"
        directory.mkdir(exist_ok=True)
        video = STEM + ".en-US.mkv"
        side = "_Incoming/Subs/English/Night.Ferry.S01E01.en-US.forced.srt"
        (self.root / old_video).rename(self.root / video)
        (self.root / old_side).rename(self.root / side)
        result = self.run_command("all", "--probe")
        self.assertEqual(self.copy(result["plan_id"], side)["offset_ms"], 2000)

    def test_archiving_does_not_promote_shared_video_language_to_copy_evidence(self):
        season = self.state / "cache" / cache_name(("season", 901, 1))
        seed = read(season)
        seed["value"][0]["runtime"] = 2
        write(season, seed)
        render(self.root, VIDEO, "160x90", forced=True)
        for p in (ORIGINAL, DRIFT, LATE, MISTAGGED, CUT):
            (self.root / p).unlink()
        video, sub = STEM + ".eng.forced.mkv", STEM + ".eng.forced.srt"
        (self.root / VIDEO).rename(self.root / video)
        (self.root / FIXED).rename(self.root / sub)
        before = self.snapshot()
        preview = self.run_command("all", "--probe")
        initial = read(self.state / "plan.json")
        self.assertEqual(initial["subtitles"]["external"][sub]["status"], "insufficient")
        self.assertIn("no verified", self.copy(preview["plan_id"], sub, code=2))
        proof = self.run_command("preflight")
        applied = self.run_command("apply", "--fingerprint", proof["fingerprint"])
        path = initial["entries"][sub]["target"]
        self.assertTrue(path.endswith(".eng.forced.srt"))
        for args in ((), ("--baseline-scan", applied["baseline_scan"])):
            with self.subTest(args=args):
                repeated = self.run_command("all", *args)
                plan = read(self.state / "plan.json")
                self.assertIn("no verified", self.copy(repeated["plan_id"], path, code=2))
                record = plan["subtitles"]["external"][path]
                self.assertEqual(record["status"], "fixed_offset")
                self.assertNotIn("copy_sha256", record)
                html = (self.state / "review.html").read_text()
                self.assertIn("已归档，仅供复核", html)
                self.assertNotIn("subtitle-copy", html)
                self.assertEqual(repeated["stats"]["proposed_moves"], 0)
        self.assertTrue(self.run_command("rollback", "--run-id", applied["run_id"])["ok"])
        self.assertEqual(self.snapshot(), before)

    def test_numbered_review_directory_supports_a_verified_correction(self):
        area = "_Review/NeedsIdentification-2"
        (self.root / area).parent.mkdir()
        (self.root / "_Incoming").rename(self.root / area)
        result = self.run_command("all")
        path = FIXED.replace("_Incoming", area)
        self.assertEqual(self.copy(result["plan_id"], path)["offset_ms"], 2000)

    def test_archive_increment_does_not_bind_common_episode_titles(self):
        stem = "TV Shows/Night Ferry (2019)/Season 01/Night Ferry (2019) - S01E01 - Crossing"
        (self.root / stem).parent.mkdir(parents=True)
        render(self.root, stem + ".mkv", "1280x720")
        render(self.root, stem + " [1080p].mkv", "1920x1080")
        shutil.rmtree(self.root / "_Incoming")
        scan = self.run_command("scan")
        sub = stem + "-en.srt"
        (self.root / sub).write_bytes(dialogue())
        self.run_command("all", "--probe", "--baseline-scan", scan["scan_id"])
        plan = read(self.state / "plan.json")
        self.assertEqual(plan["subtitles"]["external"][sub]["status"], "unbound")
        self.assertEqual(plan["entries"][sub]["status"], "review")
        self.assertNotIn("related", plan["entries"][sub])

    def test_generic_name_with_another_resolved_release_never_exports(self):
        second = "_Incoming/Night.Ferry.2019.S01E01.1080p.mkv"
        render(self.root, VIDEO, "1280x720")
        render(self.root, second, "1920x1080")
        season = self.state / "cache" / cache_name(("season", 901, 1))
        seed = read(season)
        seed["value"][0]["runtime"] = 2
        write(season, seed)

        def check(first, other, original, fixed):
            run = self.run_command("all", "--probe")
            plan = read(self.state / "plan.json")
            for owner in (first, other):
                self.assertEqual(plan["entries"][owner]["media"]["id"], 901)
            for path in (original, fixed):
                self.assertEqual(plan["entries"][path]["status"], "review")
                self.assertEqual(plan["subtitles"]["external"][path]["status"], "unbound")
            self.assertIn("no verified", self.copy(run["plan_id"], fixed, code=2))

        paths = (VIDEO, second, ORIGINAL, FIXED)
        check(*paths)
        titled = [p.replace(".2019.", ".").replace("S01E01", "S01E01.Crossing") for p in paths]
        for p, target in zip(paths, titled, strict=True):
            (self.root / p).rename(self.root / target)
        check(*titled)

    def test_preview_replay_export_and_rollback(self):
        run = self.run_command("all")
        plan_id = run["plan_id"]
        plan = read(self.state / "plan.json")
        external = plan["subtitles"]["external"]
        self.assertEqual(
            {k: v["status"] for k, v in external.items()},
            {
                ORIGINAL: "aligned",
                DRIFT: "drift",
                CUT: "different_cut",
                LATE: "fixed_offset",
                FIXED: "fixed_offset",
                MISTAGGED: "language",
            },
        )
        self.assertEqual(plan["subtitles"]["videos"][VIDEO]["duration_ms"], 120_000)
        self.assertEqual(plan["entries"][ORIGINAL]["related"], VIDEO)
        for path in set(external) - {ORIGINAL}:
            self.assertEqual(plan["entries"][path]["status"], "review")
        self.assertEqual(run["verification"]["projected_moves"], 0)
        with (
            patch("reelnester.subtitle_media.inspect_video", side_effect=AssertionError),
            patch("reelnester.subtitle_media.read_external", side_effect=AssertionError),
        ):
            self.assertTrue(self.run_command("verify")["ok"])
            self.assertEqual(self.run_command("dry-run")["plan_id"], plan_id)
        html = (self.state / "review.html").read_text()
        for label in (
            "固定偏移",
            "+2000 ms",
            "疑似不同剪辑",
            "语言冲突",
            "逐渐漂移",
            "00:00:03.000 → 00:00:05.000",
        ):
            self.assertIn(label, html)
        for item in self.state.iterdir():
            if item.is_file():
                self.assertNotIn(b"The ferry found", item.read_bytes(), item.name)
        for path in (DRIFT, CUT, MISTAGGED, ORIGINAL, "../original.srt"):
            self.assertIn("no verified", self.copy(plan_id, path, code=2))
        self.assertIn("stale", self.copy("a" * 64, FIXED, code=2))
        for path, offset in ((FIXED, 2000), (LATE, -3000)):
            record = self.copy(plan_id, path)
            output = Path(record["copy"])
            self.assertEqual(output.parent, self.state / "subtitle-copies" / plan_id)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            self.assertEqual(record["offset_ms"], offset)
            self.assertEqual(record["sha256"], sha256(output.read_bytes()).hexdigest())
            self.assertEqual(
                subtitle_text.parse(output.read_bytes(), ".srt"), subtitle_text.parse(dialogue(), ".srt")
            )
            output.write_bytes(b"existing copy")
            self.copy(plan_id, path, code=2)
            self.assertEqual(output.read_bytes(), b"existing copy")
        self.assertEqual(self.snapshot(), self.before)
        proof = self.run_command("preflight")
        applied = self.run_command("apply", "--fingerprint", proof["fingerprint"])
        self.assertEqual(
            self.snapshot(), {plan["entries"][p]["target"]: v for p, v in self.before.items()}
        )
        rerun = self.run_command("all", "--baseline-scan", applied["baseline_scan"])
        self.assertEqual(rerun["stats"]["proposed_moves"], 0)
        self.assertTrue(self.run_command("rollback", "--run-id", applied["run_id"])["ok"])
        self.assertEqual(self.snapshot(), self.before)

    def test_changed_bytes_and_symlink_output_are_refused(self):
        self.run_command("scan")
        self.run_command("fetch", "--check-subtitles")
        plan = self.run_command("dry-run")["plan_id"]
        folder = self.state / "subtitle-copies"
        folder.mkdir()
        (folder / plan).symlink_to(self.root, target_is_directory=True)
        self.assertIn("unsafe", self.copy(plan, FIXED, code=2))
        (folder / plan).unlink()
        original = self.root / FIXED
        st = original.stat()
        original.write_bytes(original.read_bytes().replace(b"ferry", b"train"))
        os.utime(original, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertIn("evidence changed", self.copy(plan, FIXED, code=2))
        self.assertFalse(any(folder.iterdir()))
        self.config.write_text(self.config.read_text().replace("true", "false"))
        self.assertIn("subtitle policy", self.run_command("preflight", code=2))
