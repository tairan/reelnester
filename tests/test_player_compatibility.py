"""Media paths, release-specific subtitles and untouched disc structures."""

import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from reelnester.companions import subtitle_sources
from reelnester.layout import archived_edition, edition
from reelnester.projection import project
from reelnester.resolve import Decision
from tests.player_acceptance import PROFILES, simulated_scan, stage
from tests.test_disc_planner import DEST, FILES, ROOT, disc, plan
from tests.test_naming import FEATURE, SPECIAL, compile_plan
from tests.test_planner import snapshot
from tests.test_resolve import MemoryStore, batch, feature, run
from tests.test_selection import probe


class PlayerTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs FFmpeg")
    def test_move_and_replay_all_presets_on_synthetic_clips(self):
        for naming in PROFILES:
            with self.subTest(naming=naming), TemporaryDirectory() as temp:
                library = stage(Path(temp), naming)
                self.assertEqual(len(list(library.rglob("*.mkv"))), 4)
                self.assertEqual(len(list(library.rglob("*.srt"))), 5)
                self.assertEqual(len(simulated_scan(library, naming)), 4)
                # The independent reader must notice a forced track on the wrong cut.
                side = next(library.rglob("*.fr.forced.srt"))
                side.rename(side.with_name(side.name.replace("Extended", "Theatrical")))
                with self.assertRaisesRegex(ValueError, "simulated recognition"):
                    simulated_scan(library, naming)

    def test_profiles_leave_bluray_and_adjacent_extras_together(self):
        extras = ("Extras/Scene.mkv", "Trailers/First.mp4")
        index = disc(ROOT, *(f"{ROOT}/{name}" for name in extras))
        for naming in PROFILES:
            with self.subTest(naming=naming):
                result, review = plan(index, naming=naming)
                self.assertFalse(review["items"])
                for name in FILES + extras:
                    row = result["entries"][f"{ROOT}/{name}"]
                    self.assertEqual(row["target"], f"{DEST}/{name}")
                again, _ = plan(project(index, result), naming=naming)
                self.assertEqual(again["stats"]["proposed_moves"], 0)
                self.assertFalse(again["create_dirs"])


class MovieSubtitles(unittest.TestCase):
    def test_verified_multilingual_titles_leave_only_the_actual_release_markers(self):
        media = dict(
            FEATURE, name="月上花园", original="Uncut Garden", aliases=["月上花园", "Uncut Garden"]
        )
        for spelling in (
            "月上花园.Uncut.Garden",
            "月上花园Uncut.Garden",
            "月上花园 (Uncut Garden)",
            "Uncut.Garden.月上花园",
            "Uncut.Garden月上花园",
        ):
            original = f"_Incoming/{spelling}.2020.mkv"
            cut = original[:-4] + ".Uncut.mkv"
            subtitle = cut[:-4] + ".en.srt"
            for naming in ("", *PROFILES):
                with self.subTest(spelling=spelling, naming=naming):
                    result = compile_plan(
                        snapshot(original, cut, subtitle),
                        naming,
                        {original: media, cut: media},
                        probes={original: probe(1280), cut: probe()},
                        best=True,
                    )
                    self.assertFalse(result["selections"])
                    for path, label in ((original, ""), (cut, "uncut")):
                        row = result["entries"][path]
                        self.assertEqual(row["status"], "move")
                        self.assertEqual(archived_edition(row["target"], naming), label)
                    self.assertEqual(result["entries"][subtitle]["related"], cut)

    def test_local_verified_alias_is_a_title_only_in_the_corresponding_source(self):
        aliases = {"Uncut Garden": dict(title="Blue Observatory", year="2020", source="box label")}
        work = feature("Blue Observatory")
        for suffix, expected in (("", ""), (".Uncut", "uncut")):
            source = f"_Incoming/Uncut.Garden.2020{suffix}.mkv"
            signals = batch(source, (95,))
            (decision,) = run(signals, MemoryStore([work]), aliases=aliases)
            self.assertEqual(decision.media["name"], work["name"])
            self.assertEqual(edition(source, decision.media), expected)
        plain = "_Incoming/Blue.Observatory.2020.Uncut.mkv"
        (decision,) = run(batch(plain, (95,)), MemoryStore([work]), aliases=aliases)
        self.assertEqual(edition(plain, decision.media), "uncut")

    def test_composed_and_decomposed_titles_preserve_source_paths_and_caption_ownership(self):
        movie = dict(FEATURE, name="月上花园", original="Uncut Café")
        alias = dict(FEATURE, source_titles=["Uncut Café"])
        episode = dict(SPECIAL, name="Night Ferry", episode_name="Uncut Café")
        for prefix, media in (("月上花园.", movie), ("", alias), ("Night.Ferry.S00E02.", episode)):
            for spelling in ("Café", "Cafe\u0301"):
                year = "" if media is episode else ".2020"
                stem = f"_Incoming/{prefix}Uncut.{spelling}{year}"
                plain, cut, sub = (stem + s for s in (".mkv", ".Uncut.mkv", ".Uncut.en.srt"))
                with self.subTest(stem=stem):
                    result = compile_plan(
                        snapshot(plain, cut, sub),
                        "jellyfin-v1",
                        {plain: media, cut: media},
                        probes={plain: probe(1280), cut: probe()},
                        best=True,
                    )
                    self.assertFalse(result["selections"])
                    for path in (plain, cut, sub):
                        self.assertEqual(result["entries"][path]["status"], "move")
                    self.assertEqual(result["entries"][sub]["related"], cut)

    def test_numbering_schemes_equally_protect_verified_episode_titles(self):
        media = dict(SPECIAL, name="Night Ferry", episode_name="月上花园", episode_en="Uncut Garden")
        for number in ("S01E01", "ABS01", "第一季01", "第1集", "Special.01"):
            for title in ("Uncut.Garden", "月上花园.Uncut.Garden"):
                stem = f"Night.Ferry.{number}.{title}"
                with self.subTest(stem=stem):
                    self.assertEqual(edition(stem + ".mkv", media), "")
                    self.assertEqual(edition(stem + ".Uncut.mkv", media), "uncut")

    def test_real_edition_after_a_year_is_not_an_alternative_title(self):
        media = dict(FEATURE, aliases=["Uncut", "Final Cut"])
        self.assertEqual(edition("Aurora.2020.Uncut.mkv", media), "uncut")
        self.assertEqual(edition("Aurora.2020.[Final.Cut].mkv", media), "final cut")

    def test_bare_edition_after_a_title_is_not_another_title(self):
        media = dict(FEATURE, name="Silent Wing", aliases=["Extended", "Uncut", "Final Cut"])
        for tag, label in (("Extended", "extended"), ("[Uncut]", "uncut"), ("Final.Cut", "final cut")):
            for year in ("", ".2020"):
                path = f"Silent.Wing.{tag}{year}.mkv"
                with self.subTest(path=path):
                    self.assertEqual(edition(path, media), label)
        self.assertEqual(edition("Extended.2020.mkv", media), "")

    def test_episode_edition_marker_is_not_a_series_or_episode_title(self):
        prefix = "_Incoming/Uncut.Garden.S00E02.Theatrical.Flower"
        media = dict(SPECIAL, name="Uncut Garden", episode_name="Theatrical Flower")
        stems = [prefix + "." + cut for cut in ("Theatrical", "Extended")]
        videos = {stem + ".mkv": media for stem in stems}
        index = snapshot(*videos, *(stem + ".en.srt" for stem in stems))
        for naming in ("", *PROFILES):
            with self.subTest(naming=naming):
                entries = compile_plan(index, naming, videos, best=True)["entries"]
                for stem in stems:
                    self.assertEqual(entries[stem + ".en.srt"].get("related"), stem + ".mkv")

    def test_title_cannot_send_an_original_to_duplicates_or_steal_the_cut_subtitle(self):
        media = dict(FEATURE, name="Uncut Garden")
        stem = "_Incoming/Uncut.Garden.2020"
        original, cut = stem + ".mkv", stem + ".Uncut.mkv"
        generic, specific = stem + ".en.srt", stem + ".Uncut.en.srt"
        for naming in ("", *PROFILES):
            with self.subTest(naming=naming):
                result = compile_plan(
                    snapshot(original, cut, generic, specific),
                    naming,
                    {original: media, cut: media},
                    probes={original: probe(1280), cut: probe()},
                    best=True,
                )
                self.assertFalse(result["selections"])
                entries = result["entries"]
                for source, label in ((original, ""), (cut, "uncut")):
                    row = entries[source]
                    self.assertEqual(row["status"], "move")
                    self.assertTrue(row["target"].startswith("Movies/"))
                    self.assertEqual(archived_edition(row["target"], naming), label)
                self.assertEqual(entries[specific]["related"], cut)
                self.assertEqual(entries[generic]["status"], "review")

    def test_exact_titles_are_masked_once_and_real_markers_survive(self):
        for title, source, label in (
            ("Uncut Garden", "Uncut.Garden.Extended.2020", "extended"),
            ("Final Cut", "Final.Cut.2020", ""),
            ("Theatrical Bird", "Theatrical.Bird.2020", ""),
            ("Uncut Shell", "Uncut.Shell", ""),
            ("Final Cut Carp", "Final.Cut.Carp", ""),
            ("Theatrical Branch", "Theatrical.Branch.Extended", "extended"),
            ("Final Cut", "[Group].Final.Cut.2020.[Final.Cut]", "final cut"),
            ("Star Light", "Star.Light.[Directors.Cut].2020", "director cut"),
            ("Green Leaf", "Green.Leaf.[Uncut]", "uncut"),
            ("院线版花园", "院线版花园.2020.加长版", "extended"),
        ):
            with self.subTest(title=title, source=source):
                media = dict(FEATURE, name="Test", original=title)
                self.assertEqual(edition(source + ".mkv", media), label)
                self.assertEqual(edition(source + ".mkv", dict(media, edition="Festival")), "festival")
        show = dict(SPECIAL, name="Final Cut", episode_name="Theatrical Flower")
        self.assertEqual(edition("Final.Cut.S00E02.Theatrical.Flower.Extended.mkv", show), "extended")

    def owners(self, first, second):
        movie = dict(
            kind="movie", id=902, name="Blue Observatory", year="2020", season=None, episode=None
        )
        left, right = f"in/{first}.mkv", f"in/{second}.mp4"
        sub = f"in/{first}.en.srt"
        rows = snapshot(left, right, sub)["rows"]
        decisions = dict.fromkeys((left, right), Decision("verified", movie))
        return subtitle_sources(rows, decisions=decisions)[sub]["owner"]

    def test_verified_release_labels_distinguish_competing_editions(self):
        for label in ("Theatrical", "院线版", "Final.Cut", "Uncut", "Director.Cut"):
            first = f"Blue.Observatory.2020.{label}"
            with self.subTest(label=label):
                self.assertEqual(self.owners(first, "Blue.Observatory.2020.Extended"), f"in/{first}.mkv")

    def test_title_or_shared_cut_does_not_distinguish_a_release(self):
        for first, second in (
            ("Blue.Observatory.2020", "Blue.Observatory.2020.Extended"),
            ("Blue.Observatory.2020.Theatrical", "Blue.Observatory.2020.院线版"),
            ("Blue.Observatory.2020.Theatrical", "Blue.Observatory.Theatrical"),
            ("Theatrical.2020", "Blue.Observatory.2020.Extended"),
        ):
            with self.subTest(first=first, second=second):
                self.assertFalse(self.owners(first, second))

    def test_localized_labels_for_the_same_cut_need_an_independent_version_marker(self):
        prefix = "Blue.Observatory.2020."
        for first, second in (
            ("Extended", "加长版"),
            ("加长版", "Extended"),
            ("导演剪辑版", "Directors.Cut"),
            ("终极剪辑版", "Final.Cut"),
        ):
            with self.subTest(first=first, second=second):
                self.assertFalse(self.owners(prefix + first, prefix + second))
                self.assertTrue(self.owners(prefix + first + ".1080p", prefix + second + ".720p"))
