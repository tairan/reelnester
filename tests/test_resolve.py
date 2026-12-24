"""Adversarial decision fixtures. They do not depend on any external service."""

import unittest
from dataclasses import replace

from reelnester.catalog import Catalog, check_references, existing, fingerprint
from reelnester.research import acquire
from reelnester.resolve import resolve
from reelnester.signals import extract


def feature(title="Aurora", ident=1, year="2020", seasons=None, **kwargs):
    work = dict(
        name=title,
        id=ident,
        kind="tv" if seasons else "movie",
        original=title,
        year=year,
        imdb="",
        aliases=[],
        en=title,
        runtime=0,
        seasons=seasons or {},
    )
    return dict(work, **kwargs)


def episode_list(season, minutes):
    return [
        {"season": season, "episode": i, "id": season * 1000 + i, "runtime": n}
        for i, n in enumerate(minutes, 1)
    ]


class MemoryStore:
    def __init__(self, works, episodes=None):
        self.works = works
        self.episodes = episodes or {}
        self.requested = []
        self.errors = {}
        self.hits = []
        self.pages = 1

    def prefetch(self, keys):
        self.requested.extend(keys)
        return {
            k: self.errors.get(k, "no season")
            for k in keys
            if k in self.errors or (k[0] == "season" and k[1:] not in self.episodes)
        }

    def search(self, kind, title, year, page):
        return dict(
            items=[{k: x[k] for k in ("name", "year", "kind", "id", "original")} for x in self.works],
            pages=self.pages,
        )

    def web(self, title, kind):
        return self.hits

    def find(self, imdb, kind):
        return [w for w in self.works if w["imdb"] == imdb]

    def detail(self, kind, ident):
        return next(x for x in self.works if x["id"] == ident)

    def season(self, ident, number):
        return self.episodes[ident, number]


def batch(pattern="_Incoming/Aurora/{:02}.mp4", minutes=(41, 42, 43, 44)):
    rows = {
        pattern.format(i): dict(kind="file", change="new", size=12, inode=i, mtime=3)
        for i in range(1, len(minutes) + 1)
    }
    return extract(rows, {path: {"seconds": m * 60} for path, m in zip(rows, minutes, strict=True)})


def run(signals, store, **kwargs):
    facts = acquire(signals, store, Catalog(), **kwargs)
    return list(resolve(signals, facts).values())


class EpisodePolicy(unittest.TestCase):
    def setUp(self):
        self.episodes = {
            (1, 1): episode_list(1, [41, 42, 43, 44]),
            (1, 2): episode_list(2, [64, 32, 20, 40]),
        }
        self.provider = MemoryStore([feature(seasons={"1": 4, "2": 4})], self.episodes)

    def test_explicit_season_and_combined_episodes_override_single_season_inference(self):
        store = MemoryStore([feature(seasons={"1": 4})], self.episodes)
        for stem in (
            "第2季.EP01",
            "第二季.E01",
            "S02.EP01",
            "S01E01～02",
            "S01E01、02",
            "第一季第1～2集",
            "S01E01.第二季",
            "第二季.加长版.E01",
        ):
            with self.subTest(stem=stem):
                self.assertIsNone(run(batch("_Incoming/Aurora." + stem + ".mkv", (41,)), store)[0].media)
        for stem in ("第一季.EP01", "第1季.E01", "S01.EP01", "S01E01.第一季"):
            with self.subTest(stem=stem):
                item = run(batch("_Incoming/Aurora." + stem + ".mkv", (41,)), store)[0].media
                self.assertEqual((item["season"], item["episode"]), (1, 1))

    def test_missing_episode_information_does_not_eliminate_a_season(self):
        for alt in ([0] * 4, [40, 42, 43], [42, 42, 43, 45]):
            self.episodes[1, 2] = episode_list(2, alt)
            self.assertFalse(any(d.media for d in run(batch(), self.provider)))

    def test_inferred_season_requires_unique_profile(self):
        ds = run(batch(), self.provider)
        self.assertEqual([d.media["season"] for d in ds], [1] * 4)
        self.assertEqual(len(self.provider.requested), 4)

    def test_unknown_competitor_is_not_disproved(self):
        self.provider.works.append(feature(ident=2, seasons={"1": 4, "2": 4}))
        self.episodes[2, 1] = self.episodes[1, 1]
        self.assertFalse(any(d.media for d in run(batch(), self.provider)))

    def test_english_season_in_the_show_directory_is_evidence(self):
        store = MemoryStore([feature(seasons={"1": 4})], self.episodes)
        for folder in ("Aurora (2020) S02", "Aurora (2020) Season 2", "Aurora 第二季 S01"):
            for tag in ("E01", "S01E01"):
                with self.subTest(folder=folder, tag=tag):
                    path = f"_Incoming/{folder}/Aurora.{tag}.mkv"
                    self.assertIsNone(run(batch(path, (41,)), store)[0].media)

    def test_compare_folder_as_well_as_filename(self):
        signals = batch("TV Shows/Aurora/Season 02/Aurora.S01E{:02}.mp4")
        self.episodes[1, 2] = episode_list(2, [41, 42, 43, 44])
        self.assertFalse(any(d.media for d in run(signals, self.provider)))

    def test_empty_file_season_still_checks_the_folder_without_renumbering(self):
        signals = batch("_Review/NeedsIdentification/TV Shows/Aurora/S02/S03E01.mkv", (64,))
        for counts in ({"2": 4}, {"2": 4, "3": 0}):
            with self.subTest(counts=counts):
                store = MemoryStore([feature(seasons=counts)], self.episodes)
                decision = run(signals, store)[0]
                self.assertIn(("season", 1, 2), store.requested)
                self.assertNotIn(("season", 1, 3), store.requested)
                self.assertIsNone(decision.media)
                self.assertIn("季目录", decision.reason)
                proof = " ".join(decision.evidence)
                for detail in ("S03E01", "S02E01", "64 分钟"):
                    self.assertIn(detail, proof)

    def test_missing_alternate_table_does_not_manufacture_episode_evidence(self):
        signals = batch("TV Shows/Aurora/S02/S03E01.mkv", (64,))
        store = MemoryStore([feature(seasons={"2": 4})])
        decision = run(signals, store)[0]
        self.assertIsNone(decision.media)
        self.assertIn("季目录", decision.reason)
        self.assertNotIn("64 分钟", " ".join(decision.evidence))

    def test_out_of_range_without_an_alternate_season_stays_out_of_range(self):
        signals = batch("TV Shows/Aurora/S02/S02E100.mkv", (64,))
        decision = run(signals, self.provider)[0]
        self.assertIsNone(decision.media)
        self.assertEqual(decision.reason, "季集号超出 TMDB 范围")

    def test_duration_mismatch_includes_the_reference_and_measurement(self):
        signals = batch("_Review/NeedsIdentification/TV Shows/未分类/Season 02/Aurora.S02E01.mp4", (21,))
        store = MemoryStore([feature(seasons={"2": 4})], {(1, 2): episode_list(2, [30] * 4)})
        decision = run(signals, store)[0]
        self.assertIsNone(decision.media)
        self.assertEqual(decision.reason, "分集时长不符")
        for detail in ("S02E01", "1260 秒", "30 分钟"):
            self.assertIn(detail, " ".join(decision.evidence))

    def test_episode_length_tolerance_is_inclusive_in_both_directions(self):
        for minutes, allowance in ((28, 240), (35, 252), (36, 259), (50, 360), (60, 432)):
            store = MemoryStore([feature(seasons={"1": 1})], {(1, 1): episode_list(1, [minutes])})
            for direction in (-1, 1):
                for excess in (0, 1):
                    seconds = minutes * 60 + direction * (allowance + excess)
                    with self.subTest(minutes=minutes, seconds=seconds):
                        signals = batch("TV Shows/Aurora/Season 01/Aurora.S01E01.mp4", (minutes,))
                        signal = next(iter(signals.values()))
                        measured = replace(signal, stream={"seconds": seconds})
                        decision = run({signal.path: measured}, store)[0]
                        if excess:
                            self.assertIsNone(decision.media)
                            self.assertEqual(decision.reason, "分集时长不符")
                        else:
                            self.assertIsNotNone(decision.media)

    def test_episode_correction_preserves_source_and_cannot_bypass_duration(self):
        signals = batch("TV Shows/Aurora/Season 02/Aurora.S02E01.mp4", (21,))
        path = next(iter(signals))
        ref = dict(kind="tv", id=1, season=2, episode=1, source="checked end credits")
        decision = run(signals, self.provider, corrections={path: ref})[0]
        self.assertIsNone(decision.media)
        self.assertEqual(decision.reason, "分集时长不符")
        self.assertIn(ref["source"], decision.evidence)

    def test_invalid_neighbours_cannot_prove_an_identity(self):
        signals = batch("TV Shows/Aurora/Season 02/Aurora.S01E{:02}.mp4")
        for path in list(signals)[1:]:
            signals[path] = replace(signals[path], flags=("合并集号",))
        self.assertFalse(any(d.media for d in run(signals, self.provider)))

    def test_complete_conflict_comparison(self):
        signals = batch("TV Shows/Aurora/Season 02/Aurora.S01E{:02}.mp4")
        self.assertEqual([d.media["season"] for d in run(signals, self.provider)], [1] * 4)


class IdentityPolicy(unittest.TestCase):
    def setUp(self):
        self.signals = batch("_Incoming/Aurora.2020.mkv", minutes=[110])

    def test_movie_length_tolerance_is_inclusive_in_both_directions(self):
        signal = next(iter(self.signals.values()))
        for minutes, allowance in ((70, 360), (80, 384), (81, 388), (90, 432)):
            store = MemoryStore([feature(runtime=minutes)])
            for direction in (-1, 1):
                for excess in (0, 1):
                    seconds = minutes * 60 + direction * (allowance + excess)
                    with self.subTest(minutes=minutes, seconds=seconds):
                        measured = replace(signal, stream={"seconds": seconds})
                        decision = run({signal.path: measured}, store)[0]
                        if excess:
                            self.assertIsNone(decision.media)
                            self.assertIn("影片时长不符", decision.reason)
                        else:
                            self.assertIsNotNone(decision.media)

    def test_missing_movie_year_lists_matching_candidates_without_selecting_them(self):
        signals = batch("_Review/NeedsIdentification/Movies/Aurora/Aurora.mp4", (96,))
        store = MemoryStore(
            [
                feature(ident=1, year="1993", runtime=103),
                feature(ident=2, year="2011", runtime=100),
                feature("North", ident=3, year="2020", runtime=96),
            ]
        )
        decision = run(signals, store)[0]
        self.assertIsNone(decision.media)
        self.assertEqual(decision.reason, "电影缺少年份或权威标识")
        proof = " ".join(decision.evidence)
        self.assertIn("1993", proof)
        self.assertIn("2011", proof)
        self.assertNotIn("North", proof)

    def test_all_aliases_evaluated_regardless_of_provider_order(self):
        works = [
            feature("a" + str(i), i, aliases=["Aurora"] if i in (1, 4) else []) for i in range(1, 5)
        ]
        for order in (works, works[::-1], [works[i] for i in (3, 0, 1, 2)]):
            self.assertIsNone(run(self.signals, MemoryStore(order))[0].media)

    def test_truncated_aliases_not_accepted_by_year_alone(self):
        works = [feature("a" + str(i), i, aliases=["Aurora"] if i == 1 else []) for i in range(1, 15)]
        self.assertIsNone(run(self.signals, MemoryStore(works))[0].media)

    def test_protected_correction_cannot_make_any_request(self):
        store = MemoryStore([feature()])
        acquire({}, store, Catalog(), corrections={"Books/book.mp4": {"kind": "movie", "id": 1}})
        self.assertEqual(store.requested, [])

    def test_wrong_year_or_title_is_not_an_existing_work_root(self):
        for title, year in (("Auroras", "2020"), ("Aurora", "2021")):
            rows = {
                f"Movies/{title} ({year})/movie.nfo": {
                    "kind": "file",
                    "change": "unchanged",
                    "nfo": {"type": "movie", "title": "Aurora", "tmdb": 15, "year": 2020},
                }
            }
            rows[f"Movies/{title} ({year})"] = dict(kind="dir", change="unchanged")
            self.assertFalse(existing(rows).roots)

    def test_review_cannot_follow_replaced_file(self):
        row = dict(kind="file", inode=11, mtime=123, size=25)
        review = {"one.mp4": dict(fingerprint=fingerprint(row), source="catalogue", kind="movie", id=1)}
        check_references({}, review, {"one.mp4": row})
        with self.assertRaisesRegex(ValueError, "stale"):
            check_references({}, review, {"one.mp4": dict(row, inode=12)})

    def test_identical_active_title_conflicts(self):
        folder = "Movies/Aurora (2020)"
        rows = {folder: {"kind": "dir", "change": "unchanged"}}
        for index, name in enumerate(("movie", "Aurora"), 1):
            rows[folder + "/" + name + ".nfo"] = {
                "kind": "file",
                "change": "unchanged",
                "nfo": {"type": "movie", "title": "Aurora", "tmdb": index, "year": 2020},
            }
            catalog = existing(rows)
            if index == 1:
                self.assertEqual(catalog.usable_root("movie/1"), folder)
            else:
                self.assertIsNone(catalog.usable_root("movie/1"))
                self.assertIsNone(catalog.usable_root("movie/2"))

    def test_replacement_directory_cannot_inherit_archive(self):
        folder = "Movies/Aurora (2020)"
        archive = {"groups": {"before": {"target": folder, "status": "matched", "match": feature()}}}
        for change in ("new", "modified", "moved"):
            self.assertFalse(existing({folder: {"kind": "dir", "change": change}}, archive).roots)

    def test_same_stem_nfo_title_beats_parent(self):
        signals = extract(
            {
                "Movies/Aurora (2020)/01.mkv": {"kind": "file", "change": "new"},
                "Movies/Aurora (2020)/01.nfo": {
                    "kind": "file",
                    "change": "new",
                    "nfo": {"type": "movie", "title": "Different"},
                },
            },
            {},
        )
        self.assertIsNone(run(signals, MemoryStore([feature()]))[0].media)

    def test_excess_aliases_can_hide_match_beyond_limit(self):
        works = [feature()] + [
            feature("a" + str(i), i, aliases=["Aurora"] if i == 13 else []) for i in range(2, 14)
        ]
        self.assertIsNone(run(self.signals, MemoryStore(works))[0].media)

    def test_tvshow_nfo_does_not_override_a_different_file(self):
        signals = extract(
            {
                "TV Shows/Aurora/Other.S01E01.mp4": {"kind": "file", "change": "new"},
                "TV Shows/Aurora/tvshow.nfo": {
                    "kind": "file",
                    "change": "new",
                    "nfo": {"type": "tvshow", "title": "Aurora", "tmdb": 1},
                },
            },
            {},
        )
        store = MemoryStore([feature(seasons={"1": 1})], {(1, 1): episode_list(1, [50])})
        self.assertIsNone(run(signals, store)[0].media)

    def test_search_year_can_be_absent_when_details_agree(self):
        class OmitYear(MemoryStore):
            def search(self, *args):
                response = super().search(*args)
                response["items"][1]["year"] = ""
                return response

        store = OmitYear([feature(), feature(ident=2)])
        self.assertIsNone(run(self.signals, store)[0].media)

    def test_matching_episode_sequence_cannot_be_counted_twice(self):
        store = MemoryStore(
            [feature(ident=i, seasons={"1": 4, "2": 4}, imdb=f"tt0000{i}") for i in (1, 2)],
            {
                (i, j): episode_list(j, [41, 42, 43, 44] if i == j else [65, 34, 52, 55])
                for i in (1, 2)
                for j in (1, 2)
            },
        )
        store.hits = [dict(name="Aurora", year="2020", imdb="tt00001", source="tvmaze")]
        self.assertFalse(any(d.media for d in run(batch(), store, web=True)))

    def test_web_position_cannot_break_an_exact_tie(self):
        signals = batch("_Incoming/北极光.Aurora.2020.mkv", minutes=[100])
        store = MemoryStore([feature(ident=i, aliases=["北极光"], imdb=f"tt0000{i}") for i in (1, 2)])
        hits = [
            dict(name="Aurora", year="2020", imdb=f"tt0000{i}", source="cinemeta") for i in (1, 3, 4, 2)
        ]
        for order in (hits, hits[::-1]):
            store.hits = order
            self.assertIsNone(run(signals, store, web=True)[0].media)

    def test_only_leaf_identifiers_can_disambiguate_leaf_titles(self):
        for root, stem, group, leaf in (
            ("Movies/Aurora (2020)", "/01", "movie", dict(type="movie", title="Other")),
            (
                "TV Shows/Aurora (2020)",
                "/Season 01/01",
                "tvshow",
                dict(type="episodedetails", showtitle="Other"),
            ),
        ):
            signals = extract(
                {
                    root + stem + ".mkv": dict(kind="file", change="new"),
                    root + stem + ".nfo": dict(kind="file", nfo=leaf),
                    root + "/" + group + ".nfo": dict(
                        kind="file", nfo=dict(type=group, title="Aurora", tmdb=1)
                    ),
                },
                {},
            )
            store = MemoryStore(
                [feature(seasons={"1": 1} if group == "tvshow" else {})], {(1, 1): episode_list(1, [35])}
            )
            self.assertIsNone(run(signals, store)[0].media)

    def test_web_cannot_introduce_and_prove_an_alias_in_a_crowded_search(self):
        works = [
            feature("Other" + str(i), i, aliases=["Aurora"] if i < 3 else [], imdb=f"tt0000{i}")
            for i in range(1, 14)
        ]
        store = MemoryStore(works)
        hits = [
            dict(
                name="Aurora" if i < 3 else "Other" + str(i),
                year="2020",
                imdb=f"tt0000{i}",
                source="cinemeta",
            )
            for i in (1, 3, 4, 2)
        ]
        for order in (hits, hits[::-1]):
            store.hits = order
            self.assertIsNone(run(self.signals, store, web=True)[0].media)

    def test_duration_mismatch_cannot_promote_a_weaker_translation(self):
        sig = batch("_Incoming/北极光.Aurora.S01E01.mp4", minutes=[87])
        store = MemoryStore(
            [
                feature(ident=1, aliases=["北极光"], seasons={"1": 1}),
                feature("北极光", ident=2, seasons={"1": 1}),
            ],
            {(1, 1): episode_list(1, [43]), (2, 1): episode_list(1, [0])},
        )
        decision = run(sig, store)[0]
        self.assertIsNone(decision.media)
        self.assertIn("发行顺序", decision.reason)
        self.assertIn("43 分钟", " ".join(decision.evidence))

    def test_explicitly_documented_cut_requires_release_runtime(self):
        store = MemoryStore([feature(runtime=94)])
        p = next(iter(self.signals))
        ref = dict(kind="movie", id=1, source="Local edition label", edition="Extended", minutes=110)
        self.assertIsNotNone(run(self.signals, store, corrections={p: ref})[0].media)
        self.assertIsNone(run(self.signals, store, corrections={p: dict(ref, minutes=117)})[0].media)

    def test_movie_reference_does_not_hide_an_unverified_longer_cut(self):
        signals = batch("_Review/NeedsIdentification/Movies/Aurora/Aurora.mp4", (227,))
        path = next(iter(signals))
        store = MemoryStore([feature(runtime=194)])
        ref = dict(kind="movie", id=1, source="checked copyright frame")
        decision = run(signals, store, corrections={path: ref})[0]
        self.assertIsNone(decision.media)
        self.assertIn("时长不符", decision.reason)
        for detail in (ref["source"], "13620 秒", "194 分钟"):
            self.assertIn(detail, " ".join(decision.evidence))

    def test_evidence_order_independent_of_json_key_order(self):
        signals = batch("_Incoming/Zulu.Alpha.2020.mkv", minutes=[110])
        signals = {p: replace(s, titles=("Zulu", "Alpha"), file_names=()) for p, s in signals.items()}
        provider = MemoryStore([feature()])
        aliases = {k: dict(title="Aurora", source="listing " + k) for k in ("Zulu", "Alpha")}
        raw = acquire(signals, provider, Catalog(), aliases=aliases)
        import json

        self.assertEqual(
            resolve(signals, raw), resolve(signals, json.loads(json.dumps(raw, sort_keys=True)))
        )
