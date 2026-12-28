"""Episode order and source attribution from synthetic paths and local NFO excerpts."""

import unittest

from reelnester.research import active_corrections
from reelnester.signals import extract

ROOT = "_Incoming/星帆.Starsail"
TABLE = dict(
    folder=ROOT,
    order="dvd",
    id=71,
    source="发行版顺序表",
    episodes=[{"from": "S01E02", "season": 1, "episode": 4, "episode_id": 704}],
)


def signal(path, metadata=None, **options):
    rows = {p: dict(kind="file", nfo=info) for p, info in (metadata or {}).items()}
    rows[path] = dict(kind="file", change="new")
    return extract(rows, {}, **options)[path]


class OrderSignals(unittest.TestCase):
    def assert_blocked(self, sig):
        self.assertTrue(sig.blocked, sig)
        self.assertEqual(active_corrections({sig.path: sig}, {sig.path: dict(id=71)}), {})

    def test_incomplete_and_padded_ranges_cannot_be_treated_as_single_episodes(self):
        for tail in (" and 03", "-0003", "-E0003", "E", "-E", " + E"):
            with self.subTest(tail=tail):
                sig = signal(f"_Incoming/Night.Ferry.S01E02{tail}.mkv")
                self.assert_blocked(sig)
                self.assertIn("合并集号", sig.flags)
        for tail in ("-720p", "-1080p", "-H.264", ".English", " and Eternity", "-Extended"):
            with self.subTest(tail=tail):
                sig = signal(f"_Incoming/Night.Ferry.S01E02{tail}.mkv")
                self.assertEqual((sig.season, sig.episode), (1, 2))
                self.assertFalse(sig.conflicts)

    def test_special_agent_is_a_series_title(self):
        for filename in ("S01E01", "Special.Agent.E01"):
            with self.subTest(filename=filename):
                sig = signal(f"_Incoming/Special Agent/Season 01/{filename}.mkv")
                self.assertEqual((sig.titles, sig.season, sig.episode), (("Special Agent",), 1, 1))
                self.assertFalse(sig.flags)

    def test_dvd_tag_requires_a_series_and_cannot_change_a_title_or_encoding(self):
        for suffix in (".DVD", "[DVD]", ".(dvd)", ".DVD.1080p", ".【DVD】"):
            with self.subTest(suffix=suffix):
                path = f"{ROOT}/Season 01/Starsail.S01E02{suffix}.mkv"
                sig = signal(path)
                self.assertEqual((sig.order, sig.season, sig.episode), ("dvd", 1, 2))
                self.assertFalse(sig.flags)
                self.assert_blocked(signal(path, orders=[dict(TABLE, order="aired")]))
        for suffix in ("DVDRip", "DVDScr", "DVD-Rip", "DVD.Scr"):
            with self.subTest(suffix=suffix):
                self.assertEqual(signal(f"{ROOT}/Starsail.S01E02.{suffix}.mkv").order, "")
        sig = signal("_Incoming/The.DVD.Club.S01E02.mkv")
        self.assertEqual((sig.titles, sig.order), (("The DVD Club",), ""))
        self.assertEqual(signal("_Incoming/Film.2020.DVD.mkv").order, "")
        self.assertEqual(signal("_Incoming/Film [DVD]/Film.2020.mkv").order, "")
        sig = signal("_Incoming/DVD/Season 01/02.mkv")
        self.assertEqual((sig.folder, sig.order, sig.titles), ("_Incoming/DVD", "", ("DVD",)))

    def test_dvd_directories_preserve_the_series_nfo_scope(self):
        for root, tail in (
            (ROOT, "DVD/Season 01/02"),
            (ROOT, "Season 01/DVD/02"),
            (ROOT, "[DVD]/Season 01/02"),
            (ROOT, "Season 01 [DVD]/02"),
            (ROOT + " [DVD]", "Season 01/02"),
            (ROOT + " (DVD)", "Starsail.S01E02"),
        ):
            with self.subTest(root=root, tail=tail):
                sig = signal(f"{root}/{tail}.mkv", {root + "/tvshow.nfo": dict(type="tvshow", tmdb=71)})
                self.assertEqual((sig.folder, sig.order, sig.season, sig.episode), (root, "dvd", 1, 2))
                self.assertEqual(sig.nfo_id, 71)
                self.assertFalse(sig.conflicts)

    def test_release_order_is_not_a_title_or_a_dvd_encoding_tag(self):
        for order, marker in (
            ("dvd", "DVDOrder"),
            ("dvd", "DVD.Order"),
            ("dvd", "DVD顺序"),
            ("aired", "Aired Order"),
            ("aired", "首播顺序"),
            ("", "DVDRip"),
            ("", "DVDScr"),
        ):
            with self.subTest(marker=marker):
                sig = signal(f"{ROOT}/星帆.Starsail.{marker}.S01E02.mkv")
                self.assertEqual(sig.order, order)
                self.assertEqual(sig.titles, ("星帆", "Starsail"))
                self.assertEqual((sig.season, sig.episode), (1, 2))
                self.assertFalse(sig.conflicts)

    def test_adjacent_chinese_and_english_titles_survive_order_markers(self):
        for stem in ("Starsail星帆", "星帆Starsail"):
            with self.subTest(stem=stem):
                sig = signal(f"_Incoming/{stem}.DVDOrder.S01E02.mkv")
                self.assertEqual(set(sig.titles), {"星帆", "Starsail"})

    def test_order_attached_to_the_series_or_in_a_separate_folder(self):
        for root, tail in (
            (ROOT + ".DVD.Order", "Season 01/E02.mkv"),
            (ROOT, "DVD Order/Season 01/02.mkv"),
            (ROOT, "Season 01/DVD顺序/02.mkv"),
            (ROOT, "Season 01 [DVD Order]/02.mkv"),
        ):
            with self.subTest(root=root, tail=tail):
                sig = signal(f"{root}/{tail}", {root + "/tvshow.nfo": dict(type="tvshow", tvdb=17)})
                self.assertEqual((sig.folder, sig.order, sig.season, sig.episode), (root, "dvd", 1, 2))
                self.assertEqual(sig.titles, ("星帆", "Starsail"))
                self.assertEqual(sig.nfo_tvdb, 17)
                self.assertFalse(sig.conflicts)

    def test_absolute_numbers_are_not_seasons_years_or_search_terms(self):
        for token, number in (
            ("ABS0123", 123),
            ("Absolute.123", 123),
            ("绝对集号2001", 2001),
            ("绝对集号：123", 123),
        ):
            with self.subTest(token=token):
                sig = signal(f"{ROOT}/星帆.Starsail.{token}.mkv")
                self.assertEqual((sig.order, sig.season, sig.episode), ("absolute", None, number))
                self.assertEqual(sig.titles, ("星帆", "Starsail"))
                self.assertEqual(sig.year, "")
                self.assertEqual(sig.kind, "tv")
                self.assertFalse(sig.conflicts)
        sig = signal(f"{ROOT}/Absolute Order/0123.mkv")
        self.assertEqual((sig.folder, sig.order, sig.season, sig.episode), (ROOT, "absolute", None, 123))

    def test_conflicting_orders_or_numbers_are_never_correctable(self):
        for tail in (
            "DVD.Order/Starsail.Aired.Order.S01E02",
            "Starsail.DVDOrder.ABS0123",
            "Starsail.ABS0123.DVD",
            "DVD/Starsail.ABS0123",
            "Starsail.ABS0123.S01E02",
            "Starsail.S01E02.Absolute.123",
            "Starsail.S01E02ABS0123",
            "Starsail.ABS0123.E0124",
            "Season 01/01-02",
            "Season 01/Starsail.ABS0123",
            "Starsail.ABS0123-0124",
            "Starsail.ABS0123.ABS0124",
            "Starsail.ABS0000",
        ):
            with self.subTest(tail=tail):
                self.assert_blocked(signal(f"{ROOT}/{tail}.mkv"))

    def test_absolute_does_not_hide_sample_or_trailer_markers(self):
        for marker in ("sample", "trailer", "extras"):
            with self.subTest(marker=marker):
                sig = signal(f"{ROOT}/Starsail.ABS0123.{marker}.mkv")
                self.assert_blocked(sig)
                self.assertIn("样片或花絮", sig.flags)

    def test_stacked_season_directories_cannot_hide_the_outermost_season(self):
        sig = signal(f"{ROOT}/Season 01/Season 02/Season 02/Starsail.S02E03.mkv")
        self.assert_blocked(sig)
        self.assertIn("Season 01", " ".join(sig.provenance))
        same = signal(f"{ROOT}/Season 02/S02/Starsail.S02E03.mkv")
        self.assertEqual((same.folder, same.season), (ROOT, 2))
        self.assertFalse(same.conflicts)

    def test_serialization_cannot_reorder_nfo_conflict_evidence(self):
        path = ROOT + "/Starsail.S01E02"
        conflicts = {"tvdb": ["11", "12"], "episode": ["02", "03"]}
        results = []
        for values in (conflicts, dict(reversed(conflicts.items()))):
            ep = dict(type="episodedetails", conflicts=values)
            sig = signal(path + ".mkv", {path + ".nfo": ep})
            self.assert_blocked(sig)
            results.append(sig.provenance)
        self.assertEqual(*results)

    def test_combined_episodes_retain_the_full_range_as_local_evidence(self):
        for code in ("S01E02-E04", "S01E02E03", "第1季第2至4集", "ABS0123-0124", "ABS0123+E124"):
            with self.subTest(code=code):
                sig = signal(f"{ROOT}/Starsail.{code}.mkv")
                self.assert_blocked(sig)
                self.assertIn("合并集号", sig.flags)
                self.assertIn(code, " ".join(sig.provenance))

    def test_specials_need_a_positive_episode(self):
        for tail in (
            "Starsail.S00E02",
            "特别篇/02",
            "Starsail.特别篇.第2集",
            "Starsail.特别篇.02",
            "Starsail.Specials/02",
        ):
            with self.subTest(tail=tail):
                sig = signal(f"{ROOT}/{tail}.mkv")
                self.assertEqual((sig.season, sig.episode), (0, 2))
                self.assertFalse(sig.conflicts)
        for tail in (
            "Starsail.特别篇",
            "Specials/Behind the Scenes",
            "Starsail.S00E00",
            "Starsail.S00",
            "星帆.特别篇/花絮",
        ):
            with self.subTest(tail=tail):
                self.assert_blocked(signal(f"{ROOT}/{tail}.mkv"))

    def test_a_configured_order_never_uses_the_destination_as_the_source(self):
        target = dict(type="episodedetails", season=1, episode=4, tmdb=704)
        stem = ROOT + "/Season 01/Starsail.S01E02"
        sig = signal(stem + ".mkv", {stem + ".nfo": target}, orders=[TABLE])
        self.assertEqual((sig.order, sig.season, sig.episode), ("dvd", 1, 2))
        self.assertEqual(sig.ep_nfo, target)
        self.assertFalse(sig.conflicts)
        self.assert_blocked(signal(ROOT + "/Starsail.Aired.Order.S01E02.mkv", orders=[TABLE]))
        self.assertEqual(signal(ROOT + " II/Starsail.S01E02.mkv", orders=[TABLE]).order, "")
        stem = ROOT + "/Unnumbered"
        missing = signal(stem + ".mkv", {stem + ".nfo": target}, orders=[TABLE])
        self.assertIsNone(missing.episode)
        self.assert_blocked(missing)

    def test_each_scoped_nfo_contributes_its_own_title_alternatives_even_with_an_id(self):
        for group in ("movie", "tvshow"):
            with self.subTest(group=group):
                path = ROOT + ("/Starsail" if group == "movie" else "/Starsail.S01E02")
                general = dict(type=group, tmdb=71, title="晨星", originaltitle="First Light")
                if group == "movie":
                    leaf = dict(type="movie", tmdb=71, title="海港")
                else:
                    leaf = dict(type="episodedetails", tmdb=72, title="启航", showtitle="海港")
                sig = signal(path + ".mkv", {ROOT + "/" + group + ".nfo": general, path + ".nfo": leaf})
                self.assertEqual(set(sig.nfo_titles), {("海港",), ("First Light", "晨星")})
                self.assertTrue({"海港", "晨星", "First Light"} <= set(sig.titles))
                self.assertNotIn("启航", sig.titles)

    def test_nfo_ids_are_scoped_by_work_and_episode_with_local_source_evidence(self):
        stem = ROOT + "/Season 01/Starsail.S01E02"
        show = dict(
            type="tvshow", tmdb=71, tvdb=81, imdb="tt209", title="星帆", originaltitle="Starsail"
        )
        ep = dict(type="episodedetails", tmdb=72, tvdb=82, season=1, episode=2, title="启航")
        metadata = {ROOT + "/tvshow.nfo": show, stem + ".nfo": ep}
        sig = signal(stem + ".mkv", metadata)
        self.assertEqual((sig.nfo_id, sig.nfo_tvdb), (71, 81))
        self.assertEqual(sig.ep_nfo, ep)
        self.assertFalse(sig.conflicts)
        proof = " ".join(sig.provenance)
        for part in (
            "文件名",
            "目录",
            "Season 01",
            "作品 NFO",
            "分集 NFO",
            "星帆",
            "Starsail",
            "启航",
            "TMDB",
            "TVDB",
            "tt209",
            "71",
            "72",
            "81",
            "82",
        ):
            self.assertIn(part, proof)
        self.assertNotIn("_Incoming/", proof)
        self.assertEqual(sig.titles, ("Starsail", "星帆"))
        self.assertNotIn("启航", sig.titles)
        other = ROOT + "/Starsail.S01E02"
        metadata[other + ".nfo"] = dict(show, tvdb=91)
        self.assert_blocked(signal(other + ".mkv", metadata))

    def test_ordinary_and_absolute_ranges_share_the_same_stop_rule(self):
        for start in ("S01E02", "ABS0123"):
            for suffix in (
                " to 03",
                "_to_03",
                " THROUGH 03",
                " and 0124",
                " thru 124",
                "-E",
                "-E0003",
                "-1234",
                " and 12345",
            ):
                with self.subTest(start=start, suffix=suffix):
                    sig = signal(f"{ROOT}/Starsail.{start}{suffix}.mkv")
                    self.assert_blocked(sig)
                    self.assertIn("合并集号", sig.flags)
            for suffix in ("-1080p", "-720p", "-2160p", "-1080i", "-10bit", "-4K", "-To Be Continued"):
                with self.subTest(start=start, suffix=suffix):
                    sig = signal(f"{ROOT}/Starsail.{start}{suffix}.mkv")
                    self.assertFalse(sig.blocked, sig)

    def test_combined_source_numbers_cannot_nominate_a_single_episode(self):
        for first in ("S01E01", "ABS0012", "第1季第1集"):
            for separator in (".", " ", "_", ""):
                for join in (
                    "和",
                    "及",
                    "与",
                    "與",
                    "and",
                    "to",
                    "through",
                    "&",
                    "-",
                    "～",
                    "~",
                    "至",
                    "到",
                    "+",
                    "、",
                ):
                    for tail in ("02", "第02集", "E02", "0002"):
                        token = separator.join((first, join, tail))
                        sig = signal(f"{ROOT}/Starsail.{token}.mkv")
                        self.assertIn("合并集号", sig.flags, token)
                        self.assertTrue(sig.blocked, token)

    def test_special_suffix_and_second_episode_must_not_be_silently_ignored(self):
        for token in (
            "S01E01.Special.02",
            "S01E01.特别篇02",
            "S01E01.特别篇",
            "S00E01.Special.02",
            "S01E01-S01E0002",
            "S01E01.第0002集",
            "S01E01.1x02",
        ):
            with self.subTest(token=token):
                self.assert_blocked(signal(f"{ROOT}/Starsail.{token}.mkv"))
        for token in ("S00E01.Special.01", "S01E01.1920x1080", "S01E01.3840x2160"):
            self.assertFalse(signal(f"{ROOT}/Starsail.{token}.mkv").blocked)

    def test_bracketed_dvd_tag_is_checked_on_either_side_of_the_episode(self):
        for stem in (
            "[DVD].Starsail.S01E01",
            "Starsail.[DVD].S01E01",
            "(DVD).Starsail.S01E01",
            "Starsail.【DVD】.第1季第1集",
        ):
            with self.subTest(stem=stem):
                sig = signal(f"{ROOT}/{stem}.mkv")
                self.assertEqual(sig.order, "dvd")
                self.assertEqual(sig.file_names, ("Starsail",))
                self.assertEqual((sig.season, sig.episode), (1, 1))

    def test_extra_episode_width_is_independent_from_dimension_and_year_parsing(self):
        for second in ("1x0002", "01x02", "1x2"):
            self.assert_blocked(signal(f"{ROOT}/Starsail.S01E01.{second}.mkv"))
        for dimensions in ("1920x1080", "1080X1920", "1920 × 1080", "2048x1080"):
            with self.subTest(dimensions=dimensions):
                episode = signal(f"{ROOT}/Starsail.S01E01.{dimensions}.mkv")
                self.assertEqual(
                    (episode.year, episode.season, episode.episode, episode.flags), ("", 1, 1, ())
                )
                movie = signal(f"_Incoming/Starsail.2019.{dimensions}.mkv")
                self.assertEqual((movie.year, movie.titles), ("2019", ("Starsail",)))
        self.assertEqual(signal("_Incoming/Starsail.1920.mkv").year, "1920")

    def test_special_number_conflicts_survive_brackets_and_release_tags(self):
        for text in (
            "Special.02",
            "特别篇02",
            "[Special 02]",
            "[Special].02",
            "Special.E02",
            "特别篇0002",
        ):
            for marker in ("S00E01", "S01E01", "ABS001"):
                for suffix in ("", ".1080p", ".DVDRip", ".[1080p]", "-1920x1080"):
                    token = f"Starsail.{marker}.{text}{suffix}"
                    self.assert_blocked(signal(f"{ROOT}/{token}.mkv"))
        for text in ("[Special]", "Special.[1080p]", "(Specials)", "【Special】"):
            self.assert_blocked(signal(f"{ROOT}/Starsail.S01E01.{text}.mkv"))
        for token in ("Special.02.1080p", "S00E02.Special.02.DVDRip", "特别篇02.[1080p]"):
            sig = signal(f"{ROOT}/Starsail.{token}.mkv")
            self.assertEqual((sig.season, sig.episode, sig.flags), (0, 2, ()))
        for suffix in ("-1920x1080", "-3840x2160", "-1080×1920"):
            self.assertFalse(signal(f"{ROOT}/Starsail.S01E02{suffix}.mkv").blocked)
