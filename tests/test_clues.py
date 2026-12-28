"""Optional clues cannot modify the reviewed preview, the authorization or the underlying library."""

import errno
import os
import shutil
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import clue_candidates, clue_engines, clues, demo, execution, pipeline, subtitle_media
from reelnester.io import read, write, write_text
from tests.batch_acceptance import _cli

UNKNOWN = "_Incoming/Box/Leaf/Unknown.mkv"
SRT = "_Incoming/Box/Leaf/Unknown.en.srt"
KNOWN = "_Incoming/Night.Ferry.S01E01.mkv"
OTHER = "_Incoming/Night.Ferry.S01E01.en.srt"
WORK = dict(
    kind="movie", id=902, name="Blue Observatory", year=2020, source="Example", aliases=["蓝色天文台"]
)
SERIES = dict(kind="tv", id=901, name="Night Ferry", year=2019, source="Example")
HEADER = dict(
    status="ok",
    duration_ms=8000,
    tracks=[
        dict(index=2, codec="subrip"),
        dict(index=3, codec="hdmv_pgs_subtitle"),
    ],
)


def _sample(text):
    return dict(
        source="ocr",
        status="ok",
        engine={"name": "local"},
        sample_bytes=128,
        reason="ok",
        observations=[dict(at_ms=750, stream=0, text=text)],
    )


def _srt(text):
    return f"1\n00:00:00,100 --> 00:00:01,300\n{text}\n".encode()


class Matching(unittest.TestCase):
    def choose(self, text, *catalog):
        titles = clue_candidates.Titles(catalog or (WORK, SERIES))
        item = dict(sources=[titles.freeze(_sample(text))])
        return titles.evaluate(item)

    def test_fold_case_and_unicode_without_inside_word_matches(self):
        for title in ("Ｂｌｕｅ—Observatory", "蓝 色 天 文 台", "a blue_observatory."):
            with self.subTest(title=title):
                item = self.choose(title)
                self.assertEqual(item["status"], "unique")
                self.assertEqual(item["candidates"][0]["id"], 902)
        for text in (
            "blueobservatory",
            "blue observatoryland",
            "bright blueobservatories",
            "深蓝色天文台",
        ):
            self.assertEqual(self.choose(text)["status"], "none")
        self.assertIn("集号", self.choose("NIGHT FERRY S01E02")["reason"])

    def test_numeric_and_short_aliases_do_not_suffice(self):
        for text in ("三", "TV", "It", "007", "2020", "12345678"):
            item = self.choose(text, dict(WORK, aliases=[text]))
            self.assertEqual(item["status"], "none")
            self.assertIn("短词", item["reason"])

    def test_same_name_and_competing_aliases_remain_ambiguous(self):
        for other in (
            dict(SERIES, name=WORK["name"]),
            dict(WORK, id=903, year=1999),
            dict(SERIES, aliases=["blue observatory"]),
        ):
            item = self.choose("Blue Observatory 2020", WORK, other)
            self.assertEqual(item["status"], "ambiguous")
            self.assertEqual(len(item["candidates"]), 2)
        item = self.choose("Blue Observatory and Night Ferry")
        self.assertEqual(item["status"], "ambiguous")
        self.assertEqual(
            len(self.choose("Blue Observatory Blue Observatory")["candidates"][0]["matches"]), 1
        )


class Workflow(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.state = self.base / "state"
        self.settings = demo.prepare(self.state)
        self.root = Path(self.settings.root)
        self.config = self.base / "library.toml"
        write_text(self.config, 'state="state"\nroot="state/sample-media"\n')
        self.targets = self.base / "targets.json"
        self.request = dict(catalog=[WORK, SERIES], items=[dict(path=UNKNOWN, subtitle=SRT)])
        self.video = self.root / UNKNOWN
        self.subtitle = self.root / SRT
        self.video.write_bytes(b"movie")
        (self.root / KNOWN).write_bytes(b"previous episode")
        (self.root / OTHER).write_bytes(_srt("Night Ferry"))
        self.subtitle.write_bytes(_srt("Private line, a <i>Blue Observatory</i> presentation."))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network")))
        self.enterContext(
            patch("reelnester.providers.Store._credential", side_effect=AssertionError("secret"))
        )
        self.available = self.enterContext(patch.object(clue_engines, "available", return_value=True))
        self.header = self.enterContext(
            patch.object(subtitle_media, "inspect_video", return_value=(HEADER, {}))
        )
        self.ocr = self.enterContext(
            patch.object(clue_engines, "ocr", return_value=_sample("Night Ferry"))
        )
        self.speech = self.enterContext(
            patch.object(clue_engines, "speech", side_effect=AssertionError("ASR"))
        )
        self.revalidate = self.enterContext(patch.object(clue_engines, "revalidate", return_value=True))
        pipeline.run("all", self.settings)

    def generate(self, **kwargs):
        write(self.targets, self.request)
        return clues.command(self.settings, targets=self.targets, **kwargs)

    def with_ocr(self):
        self.request["items"][0].update(ocr=True)
        return self.generate(ocr_data=self.base / "traineddata", ocr_lang="eng")

    def test_directory_names_have_no_file_extension(self):
        for folder in ("Box.Part.2", "Box.Part.II", "Incomplete.Story"):
            self.assertFalse(clues._temporary(f"_Incoming/{folder}/Unknown.mkv"), folder)
        for folder in ("Box.part", "Box.tmp", "Box.download", "Box.partial.1080p"):
            self.assertTrue(clues._temporary(f"_Incoming/{folder}/Leaf/Unknown.mkv"), folder)

    def test_supplement_words_in_full_titles_are_not_automatically_excluded(self):
        for path in (
            "_Incoming/Extra.Time",
            "_Incoming/The.Bonus",
            "_Incoming/Bonus.Round",
            "_Incoming/Bonus.S01E01",
            "_Incoming/Bonus (2020)/Bonus.1080p",
            "_Incoming/Bonus (2020)/Bonus.1080p.WEB-DL",
            "_Incoming/Bonus (2020)/Bonus.2020.BluRay.DTS",
            "_Incoming/Bonus (2020)/Bonus(2020)[1080p WEB-DL]",
            "_Incoming/Bonus (2020)/Bonus[2020][1080p]",
            "_Incoming/Bonus（2020）/Bonus【2020】（1080p）",
            "_Incoming/Bonus.Round[1080p WEB-DL]",
            "_Incoming/Bonus计划",
            "_Incoming/Extra假期",
            "Movies/Extra/Extra.2021.1080p.WEB-DL",
            "TV Shows/Bonus/Season 01/Bonus.S01E01.2160p.H.265",
            "_Incoming/Bonus.Round.1080p.WEB-DL/Gamma",
            "_Incoming/Extra.Time.1080p/Delta",
            "_Incoming/Film [1080p Edition=Bonus]",
            "Movies/Bonus/Bonus",
            "Movies/Bonus/Bonus (2021)",
            "Movies/Extra/Extra.2021.1080p",
            "TV Shows/Bonus/Season 01/Bonus.S01E01",
        ):
            with self.subTest(path=path):
                self.assertFalse(clues._supplement(path + ".mkv"))

    def test_role_boundary_uses_whole_known_labels_before_han_text(self):
        for label in ("HDR10+", "HDR10", "国粤双语", "全12集", "AAC2.0", "TrueHD7.1", "H.264"):
            for unknown in ("花絮", "未知", "未标注"):
                suffix = label + unknown
                for path in (
                    f"Unknown/Unknown-花絮.{suffix}",
                    f"Bonus (2020)/Bonus.{suffix}",
                    f"Unknown/Extras.{suffix}/Leaf/Clip",
                ):
                    with self.subTest(path=path):
                        self.assertTrue(clues._supplement(f"_Incoming/{path}.mkv"))

    def test_audio_channel_labels_require_an_audio_codec(self):
        for tag in (
            "AAC.2.0",
            "AAC2.0",
            "AAC.5.1",
            "AC3.5.1",
            "DTS.5.1",
            "DTS-HD.MA",
            "DTS-HD.MA.5.1",
            "TrueHD7.1",
            "BluRay.x264.DTS-HD.MA.5.1",
        ):
            with self.subTest(tag=tag):
                self.assertFalse(clues._supplement(f"_Incoming/Bonus (2020)/Bonus.1080p.{tag}.mkv"))
                self.assertTrue(clues._supplement(f"_Incoming/Extras.1080p.{tag}/Film.mkv"))
        for tail in (
            "5.1",
            "WEB-DL.5.1",
            "x2655.1",
            "AAC.2.0.Extra",
            "DTS-HD.MA.Outtakes",
            "ReleaseTeam",
        ):
            with self.subTest(tail=tail):
                self.assertTrue(clues._supplement(f"_Incoming/Bonus (2020)/Bonus.1080p.{tail}.mkv"))

    def test_nested_and_loose_supplements_are_rejected_before_reading(self):
        files = [
            "Unknown/样片/D1",
            "Unknown/Extras/Leaf/E1",
            "Unknown/Extras.1080p/Leaf/E2",
            "Box/Extras.1080p.WEB-DL/Disc/Loose",
            "Box/Extras[1080p HDR]/Disc/Loose",
            "Box/样片.1080p.WEB-DL/Disc/Loose",
            "Box/花絮.2160p.BluRay/Disc/Loose",
            "Box/预告片.WEB-DL/Disc/Loose",
            "Box/Bonus.1080p.WEB-DL/Disc/Loose",
            "Bonus (2020)/Bonus.1080p.WEB-DL-花絮",
            "Bonus (2020)/Bonus.1080p.Bonus",
            "Bonus (2020)/Bonus.1080p.WEB-DL.Outtakes",
            "Bonus (2020)/Extras.1080p.WEB-DL/Bonus.1080p.WEB-DL",
            "Bonus (2020)/Bonus.2021.1080p.WEB-DL",
            "Bonus (2020)/Bonus.2020.1080p.WEB-DL.未标注",
            "Bonus (2020)/Bonus.S01E01.1080p.WEB-DL.未标注",
            "Bonus (2020)/Bonus.2020.ReleaseTeam",
            "Bonus (2020)/Bonus.S01E01.ReleaseTeam",
            "Bonus (2020)/Bonus[1080p].WEB-DL.Group",
            "Bonus (2020)/Bonus[1080p]-Unknown",
            "Bonus (2020)/Bonus[1080p WEB-DL].ReleaseTeam",
            "Bonus (2020)/Bonus[1080p].5.1",
            "Bonus (2020)/Bonus(1080p).Unknown",
            "Bonus (2020)/Bonus.1080p未标注",
            "Bonus (2020)/Bonus.H.264未标注",
            "Bonus (2020)/Bonus.1080p花絮",
            "Bonus (2020)/Bonus.HDR10+未标注",
            "Unknown/Unknown-featurette.HDR10+花絮",
            "Unknown/Extras.HDR10+未标注/Leaf/Clip",
            "Unknown/Extras.1080p未标注/Disc/Film",
            "Bonus (2020)/Bonus(2021).1080p",
            "Bonus (2020)/Bonus[2021].1080p",
            "Bonus (2020)/Bonus(2021)[1080p]",
            "Bonus (2020)/Bonus[2021][1080p]",
            "Bonus (2020)/Bonus [2021].1080p",
            "Bonus (2020)/Bonus(2021).Unmapped",
            "Bonus (2020)/Bonus.2020[1080p].Unknown",
            "Bonus（2020）/Bonus【2021】（1080p）",
            "Unknown/Unknown-花絮[1080p].Unknown",
            "Unknown/Unknown-花絮[1080p WEB-DL].Unknown",
            "Unknown/Unknown-featurette[1080p].Unknown",
            "Unknown/样片 [1080p HDR]/Leaf/D2",
            "Unknown/Sample/Leaf/F1",
            "Unknown/Unknown-featurette",
            "Unknown/Unknown.1080p-预告片",
            "Unknown/Unknown-花絮 [2160p DV]",
            "Unknown/Bonus/Leaf",
            "Unknown/Unknown.Bonus",
            "Extra.1080p",
            "Extras/Leaf/E1",
            "预告片/Unknown",
            "Bonus",
            "Unknown-featurette",
            "Unknown-Extra",
            "Unknown-花絮.1080p.WEB-DL",
            "B1.S01E01.Bonus",
        ]
        for name in files:
            p = self.root / "_Incoming" / f"{name}.mkv"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"video")
            p.with_suffix(".en.srt").write_bytes(_srt("Night Ferry"))
        pipeline.run("all", self.settings)
        for name in files:
            path = f"_Incoming/{name}"
            self.request["items"] = [dict(path=path + ".mkv", subtitle=path + ".en.srt")]
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "completed video"):
                self.generate()
        self.header.assert_not_called()
        self.assertFalse((self.state / "clues").exists())

    def test_temporary_markers_before_release_labels_never_reach_decoders(self):
        markers = ["tmp", "partial.HR-HDTV", "download.1080p", "part.1080p", "Part.2.1080p"]
        names = [str(Path(UNKNOWN).with_name(f"Unknown.{tag}.mkv")) for tag in markers]
        for path in names:
            (self.root / path).write_bytes(b"movie")
        pipeline.run("all", self.settings)
        for path in names[:-1]:
            self.request["items"] = [dict(path=path)]
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "completed video"):
                self.with_ocr()
        self.header.assert_not_called()
        self.request["items"] = [dict(path=names[-1])]
        self.with_ocr()
        self.ocr.assert_called_once()

    def test_no_inference_on_all_or_selected_text_only_and_offline_replay(self):
        proof = execution.run("preflight", self.settings)
        before = {p: p.read_bytes() for p in self.state.rglob("*") if p.is_file()}
        result = self.generate()
        item = result["items"][0]
        self.assertEqual((item["path"], item["status"]), (UNKNOWN, "unique"))
        self.assertEqual(
            item["candidates"][0]["matches"],
            [dict(phrase="blue observatory", source="subtitle", at_ms=100, stream=SRT)],
        )
        self.assertEqual(
            (self.generate()["id"], self.generate()["items"]), (result["id"], result["items"])
        )
        self.ocr.assert_not_called()
        self.speech.assert_not_called()
        self.revalidate.assert_not_called()
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        for key in ("report", "page", "observations"):
            data = (self.state / result[key]).read_text(encoding="utf-8")
            self.assertNotIn("Private line", data)
            self.assertNotIn(str(self.base), data)
        applied = execution.run("apply", self.settings, fingerprint=proof["fingerprint"])
        self.assertTrue(applied["ok"])
        self.assertTrue(execution.run("rollback", self.settings, run_id=applied["run_id"])["ok"])
        shutil.rmtree(self.root)
        (self.state / "catalog.sqlite").unlink()
        self.targets.unlink()
        write_text(self.config, 'state="state"\n')
        self.header.side_effect = AssertionError
        with patch.dict(os.environ, PATH=""):
            offline = _cli(self.config, "clues", "--replay", result["id"])
        self.assertEqual(offline["items"], result["items"])
        self.assertTrue(offline["replayed"])

    def test_multiple_sources_and_partial_failure(self):
        item = self.with_ocr()["items"][0]
        self.assertEqual(item["status"], "ambiguous")
        self.assertEqual({w["id"] for w in item["candidates"]}, {901, 902})
        self.ocr.return_value = dict(
            source="ocr",
            status="unavailable",
            engine={},
            observations=[],
            reason="missing",
            sample_bytes=0,
        )
        item = self.with_ocr()["items"][0]
        self.assertEqual(item["status"], "unavailable")
        self.assertEqual(len(item["candidates"]), 1)

    def test_explicit_stream_zero_and_wrong_index(self):
        self.header.return_value = (dict(HEADER, tracks=[dict(index=0, codec="subrip")]), {})
        with patch.object(subtitle_media, "read_stream", return_value=_srt("Night Ferry")) as stream:
            self.request["items"][0].update(subtitle=0)
            item = self.generate()["items"][0]
            stream.assert_called_once_with(self.video, 0)
            self.assertEqual(item["candidates"][0]["matches"][0]["stream"], "0")
            self.request["items"][0].update(subtitle=3)
            self.assertEqual(self.generate()["items"][0]["status"], "unavailable")
            self.assertEqual(stream.call_count, 1)
            self.header.assert_called_with(
                self.root, UNKNOWN, unittest.mock.ANY, native=True, read_cues=False
            )

    def test_shared_bilingual_markers_do_not_become_single_language_vetoes(self):
        cues = "".join(f"{i}\n00:00:0{i},000 --> 00:00:0{i},500\n蓝色天文台\n\n" for i in range(1, 7))
        self.request["items"] = []
        for i, (shared, tail) in enumerate(
            [
                ("chseng", "eng"),
                ("chteng", "en"),
                ("chsengyy", "en"),
                ("zh-Hant", "eng"),
                ("zh-Hans", "en.forced"),
                ("", "en"),
            ]
        ):
            stem = f"_Incoming/Case{i}" + ("." + shared if shared else "")
            path, side = stem + ".mkv", stem + "." + tail + ".srt"
            (self.root / path).write_bytes(b"movie")
            (self.root / side).write_text(cues, encoding="utf-8")
            self.request["items"].append(dict(path=path, subtitle=side))
        pipeline.run("all", self.settings)
        items = self.generate()["items"]
        self.assertEqual([x["status"] for x in items], ["unique"] * 5 + ["unavailable"])
        self.assertIn("语言冲突", items[-1]["sources"][0]["reason"])

    def test_unrelated_or_vetoed_subtitles_are_not_read(self):
        with patch.object(subtitle_media, "read_external", side_effect=AssertionError):
            self.request["items"][0].update(subtitle=OTHER)
            self.assertEqual(self.generate()["items"][0]["status"], "unavailable")
        self.request["items"][0].update(subtitle=SRT)
        self.header.return_value = (dict(HEADER, duration_ms=900, tracks=[], reason="mock probe"), {})
        self.settings = replace(self.settings, check_subtitles=True)
        pipeline.run("all", self.settings)
        self.assertTrue(read(self.state / "plan.json")["subtitles"]["external"][SRT]["block"])
        self.header.return_value = (HEADER, {})
        with patch.object(subtitle_media, "read_external", side_effect=AssertionError):
            self.assertEqual(self.generate()["items"][0]["status"], "unavailable")

    def test_does_not_invoke_an_optional_installer_for_missing_media_tools(self):
        self.available.return_value = False
        self.assertEqual(self.generate()["items"][0]["status"], "unavailable")
        self.header.assert_not_called()
        self.available.side_effect = lambda name: name == "ffprobe"
        self.request["items"][0].update(subtitle=2)
        with patch.object(subtitle_media, "read_stream", side_effect=AssertionError):
            self.assertEqual(self.generate()["items"][0]["status"], "unavailable")

    def test_unavailable_video_or_out_of_bounds_subtitles_cannot_support_identification(self):
        self.header.return_value = (dict(HEADER, duration_ms=900), {})
        self.assertEqual(self.generate()["items"][0]["status"], "unavailable")
        self.header.return_value = (dict(status="unavailable", reason="no tools", duration_ms=0), {})
        self.assertEqual(self.with_ocr()["items"][0]["status"], "unavailable")
        self.ocr.assert_not_called()

    def test_malformed_and_per_target_catalogs_rejected_before_any_capture(self):
        for change in (
            dict(items=[]),
            dict(catalog=[WORK, WORK]),
            dict(items=[dict(path=KNOWN, ocr=True)]),
            dict(catalog=[dict(WORK, id=True)]),
            dict(catalog=[dict(WORK, source="")]),
            dict(catalog=[dict(WORK, year=1)]),
            dict(catalog=[dict(WORK, aliases="not a list")]),
            dict(items=[dict(path=UNKNOWN, subtitle=False)]),
            dict(items=[dict(path=UNKNOWN)]),
            dict(items=[dict(path=UNKNOWN, speech="false")]),
            dict(items=self.request["items"] * 2),
            dict(items=[dict(path=UNKNOWN, subtitle="../outside.srt")]),
            dict(items=[dict(path=UNKNOWN, subtitle=SRT, work=WORK)]),
            dict(items=[dict(path=KNOWN, subtitle=SRT)]),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                write(self.targets, dict(self.request, **change))
                clues.command(self.settings, targets=self.targets)
        for text in ('{"catalog":[],"catalog":[],"items":[]}', "x" * (2 * 1024**2 + 1)):
            write_text(self.targets, text)
            with self.assertRaises(ValueError):
                clues.command(self.settings, targets=self.targets)
        self.header.assert_not_called()

    def test_explicit_ocr_configuration_and_local_only_boundary(self):
        write(self.targets, self.request)
        for st in (
            replace(self.settings, host="storage"),
            replace(self.settings, probe_root=self.base / "copy"),
        ):
            with self.assertRaises(ValueError):
                clues.command(st, targets=self.targets)
        with self.assertRaises(ValueError):
            self.generate(ocr_lang="eng")
        self.request["items"][0].update(ocr=True)
        for options in ({}, dict(ocr_data=self.base, ocr_lang="../eng")):
            with self.assertRaises(ValueError):
                self.generate(**options)
        self.ocr.assert_not_called()

    def test_changed_model_request_or_original_aborts_before_publication(self):
        self.revalidate.return_value = False
        with self.assertRaisesRegex(ValueError, "model"):
            self.with_ocr()
        self.revalidate.return_value = True
        self.ocr.side_effect = lambda *args: (
            write(self.targets, dict(self.request, catalog=[WORK])) or _sample("Blue Observatory")
        )
        with self.assertRaisesRegex(ValueError, "request changed"):
            self.with_ocr()

        def change(*args):
            st = self.video.stat()
            self.video.write_bytes(b"alter")
            os.utime(self.video, ns=(st.st_atime_ns, st.st_mtime_ns))
            return _sample("Blue Observatory")

        self.ocr.side_effect = change
        with self.assertRaises(ValueError):
            self.with_ocr()
        self.assertFalse(list((self.state / "clues").iterdir()))

    def test_concurrent_publication_requires_the_same_intact_report(self):
        def publish_first(stage, dest):
            shutil.copytree(stage, dest)
            raise OSError(errno.ENOTEMPTY, "already published")

        with patch.object(Path, "rename", publish_first):
            result = self.generate()
        self.assertEqual(result, self.generate())

    def test_modified_report_and_evidence_cannot_be_replayed_or_overwritten(self):
        result = self.generate()
        for key in ("page", "observations", "report"):
            p = self.state / result[key]
            before = p.read_bytes()
            p.write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                clues.command(self.settings, replay=result["id"])
            with self.assertRaises(ValueError):
                self.generate()
            self.assertEqual(p.read_bytes(), b"{}")
            p.write_bytes(before)
        with self.assertRaises(ValueError):
            clues.command(self.settings, replay="../plan.json")
