"""Exercise a complete offline preview, execution, recovery and rerun on disposable trees."""

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from reelnester import demo, execution, pipeline, worker
from reelnester.catalog import fingerprint
from reelnester.config import Settings
from reelnester.io import read, write
from tests.test_report import Audit


def movie(name, ident):
    return f"<movie><title>{name}</title><year>2020</year><tmdbid>{ident}</tmdbid></movie>"


BLURAY = (
    "BDMV/index.bdmv",
    "BDMV/PLAYLIST/00001.mpls",
    "BDMV/CLIPINF/00001.clpi",
    "BDMV/STREAM/00001.m2ts",
    "CERTIFICATE/id.bdmv",
)
DVD = ("VIDEO_TS/VIDEO_TS.IFO", "VIDEO_TS/VTS_01_0.IFO", "VIDEO_TS/VTS_01_1.VOB")


class DiscWorkflow(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(base)))
        self.enterContext(patch("reelnester.providers.Store._json", side_effect=AssertionError))
        self.root, self.state = base / "media", base / "state"
        self.config = Settings(self.state, str(self.root))
        self.root.mkdir()

    def put(self, name, text=None):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text or name, encoding="utf-8")

    def family(self):
        for name in (*BLURAY, "Extras/Scene.mkv", "Trailers/First.mp4", "Samples/Clip.mp4"):
            self.put("_Incoming/July (2020)/" + name)
        self.put("_Incoming/July (2020)/movie.nfo", movie("July", 701))
        (self.root / "_Incoming/July (2020)/BDMV/BACKUP/CLIPINF").mkdir(parents=True)
        for i in (1, 2):
            base = f"_Incoming/August (2020)/Disc {i}/"
            for name in DVD:
                self.put(base + name)
            (self.root / base / "AUDIO_TS").mkdir()
        self.put("_Incoming/August (2020)/movie.nfo", movie("August", 702))
        self.put("_Incoming/September (2020).iso")
        self.put("_Incoming/September (2020).nfo", movie("September", 703))
        self.put("_Incoming/September (2020).en.srt")

    def files(self):
        return {
            str(p.relative_to(self.root)): (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes())
            for p in self.root.rglob("*")
            if p.is_file()
        }

    def dirs(self):
        return {
            str(p.relative_to(self.root)): p.stat().st_ino for p in self.root.rglob("*") if p.is_dir()
        }

    def preview(self):
        report = pipeline.run("all", self.config)
        self.assertTrue(report["verification"]["ok"])
        self.assertEqual(report["verification"]["queries"], 0)
        self.assertEqual(report["verification"]["projected_queries"], 0)
        return read(self.state / "plan.json")

    def test_unknown_disc_has_one_searchable_review_entry_and_all_physical_rows(self):
        for name in (*BLURAY, "Trailers/<dusk>.mp4", "Extras/Cast.mkv", "Samples/Try.mkv"):
            self.put("_Incoming/July (2020)/" + name)
        plan = self.preview()
        self.assertEqual(plan["stats"]["proposed_moves"], 0)
        self.assertEqual(plan["stats"]["video_candidates"], 1)
        items = read(self.state / "review.json")["items"]
        self.assertEqual(list(items), ["_Incoming/July (2020)/BDMV/index.bdmv"])
        disc = next(iter(items.values()))["disc"]
        self.assertEqual(set(disc["members"]), self.files().keys())
        self.assertEqual(plan["stats"]["files_by_status"], {"review": len(self.files())})
        self.assertEqual(sum(plan["stats"]["review_reasons"].values()), 1)
        doc = (self.state / "review.html").read_text(encoding="utf-8")
        self.assertEqual(Audit(doc).initial, ["video"])
        self.assertIn("&lt;dusk&gt;.mp4", doc)
        self.assertNotIn("<dusk>", doc)
        self.assertEqual(doc.count('class="disc-path"'), len(self.files()))

    def test_shared_caption_keeps_the_same_scope_when_neighbor_is_archived(self):
        demo.prepare(self.state)  # Only its synthetic provider cache is used.
        stem = "_Review/NeedsIdentification/Blue.Observatory.2020"
        iso, video, side = (stem + ext for ext in (".iso", ".mp4", ".en.srt"))
        for src in (iso, video, side):
            self.put(src)
        before = self.files()
        initial = pipeline.run("all", self.config)
        self.assertTrue(initial["verification"]["ok"])
        self.assertEqual(initial["unavailable"], 0)
        self.assertEqual(initial["stats"]["proposed_moves"], 1)
        plan = read(self.state / "plan.json")
        self.assertTrue(plan["entries"][video]["target"].startswith("Movies/"))
        for src in (iso, side):
            self.assertEqual(plan["entries"][src]["target"], src)
        proof = execution.run("preflight", self.config)
        done = execution.run("apply", self.config, fingerprint=proof["fingerprint"])
        self.config = replace(self.config, baseline_scan=done["baseline_scan"])
        self.assertEqual(self.preview()["stats"]["proposed_moves"], 0)
        items = read(self.state / "review.json")["items"]
        self.assertEqual(list(items), [iso])
        self.assertEqual(set(items[iso]["disc"]["members"]), {iso, side})
        execution.run("rollback", self.config, run_id=done["run_id"])
        self.assertEqual(before, self.files())

    def test_pending_or_foreign_trailer_and_paired_downloads_stay_with_disc(self):
        base = "_Incoming/July (2020)/"
        for item in BLURAY:
            self.put(base + item)
        self.put(base + "movie.nfo", movie("July", 701))
        trailer = base + "July (2020)-trailer"
        self.put(trailer + ".mp4")
        self.put(trailer + ".en.srt")
        self.put(trailer + ".nfo", movie("July", 701))
        self.put(base + "poster.jpg")
        self.put(base + "July (2020).en.srt")
        for suffix in (
            "July (2020)-trailer.mp4.partial",
            "July (2020)-trailer.mp4.aria2",
            "poster.jpg.aria2",
            "July (2020).zh.srt.aria2",
            "fanart.jpg.partial",
            "July (2020).en.srt.aria2",
        ):
            with self.subTest(suffix=suffix):
                self.put(base + suffix)
                plan = self.preview()
                self.assertEqual(plan["stats"]["proposed_moves"], 0)
                self.assertEqual(len(read(self.state / "review.json")["items"]), 1)
                (self.root / base / suffix).unlink()
        before = self.files()
        plan = self.preview()
        for src in before:
            self.assertEqual(plan["entries"][src]["target"], src.replace("_Incoming/", "Movies/"))
        proof = execution.run("preflight", self.config)
        applied = execution.run("apply", self.config, fingerprint=proof["fingerprint"])
        execution.run("rollback", self.config, run_id=applied["run_id"])
        self.assertEqual(self.files(), before)
        foreign = base + "Other.2020.trailer"
        self.put(foreign + ".mp4")
        self.put(foreign + ".nfo", movie("Other", 702))
        self.put(foreign + ".en.srt")
        self.assertEqual(self.preview()["stats"]["proposed_moves"], 0)
        self.assertEqual(len(read(self.state / "review.json")["items"]), 1)

    def test_conflicting_external_ids_across_a_set(self):
        base = "_Incoming/July (2020)"
        for number in (1, 2):
            for item in DVD:
                self.put(f"{base}/Disc {number}/{item}")
        for source, prefix in (("imdbid", "tt"), ("tvdbid", "")):
            with self.subTest(source=source):
                for number in (1, 2):
                    tag = f"<{source}>{prefix}900000{number}</{source}>"
                    self.put(
                        f"{base}/Disc {number}/movie.nfo",
                        movie("July", 701).replace("</movie>", tag + "</movie>"),
                    )
                self.assertEqual(self.preview()["stats"]["proposed_moves"], 0)
                self.assertEqual(len(read(self.state / "review.json")["items"]), 1)
        self.put(f"{base}/Disc 2/movie.nfo", movie("July", 701))
        self.assertEqual(self.preview()["stats"]["proposed_moves"], 8)

    def test_iso_in_collector_keeps_its_named_subfolder_caption(self):
        for ext in (".iso", ".nfo"):
            self.put("_Incoming/July (2020)" + ext, movie("July", 701))
        sub = "Subs/July (2020).en.srt"
        self.put("_Incoming/" + sub)
        before = self.files()
        plan = self.preview()
        self.assertEqual(plan["entries"]["_Incoming/" + sub]["target"], "Movies/July (2020)/" + sub)
        proof = execution.run("preflight", self.config)
        applied = execution.run("apply", self.config, fingerprint=proof["fingerprint"])
        self.assertIn("Movies/July (2020)/" + sub, self.files())
        execution.run("rollback", self.config, run_id=applied["run_id"])
        self.assertEqual(self.files(), before)

    def test_shared_subdirectory_keeps_disc_and_allows_a_confirmed_neighbor(self):
        demo.prepare(self.state)
        self.put("_Incoming/July (2020).iso")
        self.put("_Incoming/July (2020).nfo", movie("July", 701))
        self.put("_Incoming/Subs/July (2020).en.srt")
        self.put("_Incoming/Blue.Observatory.2020.mp4")
        self.put("_Incoming/Subs/Blue.Observatory.2020.en.srt")
        before = self.files()
        report = pipeline.run("all", self.config)
        self.assertTrue(report["verification"]["ok"])
        self.assertEqual(report["unavailable"], 0)
        plan = read(self.state / "plan.json")
        self.assertNotIn("disc_dirs", plan)
        for p in before:
            self.assertEqual(plan["entries"][p]["target"] == p, "July" in p)
        self.assertEqual(len(read(self.state / "review.json")["items"]), 1)
        proof = execution.run("preflight", self.config)
        done = execution.run("apply", self.config, fingerprint=proof["fingerprint"])
        self.config = replace(self.config, baseline_scan=done["baseline_scan"])
        self.assertEqual(self.preview()["stats"]["proposed_moves"], 0)
        self.assertEqual(len(read(self.state / "review.json")["items"]), 1)
        execution.run("rollback", self.config, run_id=done["run_id"])
        self.assertEqual(before, self.files())

    def test_unresolved_subfolder_does_not_release_an_isolated_caption_on_rerun(self):
        self.put("_Incoming/July (2020).iso")
        self.put("_Incoming/July (2020).nfo", movie("July", 701))
        for name in ("Other (2019).en.srt", "zh.srt", "July (2020).en.srt.aria2"):
            with self.subTest(name=name):
                src = f"_Incoming/Subs/{name}"
                self.put(src)
                self.assertEqual(self.preview()["stats"]["proposed_moves"], 0)
                (self.root / src).unlink()

    def test_nested_caption_and_control_hold_the_disc_even_without_a_direct_subtitle(self):
        for root in ("_Incoming", "_Incoming/July (2020)", "_Review/NeedsIdentification"):
            with self.subTest(root=root):
                stem = root + "/July (2020)"
                self.put(stem + ".iso")
                self.put(stem + ".nfo", movie("July", 701))
                for suffix in ("", ".aria2"):
                    path = root + "/Subs/zh/July (2020).zh.srt" + suffix
                    self.put(path)
                    self.assertEqual(self.preview()["stats"]["proposed_moves"], 0)
                    group = read(self.state / "review.json")["items"][stem + ".iso"]["disc"]
                    self.assertIn(path, group["members"])
                    (self.root / path).unlink()
                for suffix in (".iso", ".nfo"):
                    (self.root / (stem + suffix)).unlink()

    def test_exactly_named_iso_trailer_in_collector_keeps_its_controls_and_captions(self):
        stem = "_Incoming/July (2020)"
        self.put(stem + ".iso")
        self.put(stem + ".nfo", movie("July", 701))
        prefix = stem + "-trailer"
        self.put(prefix + ".mp4")
        self.put(prefix + ".nfo", movie("July", 701))
        self.put(prefix + ".en.srt")
        self.put(prefix + ".mp4.partial")
        self.assertEqual(self.preview()["stats"]["proposed_moves"], 0)
        self.assertEqual(len(read(self.state / "review.json")["items"]), 1)
        (self.root / (prefix + ".mp4.partial")).unlink()
        plan = self.preview()
        for src in self.files():
            self.assertEqual(plan["entries"][src]["target"], "Movies/July (2020)/" + Path(src).name)

    def test_shared_caption_does_not_move_away_from_two_unresolved_isos(self):
        stem = "_Incoming/July (2020)"
        for ext in (".iso", ".nfo", ".en.iso", ".en.srt"):
            self.put(stem + ext, movie("July", 701))
        plan = self.preview()
        self.assertEqual(plan["stats"]["proposed_moves"], 0)
        self.assertFalse(plan["create_dirs"])

    def test_member_hold_is_frozen_and_changed_instructions_block_apply(self):
        self.family()
        src = "_Incoming/July (2020)/BDMV/STREAM/00001.m2ts"
        self.preview()
        row = read(self.state / "index.json")["rows"][src]
        notes = self.state / "notes.json"
        hold = {src: dict(fingerprint=fingerprint(row), source="人工核实发行版", hold=True)}
        write(notes, hold)
        self.config = replace(self.config, corrections=notes)
        plan = self.preview()
        self.assertEqual(read(self.state / "evidence.json")["facts"]["corrections"], hold)
        self.assertEqual(len(read(self.state / "review.json")["items"]), 1)
        for p in self.files():
            self.assertEqual(plan["entries"][p]["target"] == p, "July" in p)
        proof = execution.run("preflight", self.config)
        write(notes, {})
        with self.assertRaisesRegex(ValueError, "corrections changed"):
            execution.run("apply", self.config, fingerprint=proof["fingerprint"])
        self.assertEqual(execution.run("status", self.config)["state"], "empty")

    def test_complete_trees_resume_verify_rerun_and_reverse(self):
        self.family()
        before, original = self.files(), self.dirs()
        plan = self.preview()
        self.assertEqual(plan["stats"]["proposed_moves"], len(before))
        self.assertEqual(read(self.state / "review.json")["items"], {})
        self.assertEqual(plan["stats"]["video_candidates"], 3)
        proof = execution.run("preflight", self.config)
        record = worker._event

        def stop(db, run, pos, stage, *args):
            if stage == "running" and pos == len(plan["create_dirs"]) + 2:
                raise KeyboardInterrupt
            record(db, run, pos, stage, *args)

        with patch.object(worker, "_event", stop), self.assertRaises(KeyboardInterrupt):
            execution.run("apply", self.config, fingerprint=proof["fingerprint"])
        run_id = execution.run("status", self.config)["run_id"]
        done = execution.run("resume", self.config, run_id=run_id)
        self.assertTrue(done["ok"])
        self.assertEqual(done["verified_files"], len(before))
        self.assertEqual(done["moved_files"], len(before))
        self.assertEqual(self.dirs(), {**original, **done["created"]})
        expected = {}
        for src, sig in before.items():
            dst = src.replace("_Incoming/", "Movies/", 1)
            if src.startswith("_Incoming/September"):
                dst = "Movies/September (2020)/" + Path(src).name
            expected[dst] = sig
        self.assertEqual(self.files(), expected)
        for name in (
            "July (2020)/BDMV/BACKUP/CLIPINF",
            "August (2020)/Disc 1/AUDIO_TS",
            "August (2020)/Disc 2/AUDIO_TS",
        ):
            self.assertIn(f"Movies/{name}", done["created"])
        self.config = replace(self.config, baseline_scan=done["baseline_scan"])
        again = self.preview()
        self.assertEqual(again["stats"]["proposed_moves"], 0)
        self.assertEqual(again["create_dirs"], [])
        self.assertEqual(read(self.state / "review.json")["items"], {})
        restored = execution.run("rollback", self.config, run_id=run_id)
        self.assertTrue(restored["ok"])
        self.assertEqual(self.files(), before)
        self.assertEqual(self.dirs(), original)

    def test_second_disc_collision_before_and_after_preflight(self):
        self.family()
        before = self.files()
        self.preview()
        proof = execution.run("preflight", self.config)
        obstacle = "Movies/August (2020)/Disc 2/AUDIO_TS"
        self.put(obstacle, "preserve")
        with self.assertRaisesRegex(ValueError, "verification"):
            execution.run("apply", self.config, fingerprint=proof["fingerprint"])
        self.assertEqual(self.files().keys(), before.keys() | {obstacle})
        self.assertEqual(execution.run("status", self.config)["state"], "empty")
        self.assertEqual((self.root / obstacle).read_text(), "preserve")
        # The newly scanned obstacle itself follows ordinary review rules.
        plan = self.preview()
        for p in before:
            self.assertEqual(plan["entries"][p]["target"] == p, "August" in p)
        self.assertFalse(any(p.startswith("Movies/August") for p in plan["create_dirs"]))

    def test_existing_obstacle_survives_apply_of_the_independent_groups(self):
        obstacle = "Movies/August (2020)/Disc 2/AUDIO_TS"
        self.put(obstacle, "preserve")
        baseline = pipeline.run("scan", self.config)
        self.config = replace(self.config, baseline_scan=baseline["scan_id"])
        self.family()
        before = self.files()
        plan = self.preview()
        self.assertFalse(any("August" in p for p in plan["create_dirs"]))
        for p in before:
            self.assertEqual(plan["entries"][p]["target"] == p, "August" in p)
        proof = execution.run("preflight", self.config)
        done = execution.run("apply", self.config, fingerprint=proof["fingerprint"])
        self.assertEqual(done["moved_files"], 12)
        self.assertEqual(
            {p: sig for p, sig in self.files().items() if "August" in p},
            {p: sig for p, sig in before.items() if "August" in p},
        )
        execution.run("rollback", self.config, run_id=done["run_id"])
        self.assertEqual(self.files(), before)
