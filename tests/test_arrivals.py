"""Observe and deliver offline synthetic releases through the public arrivals command."""

import io
import json
import os
import shutil
import sqlite3
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import arrivals, cli, demo
from reelnester.io import read, write
from reelnester.providers import cache_name
from tests.media_samples import render_versions
from tests.nas_acceptance import ALTERNATE, CAPTIONS, EXPECTED, PRIMARY, STEM

MOVIE = "Blue.Observatory.2020.mp4"
TV = "Night.Ferry.S01E01.mkv"
SUB = "Night.Ferry.S01E01.en.srt"


class ArrivalTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.base / "incoming"
        self.target = self.base / "library"
        self.root.mkdir()
        self.target.mkdir()
        self.settings = replace(demo.prepare(self.base / "state"), root=str(self.root))
        self.queue = self.settings.state / "arrivals"
        self.policy = self.base / "arrivals.toml"
        self.config = self.base / "library.toml"
        self.config.write_text('root = "incoming"\nstate = "state"\n')
        self.enable()
        # Non-numeric delivery folders are additional title candidates.
        for folder in ("one", "two"):
            for kind, year in (("tv", ""), ("movie", "2020")):
                key = ("search", kind, folder, year, 1)
                write(
                    self.settings.state / "cache" / cache_name(key),
                    dict(key=key, value=dict(pages=0, items=[])),
                )

    def enable(self, *lines):
        self.policy.write_text(
            "\n".join(['target="library"', "enabled=true", "stable_seconds=5", *lines])
        )

    def deliver(self, group, *names):
        folder = self.root / group
        folder.mkdir(exist_ok=True)
        expected = {}
        for i, name in enumerate(names):
            data = bytes([i + 1]) * (100 + i)
            (folder / name).write_bytes(data)
            expected[name] = len(data)
        write(folder / ".ready.json", {"files": expected})
        return folder

    def call(self, seconds=10, **actions):
        with patch("reelnester.arrivals.time.time_ns", return_value=seconds * 10**9):
            return arrivals.command(self.settings, self.policy, **actions)

    def invoke(self, *args):
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            code = cli.main(
                [
                    "arrivals",
                    "--config",
                    str(self.config),
                    "--policy",
                    str(self.policy),
                    *args,
                ]
            )
        return code, json.loads(stdout.getvalue()) if stdout.getvalue() else stderr.getvalue()

    def test_preview_requires_two_observations_and_explicit_execution(self):
        folder = self.deliver("one", MOVIE)
        self.assertEqual(self.call()["counts"], {"waiting": 1})
        self.assertEqual(self.call(14, run=True)["counts"], {"waiting": 1})
        preview = self.call(15)
        self.assertEqual(preview["counts"], {"ready": 1})
        self.assertEqual(preview["groups"][0]["preferred"], "hardlink")
        self.assertTrue(preview["groups"][0]["retain_source"])
        item = preview["groups"][0]["items"][0]
        self.assertEqual(item["src"], "one/" + MOVIE)
        self.assertEqual(list(self.target.iterdir()), [])
        self.assertEqual(self.call(status=True)["jobs"], [])
        result = self.call(16, run=True)
        self.assertEqual(result["counts"], {"done": 1})
        self.assertEqual(result["groups"][0]["id"], preview["groups"][0]["id"])
        self.assertTrue((folder / MOVIE).samefile(self.target / item["dst"]))
        self.assertEqual(self.call(30, run=True)["counts"], {"completed": 1})
        self.assertEqual(len(self.call(status=True)["jobs"]), 1)

    def test_marker_member_or_observation_gap_resets_wait(self):
        folder = self.deliver("one", MOVIE)
        self.call()
        payload = folder / MOVIE
        payload.write_bytes(b"b" * payload.stat().st_size)
        self.assertEqual(self.call(20)["counts"], {"waiting": 1})
        extra = folder / "unannounced.en.srt"
        extra.touch()
        self.assertEqual(self.call(28)["counts"], {"waiting": 1})
        extra.unlink()
        self.assertEqual(self.call(36)["counts"], {"waiting": 1})
        marker = folder / ".ready.json"
        write(marker, read(marker))
        self.assertEqual(self.call(45)["counts"], {"waiting": 1})
        self.assertEqual(self.call(50)["counts"], {"ready": 1})
        parked = folder.rename(self.base / "away")
        self.assertFalse(self.call(51)["groups"])
        parked.rename(folder)
        self.assertEqual(self.call(60, run=True)["counts"], {"waiting": 1})
        self.assertEqual(list(self.target.iterdir()), [])

    def test_download_stems_before_media_and_release_tags_never_authorize_a_move(self):
        marks = (
            "tmp",
            "Temp",
            "DOWNLOAD",
            "partial.1080p",
            "part.720p",
            "aria2.WEB-DL",
            "download.HDR10",
            "temp.DV",
            "download.DolbyVision",
            "partial.1080p-WEB-DL",
            "partial.HR-HDTV",
            "partial.NC-17",
            "partial.AC3",
            "partial.EAC3",
            "partial.FLAC",
        )
        for number, marker in enumerate(marks):
            for original, good in ((MOVIE, TV), (TV, MOVIE)):
                case = self.base / str(number) / Path(original).suffix[1:]
                case.mkdir(parents=True)
                self.root = case / "incoming"
                self.target = case / "library"
                self.policy = case / "arrivals.toml"
                self.root.mkdir()
                self.target.mkdir()
                self.settings = replace(demo.prepare(case / "state"), root=str(self.root))
                self.enable('strategy = "move"', "seeding = false")
                item = Path(original)
                name = f"{item.stem}.{marker}{item.suffix}"
                file = self.deliver("101", name) / name
                self.deliver("102", good)
                with self.subTest(name=name):
                    self.call()
                    result = self.call(20, run=True)
                    self.assertTrue(file.exists())
                    self.assertEqual(result["counts"], {"waiting": 1, "done": 1})
                    self.assertEqual([job["group"] for job in self.call(status=True)["jobs"]], ["102"])
                    file.rename(file.parent / original)
                    write(file.parent / ".ready.json", {"files": {original: 100}})
                    self.assertEqual(self.call(30, run=True)["counts"], {"waiting": 1, "completed": 1})
                    self.assertEqual(self.call(40, run=True)["counts"], {"done": 1, "completed": 1})

    def test_disabled_policy_and_invalid_types_never_execute(self):
        self.deliver("one", MOVIE)
        self.policy.write_text('target = "library"')
        self.assertEqual(self.invoke()[0], 0)
        self.assertEqual(self.invoke("--run")[0], 2)
        for bad in (
            'enabled = "true"',
            "stable_seconds = true",
            "stable_seconds = 0",
            'seeding = "false"',
            'strategy = "move"',
            'strategy = ["bad"]',
            "automatic = true",
        ):
            with self.subTest(bad=bad):
                self.policy.write_text('target = "library"\n' + bad)
                self.assertEqual(self.invoke()[0], 2)
        self.assertEqual(list(self.target.iterdir()), [])

    def test_pause_is_persistent_and_resume_does_not_move(self):
        self.deliver("one", TV, SUB)
        self.call()
        self.assertTrue(self.invoke("--pause")[1]["paused"])
        self.assertTrue(self.call(30, run=True)["paused"])
        self.assertTrue(self.invoke("--status")[1]["paused"])
        self.assertFalse(self.invoke("--resume")[1]["paused"])
        self.assertFalse(list(self.target.iterdir()))
        self.assertEqual(self.call(31, run=True)["counts"], {"done": 1})

    def test_reviews_are_independent_and_same_destination_blocks_both(self):
        self.deliver("a", TV)
        self.deliver("b", TV)
        self.deliver("c", MOVIE)
        self.deliver("d", "Unidentified.mkv")
        self.call()
        result = self.call(21, run=True)
        self.assertEqual(result["counts"], {"done": 1, "review": 3})
        self.assertEqual(result["new_reviews"], 3)
        report = self.queue / "review.json"
        before = report.read_bytes(), report.stat().st_mtime_ns
        self.assertEqual({r["group"] for r in read(report)["items"]}, {"a", "b", "d"})
        self.assertEqual({r["status"] for r in read(report)["items"]}, {"review"})
        self.assertEqual(len(list(self.target.rglob("*.mp4"))), 1)
        self.assertFalse(list(self.target.rglob("*.mkv")))
        self.assertEqual(self.call(30, run=True)["new_reviews"], 0)
        self.assertEqual((report.read_bytes(), report.stat().st_mtime_ns), before)

    def test_presence_of_an_unrelated_subdirectory_does_not_reset_root(self):
        self.deliver(".", MOVIE)
        self.call()
        self.deliver("b", TV, SUB)
        result = self.call(20, run=True)
        self.assertEqual(result["counts"], {"done": 1, "waiting": 1})
        self.assertEqual(self.call(30, run=True)["counts"], {"completed": 1, "done": 1})

    def test_source_and_target_must_be_separate_and_pinned(self):
        source = self.settings.state / "child"
        source.mkdir()
        with self.assertRaises(ValueError):
            arrivals.command(replace(self.settings, root=str(source)), self.policy)
        for path in ("incoming", "incoming/sub", "state", "state/sub", ".", "alias"):
            with self.subTest(path=path):
                (self.root / "sub").mkdir(exist_ok=True)
                (self.settings.state / "sub").mkdir(exist_ok=True)
                if path == "alias":
                    (self.base / "alias").symlink_to(self.target)
                self.policy.write_text(f'target = "{path}"')
                with self.assertRaises(ValueError):
                    self.call()
        self.enable()
        self.deliver("one", TV)
        self.call()
        for folder in (self.target, self.root):
            with self.subTest(folder=folder):
                old = folder.rename(self.base / "displaced")
                folder.mkdir()
                with self.assertRaises(ValueError):
                    self.call(20, run=True)
                self.assertFalse(list(folder.iterdir()))
                folder.rmdir()
                old.rename(folder)

    def test_run_after_io_error_reuses_one_job_and_checks_current_authorization(self):
        other = self.deliver("two", MOVIE)
        self.deliver("one", TV)
        self.call()
        advance = arrivals.arrival_transfer.advance

        def fail_one(job, save, check_ready):
            if job["group"] == "one":
                raise OSError("offline")
            return advance(job, save, check_ready)

        with patch.object(arrivals.arrival_transfer, "advance", fail_one):
            result = self.call(20, run=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["counts"], {"failed": 1, "done": 1})
        self.assertTrue((other / MOVIE).exists())
        self.assertEqual(self.call(21)["counts"], {"pending": 1, "completed": 1})
        self.enable('strategy = "move"', "seeding = false")
        self.assertEqual(self.call(22, run=True)["counts"], {"review": 1, "completed": 1})
        self.assertFalse(list(self.target.rglob("*.mkv")))
        self.policy.write_text('target = "library"')
        with self.assertRaises(ValueError):
            self.call(23, run=True)
        self.enable()
        self.assertEqual(self.call(30, run=True)["counts"], {"done": 1, "completed": 1})
        self.assertEqual(len(self.call(status=True)["jobs"]), 2)
        self.assertEqual(len(list(self.target.rglob("*.mkv"))), 1)

    def test_move_consumes_all_payloads_only_once(self):
        self.enable('strategy = "move"', "seeding = false")
        folder = self.deliver("one", TV, SUB)
        self.call(10)
        preview = self.call(18)["groups"][0]
        self.assertFalse(preview["retain_source"])
        self.assertEqual(preview["strategy"], "move")
        self.assertEqual(self.call(20, run=True)["counts"], {"done": 1})
        self.assertEqual(sorted(p.name for p in folder.iterdir()), [".ready.json"])
        self.assertEqual(self.call(35, run=True)["counts"], {"completed": 1})
        self.assertEqual(len(self.call(status=True)["jobs"]), 1)
        self.assertEqual(len(list(self.target.rglob("*.mkv"))), 1)
        (folder / TV).write_bytes(b"new")
        self.assertEqual(self.call(50, run=True)["counts"], {"review": 1})
        self.assertEqual((folder / TV).read_bytes(), b"new")

    def test_new_collision_keeps_the_older_job_reservation(self):
        self.enable('strategy = "move"', "seeding = false")
        old = self.deliver("101", TV)
        self.call()
        with patch.object(arrivals.arrival_transfer, "advance", side_effect=OSError):
            failed = self.call(20, run=True)
        self.assertEqual(failed["counts"], {"failed": 1})
        new = self.deliver("102", TV)
        self.call(30)
        result = self.call(40, run=True)
        first, second = result["groups"]
        self.assertEqual((first["group"], first["status"]), ("101", "done"))
        self.assertEqual(first["id"], failed["groups"][0]["id"])
        self.assertEqual((second["group"], second["status"]), ("102", "review"))
        self.assertFalse((old / TV).exists())
        self.assertTrue((new / TV).exists())
        self.assertEqual(len(self.call(status=True)["jobs"]), 1)

    def test_database_links_and_unknown_database_fail_closed(self):
        self.queue.mkdir()
        unrelated = self.base / "other"
        unrelated.touch()
        db = self.queue / "queue.sqlite"
        os.link(unrelated, db)
        with self.assertRaises(ValueError):
            self.call()
        self.assertEqual(unrelated.read_bytes(), b"")
        db.unlink()
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE other(value)")
        with self.assertRaises(ValueError):
            self.call()

    def test_pause_between_groups_and_retry_stays_bound_to_one_delivery(self):
        self.deliver("one", MOVIE)
        self.deliver("two", TV)
        self.call()
        advance = arrivals.arrival_transfer.advance

        def stop_after(*args):
            advance(*args)
            self.call(pause=True)

        with patch.object(arrivals.arrival_transfer, "advance", stop_after):
            result = self.call(20, run=True)
        self.assertEqual(result["counts"], {"done": 1, "ready": 1})
        self.assertTrue(result["paused"])
        self.assertEqual(len(self.call(status=True)["jobs"]), 1)
        self.call(resume=True)
        self.assertEqual(self.call(25, run=True)["counts"], {"completed": 1, "done": 1})

    def test_unrelated_correction_does_not_block_a_retry(self):
        self.deliver("one", TV)
        corrections = self.base / "corrections.json"
        self.settings = replace(self.settings, corrections=corrections)
        write(corrections, {})
        self.call()
        with patch.object(arrivals.arrival_transfer, "advance", side_effect=OSError):
            self.assertEqual(self.call(20, run=True)["counts"], {"failed": 1})
        write(corrections, {"other/unknown.mp4": {"hold": True}})
        self.assertEqual(self.call(21, run=True)["counts"], {"done": 1})

    def test_edits_during_preview_stop_execution(self):
        self.deliver("one", TV)
        corrections = self.base / "corrections.json"
        self.settings = replace(self.settings, corrections=corrections)
        write(corrections, {})
        self.call()
        plan = arrivals.arrival_groups.plan

        def change(*args, **kwargs):
            result = plan(*args, **kwargs)
            write(corrections, {"one/" + TV: {"hold": True}})
            return result

        with patch.object(arrivals.arrival_groups, "plan", change):
            self.assertEqual(self.call(20, run=True)["counts"], {"review": 1})
        self.assertFalse(list(self.target.iterdir()))
        self.assertEqual(self.call(status=True)["jobs"], [])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_ambiguous_caption_holds_the_group_then_measured_versions_arrive_together(self):
        self.settings = replace(self.settings, best_version=True)
        folder = self.root / "_Incoming"
        folder.mkdir()
        video, caption = STEM + ".mkv", STEM + ".en.srt"
        render_versions(self.root, video, ALTERNATE)
        for src, owner in CAPTIONS.items():
            file = self.root / (caption if owner == PRIMARY else src)
            file.write_text(f"1\n00:00:01,000 --> 00:00:02,000\n{owner}\n")

        def ready():
            sizes = {f.name: f.stat().st_size for f in folder.iterdir() if f.name != ".ready.json"}
            write(folder / ".ready.json", {"files": sizes})

        ready()
        self.call()
        held = self.call(20, run=True)
        self.assertEqual(held["counts"], {"review": 1})
        self.assertIn("唯一版本标记", held["groups"][0]["reason"])
        self.assertFalse(list(self.target.iterdir()))
        (self.root / video).rename(self.root / PRIMARY)
        (self.root / caption).rename(self.root / next(p for p, v in CAPTIONS.items() if v == PRIMARY))
        ready()
        self.assertEqual(self.call(30, run=True)["counts"], {"waiting": 1})
        self.assertEqual(self.call(40, run=True)["counts"], {"done": 1})
        for sub, owner in CAPTIONS.items():
            target = EXPECTED[owner][1]
            self.assertTrue((self.root / owner).samefile(self.target / (target + ".mkv")))
            self.assertTrue((self.root / sub).samefile(self.target / (target + ".en.srt")))
        self.assertEqual(self.call(50, run=True)["counts"], {"completed": 1})

    def test_unsupported_source_options_are_not_ignored(self):
        for changes in [
            dict(host="nas"),
            dict(probe_root=self.root),
            dict(compare_content=True),
            dict(check_subtitles=True),
            dict(baseline_scan="a" * 64),
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                arrivals.command(replace(self.settings, **changes), self.policy)
