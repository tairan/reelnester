"""Synthetic siblings exercise attachment rules without local or remote resources."""

import unittest
from copy import deepcopy

from reelnester.companions import propose

SRC = "_Incoming/Example/Season 01/Show.S01E01"
DST = "TV Shows/Series (2019)/Season 01/Series (2019) - S01E01"
ROOT = "TV Shows/Series (2019)"


def record(change="new", **nfo):
    row = {"kind": "file", "change": change}
    if nfo:
        row["nfo"] = nfo
    return row


def video(dst=DST, status="move", kind="tv", ident=11, season=1, episode=1):
    return {
        "kind": "file",
        "status": status,
        "target": dst + ".mkv",
        "media": {"kind": kind, "id": ident, "season": season, "episode": episode},
    }


def fixture(*paths, src=SRC, dst=DST):
    rows = {src + ".mkv": record(), **{p: record() for p in paths}}
    return rows, {src + ".mkv": video(dst)}


class CompanionTests(unittest.TestCase):
    def translated_episode(self):
        rows, entries = fixture(SRC + ".nfo")
        rows[SRC + ".nfo"] = record(
            type="episodedetails",
            season=1,
            episode=1,
            title="曙光",
            stream={"width": "3840", "height": "1920", "codec": "hevc", "durationinseconds": "2630"},
        )
        entries[SRC + ".mkv"]["media"].update(
            episode_id=1001,
            episode_name="黎明",
            episode_en="First Light",
            stream={"width": 3840, "height": 1920, "codec": "hevc", "seconds": 2630},
        )
        return rows, entries

    def test_translated_episode_needs_exact_stream_and_names(self):
        rows, entries = self.translated_episode()
        nfo = SRC + ".nfo"
        for seconds in (2629, 2630, 2631):
            entries[SRC + ".mkv"]["media"]["stream"]["seconds"] = seconds
            before = deepcopy((rows, entries))
            result = propose(rows, entries)
            self.assertIn(nfo, result)
            self.assertEqual((rows, entries), before)
            self.assertEqual(result[nfo]["related"], SRC + ".mkv")
            self.assertEqual(result[nfo]["target"], DST + ".nfo")
            evidence = " ".join(result[nfo]["evidence"])
            for part in ("同名", "S01E01", "hevc", "3840", "1920", "2630", str(seconds), "标题"):
                self.assertIn(part, evidence)
        self.assertFalse(propose({**rows, SRC + ".mp4": record()}, entries))
        rows[nfo.replace("Show", "show")] = rows.pop(nfo)
        self.assertFalse(propose(rows, entries))

    def test_translated_episode_incomplete_and_conflicting_technical_data(self):
        for field, bad in (
            ("codec", "h264"),
            ("width", 1920),
            ("height", 1080),
            ("seconds", 2628),
            ("seconds", 2632),
            ("seconds", 0),
            ("seconds", 2630.5),
            ("height", True),
        ):
            with self.subTest(field=field, bad=bad):
                rows, entries = self.translated_episode()
                measured = entries[SRC + ".mkv"]["media"]["stream"]
                measured[field] = bad
                self.assertFalse(propose(rows, entries))
                del measured[field]
                self.assertFalse(propose(rows, entries))
        for field in ("codec", "width", "height", "durationinseconds"):
            rows, entries = self.translated_episode()
            embedded = rows[SRC + ".nfo"]["nfo"]["stream"]
            embedded[field] = "invalid"
            self.assertFalse(propose(rows, entries))
            del embedded[field]
            self.assertFalse(propose(rows, entries))

    def test_translation_fallback_never_overrides_conflicting_identity(self):
        for field, value in (
            ("tmdb", 999),
            ("tmdb", 1001),
            ("showtitle", "Different"),
            ("title", ""),
            ("season", 2),
            ("episode", 2),
            ("episode", None),
            ("type", "movie"),
            ("conflicts", {"episode": [1, 2]}),
            ("error", "invalid_xml"),
        ):
            with self.subTest(field=field):
                rows, entries = self.translated_episode()
                rows[SRC + ".nfo"]["nfo"][field] = value
                self.assertFalse(propose(rows, entries))
        for field in ("id", "episode_id", "episode", "season", "stream"):
            rows, entries = self.translated_episode()
            del entries[SRC + ".mkv"]["media"][field]
            self.assertFalse(propose(rows, entries))
        for field in ("season", "episode"):
            rows, entries = self.translated_episode()
            del rows[SRC + ".nfo"]["nfo"][field]
            self.assertFalse(propose(rows, entries))
            rows, entries = self.translated_episode()
            entries[SRC + ".mkv"]["media"][field] = True
            self.assertFalse(propose(rows, entries))

    def test_episode_external_ids_do_not_use_the_series_id(self):
        rows, entries = self.translated_episode()
        rows[SRC + ".nfo"]["nfo"].update(imdb="tt1234567", tvdb=42, year=2024)
        media = entries[SRC + ".mkv"]["media"]
        media.update(imdb="tt1111111", year="2020")
        self.assertIn(SRC + ".nfo", propose(rows, entries))
        for field, value in (
            ("episode_imdb", "tt7654321"),
            ("episode_tvdb", 94),
            ("episode_year", 2023),
        ):
            media[field] = value
            self.assertFalse(propose(rows, entries))
            del media[field]

    def test_exact_name_caption_language_and_art(self):
        names = {
            ".srt": ".srt",
            ".zh-Hans.forced.SRT": ".zh-Hans.forced.SRT",
            ".简体&英文.ass": ".简体&英文.ass",
            "-双语.ass": ".双语.ass",
            ".jpg": ".jpg",
            "-thumb.jpg": "-thumb.jpg",
            ".nfo": ".nfo",
        }
        rows, entries = fixture(*(SRC + k for k in names))
        rows[SRC + ".nfo"] = record(type="episodedetails", season=1, episode=1, tmdb=99999)
        entries[SRC + ".mkv"]["media"]["episode_id"] = 99999
        before = deepcopy((rows, entries))
        result = propose(rows, entries)
        self.assertEqual(before, (rows, entries))
        self.assertEqual(propose(dict(reversed(list(rows.items()))), entries), result)
        self.assertEqual(len(result), len(names))
        for ext, tail in names.items():
            item = result[SRC + ext]
            self.assertEqual(
                (item["kind"], item["status"], item["target"], item["related"]),
                ("file", "move", DST + tail, SRC + ".mkv"),
            )
            self.assertTrue(item["reason"] and item["evidence"])

    def test_language_already_embedded_in_video_name(self):
        src = SRC + ".chs&eng"
        rows, entries = fixture(src + ".ass", src=src)
        self.assertEqual(propose(rows, entries)[src + ".ass"]["target"], DST + ".chs&eng.ass")

    def test_unchanged_owner_without_media_and_new_sidecar(self):
        subtitle = DST + ".en.srt"
        rows, entries = fixture(subtitle, src=DST)
        rows[DST + ".mkv"]["change"] = "unchanged"
        entries[DST + ".mkv"].update(status="keep", media=None)
        item = propose(rows, entries)[subtitle]
        self.assertEqual((item["status"], item["target"]), ("keep", subtitle))
        rows[subtitle]["change"] = "unchanged"
        self.assertEqual(propose(rows, entries), {})

    def test_subtitle_subdirectory_and_unrelated_siblings(self):
        folder, base = SRC.rsplit("/", 1)
        sub = f"{folder}/Subs/{base}.eng.ass"
        rows, entries = fixture(
            sub,
            f"{folder}/Subs/02_eng.srt",
            SRC + ".other.srt",
            SRC + ".S01E03.srt",
            SRC + ".part2.jpg",
            SRC + ".txt",
            SRC + ".tmp.ass",
            "Other/" + base + ".srt",
            SRC + "-poster.png.old",
        )
        self.assertEqual(set(propose(rows, entries)), {sub})
        self.assertEqual(
            propose(rows, entries)[sub]["target"],
            ROOT + "/Season 01/Subs/Series (2019) - S01E01.eng.ass",
        )

    def test_ambiguous_owners_and_review(self):
        sub = SRC + ".en.srt"
        for sibling in (SRC + ".mp4", SRC + ".en.mkv"):
            rows, entries = fixture(sub, sibling)
            self.assertFalse(propose(rows, entries))
        rows, entries = fixture(sub)
        entries[SRC + ".mkv"]["status"] = "review"
        self.assertFalse(propose(rows, entries))
        self.assertFalse(propose(rows, {}))

    def test_codec_variant_has_one_narrow_exception(self):
        base = SRC + ".1080p.WEB-DL.H.264"
        src = base + ".1-Group"
        sub = base + "-Group.简体&英文.srt"
        rows, entries = fixture(
            sub,
            base + "-Other.en.srt",
            base + "-Group.nfo",
            base + "-Group.jpg",
            base.replace("1080p", "720p") + "-Group.srt",
            sub.replace("S01E01", "S01E02"),
            sub.replace("Show", "Different"),
            src=src,
        )
        result = propose(rows, entries)
        self.assertEqual(set(result), {sub})
        self.assertIn("H.264", result[sub]["evidence"][0])
        self.assertEqual(result[sub]["target"], DST + ".简体&英文.srt")
        for other in (
            base + "-Group.mkv",
            base + ".1-Other.mkv",
            base.replace("1080p", "720p") + "-Group.mp4",
        ):
            # Isolate the contested subtitle. An unrelated 720p edition may
            # legitimately own its own exact-stem artwork and subtitle.
            siblings = {src + ".mkv": record(), other: record(), sub: record()}
            self.assertFalse(propose(siblings, {**entries, other: video(DST + " [HD]")}))
            self.assertNotIn(
                sub, propose({**rows, other: record()}, {**entries, other: video(DST + " [HD]")})
            )
        for malformed in (
            src.replace("S01E01", "S1E1"),
            src.replace(".1-Group", ".2-Group"),
            src.replace("S01E01", "S01E01E02"),
            src.replace("H.264", "H.265"),
        ):
            self.assertFalse(
                propose(
                    *fixture(
                        malformed.replace(".1-Group", "-Group").replace(".2-Group", "-Group") + ".srt",
                        src=malformed,
                    )
                )
            )

    def test_system_disc_and_protected(self):
        for src in (
            "Books/Show",
            "X-Art/Show",
            "_Review/Incomplete/Show",
            "_Incoming/.hidden/S",
            "_Incoming/@eaDir/S",
            "Film/BDMV/STREAM/00000",
        ):
            rows, entries = fixture(src + ".srt", src=src)
            self.assertFalse(propose(rows, entries))
        rows, entries = fixture(SRC + ".ass")
        rows[SRC + ".ass"]["change"] = "system"
        self.assertFalse(propose(rows, entries))
        rows, entries = fixture("Film/poster.jpg", src="Film/Movie")
        rows["Film/BDMV"] = {"kind": "dir", "change": "new"}
        self.assertFalse(propose(rows, entries))

    def test_never_overwrite_or_choose_between_destinations(self):
        rows, entries = fixture(SRC + ".en.srt", DST + ".EN.SRT")
        self.assertFalse(propose(rows, entries))
        self.assertFalse(propose(*fixture(SRC + ".en.srt", SRC + "-en.srt")))
        self.assertFalse(propose(*fixture(SRC + ".en.srt", dst=ROOT + "/Season 01/" + "字" * 84)))

    def test_subtitle_parent_occupied_or_has_own_videos(self):
        path = "_Incoming/Example/Season 01/Subs/Show.S01E01.srt"
        rows, entries = fixture(path, ROOT + "/Season 01/Subs")
        self.assertFalse(propose(rows, entries))
        rows, entries = fixture(path, path.removesuffix(".srt") + ".mkv")
        self.assertFalse(propose(rows, entries))

    def test_group_art_with_conflicting_work_id_stays_unresolved(self):
        poster = "_Incoming/Example/poster.jpg"
        rows, entries = fixture(poster)
        rows["_Incoming/Example/tvshow.nfo"] = record(type="tvshow", tmdb=13)
        self.assertFalse(propose(rows, entries))

    def test_episode_metadata_conflicts(self):
        nfo = SRC + ".nfo"
        rows, entries = fixture(nfo)
        for meta in (
            {"type": "episodedetails", "episode": 2},
            {"type": "episodedetails", "season": 2},
            {"type": "movie"},
            {"error": "invalid_xml"},
            {"conflicts": {"episode": [1, 2]}},
        ):
            rows[nfo] = record(**meta)
            self.assertFalse(propose(rows, entries))

    def test_episode_nfo_casefold_is_not_identity_evidence(self):
        src = "_Incoming/Aurora.S01E01"
        nfo = "_Incoming/aurora.S01E01.nfo"
        rows, entries = fixture(nfo, src=src)
        media = entries[src + ".mkv"]["media"]
        media.update(
            name="Aurora",
            original="Aurora Borealis",
            aliases=["极光"],
            episode_id=1001,
            episode_name="黎明",
            episode_en="First Light",
        )
        for fields in (
            {"tmdb": 999},
            {"tmdb": 11},
            {"showtitle": "Different"},
            {"tmdb": 1001, "showtitle": "Different"},
            {"title": "Aurora"},
            {"title": "Unknown"},
            {},
            {"tmdb": 999, "showtitle": "Aurora"},
        ):
            with self.subTest(fields=fields):
                rows[nfo] = record(type="episodedetails", season=1, episode=1, **fields)
                self.assertNotIn(nfo, propose(rows, entries))
        for fields in (
            {"tmdb": 1001},
            {"showtitle": "极光"},
            {"showtitle": "AURORA BOREALIS"},
            {"title": "黎明"},
            {"originaltitle": "First-Light"},
        ):
            with self.subTest(fields=fields):
                rows[nfo] = record(type="episodedetails", season=1, episode=1, **fields)
                self.assertEqual(propose(rows, entries)[nfo]["related"], src + ".mkv")

    def test_work_nfo_requires_identity_or_a_confirmed_title(self):
        for kind, stem in (("movie", "movie"), ("tv", "tvshow")):
            folder = "_Incoming/Bundle/"
            src = folder + ("Aurora.2020" if kind == "movie" else "Aurora.S01E01")
            nfo = folder + stem + ".nfo"
            rows, entries = fixture(nfo, src=src, dst="Movies/Aurora/Aurora" if kind == "movie" else DST)
            media = entries[src + ".mkv"]["media"]
            media.update(
                kind=kind, name="Aurora", original="Aurora Borealis", aliases=["极光"], year="2020"
            )
            for fields in (
                {"title": "Different", "year": 2020},
                {"tmdb": 11, "title": "Different"},
                {"tmdb": 99, "title": "Aurora"},
                {"title": "Aurora", "year": 2004},
                {},
            ):
                with self.subTest(kind=kind, fields=fields):
                    rows[nfo] = record(type=stem, **fields)
                    self.assertNotIn(nfo, propose(rows, entries))
            for fields in (
                {"title": "极光", "year": 2020},
                {"originaltitle": "Aurora-Borealis"},
                {"tmdb": 11},
            ):
                with self.subTest(kind=kind, fields=fields):
                    rows[nfo] = record(type=stem, **fields)
                    self.assertIn(nfo, propose(rows, entries))

    def test_exact_movie_nfo_cannot_override_known_work(self):
        src = "_Incoming/Aurora"
        nfo = src + ".nfo"
        rows, entries = fixture(nfo, src=src, dst="Movies/Aurora/Aurora")
        entries[src + ".mkv"]["media"] = {"id": 11, "kind": "movie", "name": "Aurora", "year": "2020"}
        for fields in ({"title": "Different"}, {"tmdb": 12}, {"year": 2020}):
            rows[nfo] = record(type="movie", **fields)
            self.assertFalse(propose(rows, entries))
        rows[nfo] = record(type="movie", title="Aurora", year=2020)
        self.assertIn(nfo, propose(rows, entries))

    def test_unknown_owner_cannot_confirm_new_nfo(self):
        nfo = DST + ".nfo"
        rows, entries = fixture(nfo, src=DST)
        entries[DST + ".mkv"].update(status="keep", media=None)
        rows[nfo] = record(type="episodedetails", tmdb=1001, season=1, episode=1)
        self.assertFalse(propose(rows, entries))

    def test_full_plan_and_video_only_input_are_equivalent(self):
        sub = SRC + ".zh.srt"
        rows, entries = fixture(sub)
        full = deepcopy(entries)
        for p in ("TV Shows", ROOT, ROOT + "/Season 01"):
            rows[p] = {"kind": "dir", "change": "unchanged"}
            full[p] = {"kind": "dir", "target": p, "status": "keep"}
        full[sub] = {
            "kind": "file",
            "target": DST + ".zh.srt",
            "status": "move",
            "related": SRC + ".mkv",
        }
        result = propose(rows, entries)
        self.assertIn(sub, result)
        self.assertEqual(result, propose(rows, full))

    def test_show_season_and_numbered_art(self):
        base = "_Incoming/Example/"
        rows, entries = fixture(
            base + "poster.jpg",
            base + "season02-thumb.jpg",
            base + "season03.jpg",
            base + "Season 01/fanart.jpg",
            base + "Season 01/season.nfo",
            base + "season.nfo",
            base + "tvshow.nfo",
        )
        src2 = SRC.replace("01", "02") + ".mkv"
        rows[src2] = record()
        entries[src2] = video(
            DST.replace("Season 01", "Season 02").replace("S01E01", "S02E02"), season=2, episode=2
        )
        rows[base + "tvshow.nfo"] = record(type="tvshow", tmdb=11)
        rows[base + "season.nfo"] = record(type="season", title="季 2", tmdb=100)
        rows[base + "Season 01/season.nfo"] = record(type="season", season=1)
        result = propose(rows, entries)
        self.assertEqual(
            {p[len(base) :]: v["target"][len(ROOT) + 1 :] for p, v in result.items()},
            {
                "poster.jpg": "poster.jpg",
                "season02-thumb.jpg": "season02-thumb.jpg",
                "Season 01/fanart.jpg": "Season 01/fanart.jpg",
                "season.nfo": "Season 02/season.nfo",
                "Season 01/season.nfo": "Season 01/season.nfo",
                "tvshow.nfo": "tvshow.nfo",
            },
        )
        self.assertTrue(all(v["related"] is None for v in result.values()))

    def test_mixed_or_unconfirmed_work(self):
        generic = "_Incoming/Example/poster.jpg"
        for extra, entry in (
            (SRC + "b.mkv", video(ident=22)),
            (SRC + "b.mkv", video(status="review")),
            (SRC + "b.mkv", video(DST.replace("Series", "Other"))),
            ("_Incoming/Example/Spinoff/S01E01.mkv", video()),
        ):
            rows, entries = fixture(generic, extra)
            entries[extra] = entry
            self.assertFalse(propose(rows, entries))
        for meta in ({"type": "tvshow", "tmdb": 222}, {"type": "movie"}, {"error": "invalid_xml"}):
            nfo = "_Incoming/Example/tvshow.nfo"
            rows, entries = fixture(nfo)
            rows[nfo] = record(**meta)
            self.assertFalse(propose(rows, entries))

    def test_movie_nfo_and_poster(self):
        src = "Incoming/Film"
        dst = "Movies/Film (2025)"
        rows, entries = fixture(
            src + "/movie.nfo", src + "/poster.jpg", src=src + "/Film", dst=dst + "/Feature"
        )
        entries[src + "/Film.mkv"]["media"] = {"kind": "movie", "id": 47}
        rows[src + "/movie.nfo"] = record(type="movie", tmdb=47)
        self.assertEqual(
            {v["target"] for v in propose(rows, entries).values()},
            {dst + "/movie.nfo", dst + "/poster.jpg"},
        )

    def test_season_showtitle_and_movie_imdb_mismatch(self):
        season = SRC.rsplit("/", 1)[0] + "/season.nfo"
        rows, entries = fixture(season)
        rows[season] = record(type="season", season=1, showtitle="Other")
        entries[SRC + ".mkv"]["media"]["name"] = "Series"
        self.assertNotIn(season, propose(rows, entries))
        stem = "_Incoming/Aurora.2020"
        nfo = stem.lower().replace("_incoming", "_Incoming") + ".nfo"
        rows, entries = fixture(nfo, src=stem, dst="Movies/Aurora (2020)/Aurora (2020)")
        rows[nfo] = record(type="movie", title="Aurora", year=2020, imdb="tt0000002")
        entries[stem + ".mkv"]["media"] = dict(
            kind="movie", name="Aurora", year="2020", imdb="tt0000001", id=1
        )
        self.assertNotIn(nfo, propose(rows, entries))
