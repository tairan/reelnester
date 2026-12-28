"""Reject incomplete media before comparing otherwise credible releases."""

import os
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from reelnester import demo, execution, pipeline
from reelnester.catalog import Catalog
from reelnester.io import read
from reelnester.layout import groups
from reelnester.projection import validate
from tests.test_planner import episode, snapshot
from tests.test_selection import build, probe


class VersionInputs(unittest.TestCase):
    def setUp(self):
        self.catalog = Catalog()
        root = "TV Shows/Aurora (2020)"
        self.catalog.add(episode().media, root)
        self.old = root + "/Season 01/Aurora (2020) - S01E02 [1080p].mkv"
        self.source = "_Incoming/A/Aurora.S01E02.mkv"

    def test_download_markers_hold_the_file_and_its_companions_in_place(self):
        for tag in ("partial", "INCOMPLETE", "truncated", "下载中", "未完成", "", "aria2", "!qB"):
            with self.subTest(tag=tag):
                marker = tag in ("aria2", "!qB")
                path = self.source if marker or not tag else self.source[:-4] + "." + tag + ".mkv"
                side = path[:-4] + ".zh.srt"
                inputs = [path, side]
                if marker:
                    inputs.append(path + "." + tag)
                ix = snapshot(*inputs, existing=[self.old])
                if not tag:
                    ix["rows"][path]["size"] = 0
                tech = {path: probe(3840), self.old: probe()}
                plan, review = build(ix, tech, catalog=self.catalog)
                self.assertEqual(
                    list(groups(ix["rows"], {path: episode()}, self.catalog, best=True)), []
                )
                self.assertFalse(plan["selections"])
                self.assertEqual(set(review["items"]), set(inputs))
                self.assertEqual(plan["stats"]["proposed_moves"], 0)
                for src in inputs:
                    self.assertIn("下载", review["items"][src]["check"])
                self.assertEqual(plan["entries"][self.old]["status"], "keep")

    def test_marker_after_video_extension_holds_partial_file_and_companions(self):
        side = self.source[:-4] + ".zh.srt"
        for tag in ("partial", "INCOMPLETE", "truncated", "Downloading", "下载中", "未完成"):
            partial = self.source + "." + tag
            for files in [(partial, side), (self.source, partial, side)]:
                with self.subTest(tag=tag, paired=self.source in files):
                    ix = snapshot(*files, existing=[self.old])
                    tech = {self.source: probe(3840), self.old: probe()}
                    plan, review = build(ix, tech, catalog=self.catalog)
                    self.assertFalse(plan["selections"])
                    self.assertEqual(plan["stats"]["proposed_moves"], 0)
                    self.assertEqual(set(review["items"]), set(files))
                    for src in files:
                        self.assertIn("下载", review["items"][src]["check"])

    def test_download_marker_uses_the_same_path_folding_as_the_plan(self):
        marker = self.source[:-4] + ".MKV.aria2"
        ix = snapshot(self.source, marker, existing=[self.old])
        plan, _ = build(ix, {self.source: probe(3840), self.old: probe()}, catalog=self.catalog)
        self.assertFalse(plan["selections"])
        self.assertEqual(plan["stats"]["proposed_moves"], 0)

    def test_proven_sidecar_for_another_episode_does_not_freeze_the_season(self):
        other = self.old.replace("S01E02", "S01E03")
        sub = other[:-4] + ".en.srt"
        probes = {self.source: probe(3840), self.old: probe()}
        for attachment, blocked in [
            (sub, False),
            (other.rsplit("/", 1)[0] + "/unknown.srt", True),
            (self.old[:-4] + ".en.srt", True),
        ]:
            with self.subTest(attachment=attachment):
                ix = snapshot(self.source, existing=[self.old, other, attachment])
                plan, _ = build(ix, probes, catalog=self.catalog)
                self.assertEqual(bool(plan["selections"]), not blocked)
                for p in (other, attachment):
                    self.assertEqual(plan["entries"][p]["target"], p)

    def test_literal_part_and_titles_do_not_block_selection(self):
        for token in ("Part.2", "Part.I", "Incomplete.Story"):
            path = self.source[:-4] + "." + token + ".mkv"
            ix = snapshot(path, existing=[self.old])
            plan, _ = build(ix, {path: probe(3840), self.old: probe()}, catalog=self.catalog)
            self.assertIn(path, plan["selections"])

    def test_primary_destination_is_bound_to_the_final_reserved_name(self):
        ix = snapshot(self.source, existing=[self.old])
        for rate in (4000000, 8000000):
            winner = self.old if rate < 5000000 else self.source
            plan, _ = build(ix, {self.source: probe(rate=rate), self.old: probe()}, catalog=self.catalog)
            group = plan["selections"][winner]
            self.assertEqual(group["primary_target"], plan["entries"][winner]["target"])
            group["primary_target"] = "Movies/Different.mkv"
            with self.assertRaisesRegex(ValueError, "primary target"):
                validate(ix, plan)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_measured_versions_apply_repeat_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp):
            config = replace(demo.prepare(Path(tmp) / "state"), best_version=True)
            root = Path(config.root)
            for sample in (root / "_Incoming/Box/Leaf").iterdir():
                sample.unlink()
            source = "_Incoming/Night.Ferry.S01E01"
            winner = source + ".mkv"
            loser = source + ".720p.mkv"
            sub = source + ".720p.en.srt"
            (root / sub).write_bytes(b"alternate caption")
            # Sparse black frames and silent audio reach the episode runtime cheaply.
            (root / winner).unlink()
            for path, size in [(winner, "320x180"), (loser, "160x90")]:
                subprocess.run(
                    [
                        "ffmpeg",
                        "-nostdin",
                        "-v",
                        "error",
                        "-f",
                        "lavfi",
                        "-i",
                        f"color=size={size}:rate=1/10",
                        "-f",
                        "lavfi",
                        "-i",
                        "anullsrc=r=8000:cl=mono",
                        "-t",
                        "2400",
                        "-c:v",
                        "ffv1",
                        "-c:a",
                        "flac",
                        "-threads",
                        "1",
                        str(root / path),
                    ],
                    check=True,
                    timeout=60,
                )

            def files():
                return {
                    p.relative_to(root).as_posix(): (p.stat().st_ino, p.read_bytes())
                    for p in root.rglob("*")
                    if p.is_file()
                }

            before = files()
            self.assertTrue(pipeline.run("all", config)["verification"]["ok"])
            plan = read(config.state / "plan.json")
            entries = plan["entries"]
            self.assertEqual(list(plan["selections"]), [winner])
            self.assertEqual(entries[loser]["status"], "duplicate")
            self.assertEqual(entries[sub]["related"], loser)
            self.assertTrue(entries[sub]["target"].startswith("_Review/Duplicates/"))
            proof = execution.run("preflight", config)
            applied = execution.run("apply", config, fingerprint=proof["fingerprint"])
            self.assertEqual(files(), {entries[p]["target"]: v for p, v in before.items()})
            repeat = pipeline.run("all", replace(config, baseline_scan=applied["baseline_scan"]))
            self.assertEqual(repeat["stats"]["proposed_moves"], 0)
            self.assertEqual(repeat["stats"]["create_dirs"], 0)
            self.assertTrue(execution.run("rollback", config, run_id=applied["run_id"])["ok"])
            self.assertEqual(files(), before)
