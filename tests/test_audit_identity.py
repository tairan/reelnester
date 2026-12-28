"""Library checks on synthetic snapshots and the real offline metadata cache."""

import unittest
from copy import deepcopy
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from reelnester.audit_identity import inspect
from reelnester.io import write
from reelnester.providers import Store, cache_name
from reelnester.signals import extract
from tests.test_planner import snapshot
from tests.test_resolve import feature

ROOT = "TV Shows/Aurora (2020)"
FIRST = ROOT + "/Season 01"
SECOND = ROOT + "/Season 02"
VIDEO = FIRST + "/Aurora (2020) - S01E01.mkv"
AS_OF = date(2026, 5, 1)


class IdentityAudit(unittest.TestCase):
    def setUp(self):
        self.cache = Path(self.enterContext(TemporaryDirectory()))
        self.work = feature(ident=71, seasons={"1": 2, "2": 1, "3": 10})
        self.meta = dict(type="tvshow", title="Aurora", tmdb=71, year=2020)
        self.seed(("detail", "tv", 71), self.work)
        self.seed(("season", 71, 1), [self.episode(1), self.episode(2)])
        self.seed(("season", 71, 2), [self.episode(1, season=2)])

    def seed(self, key, value):
        write(self.cache / cache_name(key), dict(key=key, value=value))

    def episode(self, number, aired="2022-01-01", season=1):
        return dict(
            id=1000 * season + number,
            season=season,
            episode=number,
            runtime=40,
            name=f"Part {number}",
            en="",
            year=aired[:4],
            air_date=aired,
        )

    def audit(self, *videos, nfos=None, dirs=(), special=(), prior=None):
        nfos = {ROOT + "/tvshow.nfo": self.meta} if nfos is None else nfos
        rows = snapshot(existing=[*videos, *nfos, *special], directories=dirs)["rows"]
        for path, meta in nfos.items():
            rows[path]["nfo"] = meta
        for path in special:
            rows[path]["kind"] = "special"
        signals = extract(rows, {}, include=videos)
        before = deepcopy(rows)
        issues, expected = inspect(rows, signals, Store(True, self.cache), AS_OF, prior or {})
        self.assertEqual(rows, before)
        return [(i["code"], i["path"], i.get("season"), i.get("episode")) for i in issues], expected

    def test_only_owned_seasons_and_strictly_earlier_air_dates_are_missing(self):
        dates = ["2020-01-01", "2026-04-30", "2026-05-01", "2026-05-02", "", "2026-02-30"]
        self.seed(("detail", "tv", 71), dict(self.work, seasons={"1": len(dates), "2": 12}))
        self.seed(("season", 71, 1), [self.episode(i, d) for i, d in enumerate(dates, 1)])
        issues, expected = self.audit(VIDEO)
        self.assertEqual(expected, {VIDEO: 2400})
        self.assertCountEqual(
            issues,
            [
                ("missing_episode", FIRST, 1, 2),
                ("date_unknown", FIRST, 1, 3),
                ("unreleased", FIRST, 1, 4),
                ("date_unknown", FIRST, 1, 5),
                ("date_unknown", FIRST, 1, 6),
            ],
        )

    def test_even_an_empty_season_must_have_a_complete_unique_table(self):
        self.assertEqual(self.audit(dirs=[SECOND])[0], [("missing_episode", SECOND, 2, 1)])
        for rows in (
            [self.episode(2)],
            [self.episode(1), self.episode(3)],
            [self.episode(1), dict(self.episode(2), id=1001)],
            [self.episode(1), self.episode(2, season=2)],
        ):
            with self.subTest(rows=rows):
                self.seed(("season", 71, 1), rows)
                self.assertEqual(self.audit(dirs=[FIRST])[0], [("season_unknown", FIRST, 1, None)])

    def test_conflicts_pause_only_the_affected_season(self):
        for fields in ({"episode": 2}, {"season": 3}, {"tmdb": 1002}, {"title": "Part 2"}):
            nfos = {
                ROOT + "/tvshow.nfo": self.meta,
                VIDEO[:-3] + "nfo": dict(type="episodedetails", **fields),
            }
            with self.subTest(fields=fields):
                issues, expected = self.audit(VIDEO, nfos=nfos, dirs=[SECOND])
                self.assertCountEqual(
                    issues, [("episode_mismatch", VIDEO, 1, 1), ("missing_episode", SECOND, 2, 1)]
                )
                self.assertFalse(expected)

    def test_wrong_directory_combined_unreadable_and_special_nodes_never_create_gaps(self):
        wrong = VIDEO.replace("S01E01", "S02E01")
        merged = VIDEO.replace("S01E01", "S01E01-E02")
        self.assertEqual(self.audit(wrong, dirs=[SECOND])[0], [("episode_mismatch", wrong, 2, 1)])
        self.assertEqual(self.audit(merged)[0][0][0], "episode_unknown")
        self.assertEqual(len(self.audit(merged)[0]), 1)
        for special in (FIRST + "/link.mkv", FIRST + "/possible-folder"):
            self.assertFalse(self.audit(VIDEO, special=[special])[0])
        for side in (ROOT + "/tvshow.nfo", VIDEO[:-3] + "nfo"):
            nfos = {ROOT + "/tvshow.nfo": self.meta, side: dict(error="unreadable")}
            issues, _ = self.audit(VIDEO, nfos=nfos)
            self.assertEqual(len(issues), 1)
            self.assertIn(issues[0][0], ("episode_unknown", "identity_unknown"))

    def test_offline_search_must_be_unique_and_a_prior_is_file_scoped(self):
        ambiguous = [self.work, dict(self.work, id=72)]
        query = ("search", "tv", "Aurora", "", 1)
        self.seed(query, dict(pages=1, items=ambiguous))
        self.assertEqual(self.audit(VIDEO, nfos={})[0][0][0], "identity_unknown")
        self.seed(query, dict(pages=1, items=[self.work]))
        self.assertEqual(self.audit(VIDEO, nfos={})[0], [("missing_episode", FIRST, 1, 2)])
        old = dict(self.work, season=1, episode=2, episode_id=1002)
        self.assertEqual(self.audit(VIDEO, prior={VIDEO: old})[0], [("episode_mismatch", VIDEO, 1, 1)])

    def test_movie_in_another_folder_needs_independent_work_evidence(self):
        folder = "Movies/Aurora (2020)"
        path = folder + "/Other (2021).mkv"
        self.seed(("detail", "movie", 81), feature(ident=81, runtime=98))
        other = feature("Other", 82, "2021", runtime=88)
        self.seed(("detail", "movie", 82), other)
        nfos = {folder + "/movie.nfo": dict(type="movie", tmdb=81, title="Aurora", year=2020)}
        self.assertEqual(self.audit(path, nfos=nfos)[0][0][0], "identity_unknown")
        nfos[path[:-3] + "nfo"] = dict(type="movie", tmdb=82, title="Other", year=2021)
        self.assertEqual(self.audit(path, nfos=nfos), ([("cross_work", path, None, None)], {}))
        nfos.pop(path[:-3] + "nfo")
        self.seed(("search", "movie", "Other", "2021", 1), dict(pages=1, items=[other]))
        self.assertEqual(self.audit(path, nfos=nfos), ([("cross_work", path, None, None)], {}))
        correct = folder + "/Aurora (2020).mkv"
        self.assertEqual(self.audit(correct, nfos=nfos), ([], {correct: 5880}))

    def test_type_guess_sample_and_incomplete_filename_are_not_cross_work_evidence(self):
        movie = "Movies/Aurora (2020)/Aurora.S01E01.mkv"
        self.seed(("detail", "movie", 81), feature(ident=81))
        nfos = {"Movies/Aurora (2020)/movie.nfo": dict(type="movie", tmdb=81, title="Aurora", year=2020)}
        for path, metadata in (
            (movie, nfos),
            (ROOT + "/Extras/Trailer.mkv", None),
            (FIRST + "/Aurora.mkv", None),
        ):
            with self.subTest(path=path):
                issues, expected = self.audit(path, nfos=metadata)
                self.assertFalse(expected)
                self.assertEqual(len(issues), 1)
                self.assertIn(issues[0][0], ("identity_unknown", "episode_unknown"))

    def test_a_foreign_film_cannot_hide_a_gap_in_a_series_with_the_same_numeric_id(self):
        folder = "Movies/Aurora (2020)"
        path = folder + "/Other (2021).mkv"
        self.seed(("detail", "movie", 71), feature(ident=71))
        nfos = {
            ROOT + "/tvshow.nfo": self.meta,
            folder + "/movie.nfo": dict(type="movie", tmdb=71, title="Aurora", year=2020),
            path[:-3] + "nfo": dict(type="movie", tmdb=82, title="Other", year=2021),
        }
        issues, _ = self.audit(path, VIDEO, nfos=nfos)
        self.assertCountEqual(
            issues, [("cross_work", path, None, None), ("missing_episode", FIRST, 1, 2)]
        )

    def test_nested_season_conflicts_and_wrong_season_metadata_cannot_imply_gaps(self):
        path = FIRST + "/Season 02/Aurora.S02E01.mkv"
        self.assertEqual(self.audit(path)[0], [("episode_mismatch", path, 2, 1)])
        nfos = {
            ROOT + "/tvshow.nfo": self.meta,
            FIRST + "/season.nfo": dict(type="season", showtitle="Other"),
        }
        self.assertEqual(self.audit(VIDEO, nfos=nfos)[0], [("season_unknown", FIRST, 1, None)])
