"""Cross-check public work identifiers, retrieval outcomes and bilingual releases."""

import unittest

from reelnester.providers import ProviderError, _details, _validate
from reelnester.signals import extract
from tests.test_resolve import MemoryStore, batch, episode_list, feature, run


def show(**ids):
    return extract(
        {
            "_Incoming/Aurora/tvshow.nfo": dict(kind="file", nfo=dict(type="tvshow", **ids)),
            "_Incoming/Aurora/Aurora.S01E01.mkv": dict(kind="file", change="new"),
        },
        {},
    )


class CrossChecks(unittest.TestCase):
    def test_disjoint_bilingual_names_are_not_decided_by_duration(self):
        signals = batch("_Incoming/北极光.Harbor.S01E01.mkv", (40,))
        first = feature("北极光", 1, seasons={"1": 1})
        other = feature("Harbor", 2, seasons={"1": 1})
        seasons = {(i, 1): episode_list(1, [n]) for i, n in ((1, 40), (2, 70))}
        store = MemoryStore([first, other], seasons)
        decision = run(signals, store)[0]
        self.assertIsNone(decision.media)
        self.assertIn("片名", decision.reason)
        self.assertIn("时长", decision.rejected[2])
        self.assertIn("tv/1", " ".join(decision.evidence))
        first["aliases"] = ["Harbor"]
        self.assertEqual(run(signals, store)[0].media["id"], 1)

    def test_tvdb_is_checked_at_series_scope(self):
        data = feature(seasons={"1": 1}, tvdb=3333)
        store = MemoryStore([data], {(1, 1): episode_list(1, [40])})
        decision = run(show(tvdb=2222), store)[0]
        self.assertIsNone(decision.media)
        self.assertIn("TVDB", decision.rejected[1])
        decision = run(show(tvdb=3333), store)[0]
        self.assertEqual(decision.media["episode_id"], 1001)
        self.assertIn("TVDB", " ".join(decision.evidence))
        del data["tvdb"]
        self.assertIsNone(run(show(tvdb=3333), store)[0].media)
        self.assertIsNotNone(run(show(), store)[0].media)

    def test_tvdb_is_optional_and_validated_in_normalized_cache(self):
        raw = dict(
            id=1,
            name="Aurora",
            first_air_date="2020-02-04",
            seasons=[],
            translations={"translations": []},
            alternative_titles={"results": []},
            external_ids={"tvdb_id": 3333},
        )
        item = _details("tv", raw)
        self.assertEqual(item["tvdb"], 3333)
        for invalid in (-1, 0, True, "3333"):
            with self.assertRaises(ProviderError):
                _validate(("detail", "tv", 1), dict(item, tvdb=invalid))
        raw["external_ids"] = {"tvdb_id": None}
        item = _details("tv", raw)
        self.assertNotIn("tvdb", item)
        _validate(("detail", "tv", 1), item)

    def test_imdb_failure_and_empty_result_are_distinct(self):
        signals = show(imdb="tt12345")
        store = MemoryStore([])
        empty = run(signals, store)[0]
        self.assertIsNone(empty.media)
        self.assertIn("无候选", " ".join(empty.evidence))
        for job in (("find", "tt12345", "tv"), ("search", "tv", "Aurora", "", 1)):
            for kind in ("offline cache miss: find", "unavailable"):
                store.errors = {job: kind}
                failed = run(signals, store)[0]
                self.assertIsNone(failed.media)
                self.assertIn("未完成", failed.reason)
                self.assertNotEqual(failed.reason, empty.reason)
                self.assertIn(job[0], " ".join(failed.evidence))
                self.assertNotIn("无候选", " ".join(failed.evidence))
                self.assertEqual("缓存缺失" in " ".join(failed.evidence), kind.startswith("offline"))
        store = MemoryStore([feature(seasons={"1": 1}, imdb="tt12345")], {(1, 1): episode_list(1, [40])})
        store.errors = {("find", "tt12345", "tv"): "timeout"}
        failed = run(signals, store)[0]
        self.assertIsNone(failed.media)
        self.assertIn("tv/1", " ".join(failed.evidence))

    def test_combined_input_stays_intact_even_with_a_matching_manual_id(self):
        signals = batch("_Incoming/Aurora.S01E01-E02.mkv", (40,))
        path = next(iter(signals))
        ref = dict(kind="tv", id=1, season=1, episode=1, source="edition list")
        store = MemoryStore([feature(seasons={"1": 2})], {(1, 1): episode_list(1, [40, 40])})
        decision = run(signals, store, corrections={path: ref})[0]
        self.assertIsNone(decision.media)
        self.assertIn("E01-E02", " ".join(decision.evidence))
        self.assertFalse(store.requested)

    def test_unavailable_details_and_tables_preserve_the_failed_stage(self):
        for job in (("detail", "tv", 1), ("season", 1, 1)):
            with self.subTest(job=job):
                store = MemoryStore([feature(seasons={"1": 1})], {(1, 1): episode_list(1, [40])})
                store.errors = {job: "offline cache miss: " + job[0]}
                decision = run(show(), store)[0]
                self.assertIsNone(decision.media)
                proof = " ".join(decision.evidence)
                self.assertIn("缓存缺失", proof)
                self.assertIn(job[0], proof)
                self.assertIn("tv/1", proof)
                self.assertNotIn("无候选", proof)

    def test_identifier_does_not_hide_a_conflicting_nfo_title(self):
        for stem, sidecar, nfo in (
            ("Aurora.2020", "Aurora.2020", dict(type="movie", tmdb=1, title="Other")),
            (
                "Aurora.S01E01",
                "Aurora.S01E01",
                dict(type="episodedetails", tmdb=1001, showtitle="Other"),
            ),
            ("Aurora.S01E01", "tvshow", dict(type="tvshow", tmdb=1, title="Other")),
            ("Aurora.2020", "movie", dict(type="movie", imdb="tt12345", title="Other")),
        ):
            with self.subTest(sidecar=sidecar):
                video = "_Incoming/Aurora/" + stem + ".mkv"
                meta = "_Incoming/Aurora/" + sidecar + ".nfo"
                rows = {video: dict(kind="file", change="new"), meta: dict(kind="file", nfo=nfo)}
                signals = extract(rows, {})
                work = feature(seasons={"1": 1} if "S01" in stem else None, imdb="tt12345")
                store = MemoryStore([work], {(1, 1): episode_list(1, [40])})
                self.assertIsNone(run(signals, store)[0].media)
                work["aliases"] = ["Other"]
                self.assertIsNotNone(run(signals, store)[0].media)

    def test_a_series_nfo_cannot_override_the_episode_show_title(self):
        for series, episode in (("Other", "Aurora"), ("Aurora", "Other")):
            rows = {
                "_Incoming/Aurora/tvshow.nfo": dict(
                    kind="file", nfo=dict(type="tvshow", title=series, tmdb=1)
                ),
                "_Incoming/Aurora/Aurora.S01E01.nfo": dict(
                    kind="file", nfo=dict(type="episodedetails", tmdb=1001, showtitle=episode)
                ),
                "_Incoming/Aurora/Aurora.S01E01.mkv": dict(kind="file", change="new"),
            }
            signals = extract(rows, {})
            store = MemoryStore([feature(seasons={"1": 1})], {(1, 1): episode_list(1, [40])})
            self.assertIsNone(run(signals, store)[0].media)
            aliases = {"Other": dict(title="Aurora", source="verified title card")}
            self.assertIsNotNone(run(signals, store, aliases=aliases)[0].media)

    def test_shortlist_limit_does_not_claim_that_search_returned_nothing(self):
        store = MemoryStore([feature("Foreign" + str(i), i, aliases=["Aurora"]) for i in range(1, 14)])
        store.pages = 4
        decision = run(batch("_Incoming/Aurora.2020.mkv", (85,)), store)[0]
        self.assertIsNone(decision.media)
        self.assertIn("截断", decision.reason)
        self.assertIn("13", " ".join(decision.evidence))
        self.assertNotIn("无候选", " ".join(decision.evidence))

    def test_year_after_a_movie_title_is_not_an_absolute_episode(self):
        for suffix in (
            "Absolute.2020",
            "Absolute/Absolute.2020",
            "Absolute (2020)/Absolute.2020.1080p",
            "Absolute-2020",
            "Absolute 2020 BluRay",
        ):
            with self.subTest(suffix=suffix):
                signals = batch(f"_Incoming/{suffix}.mkv", (94,))
                sig = next(iter(signals.values()))
                self.assertEqual(
                    (sig.kind, sig.titles, sig.year, sig.order), ("movie", ("Absolute",), "2020", "")
                )
                self.assertEqual(
                    run(signals, MemoryStore([feature("Absolute", runtime=94)]))[0].media["id"], 1
                )
        for token in ("Aurora.ABS2020", "Aurora.Absolute.Order.2020", "Aurora.Absolute.123"):
            signal = next(iter(batch(f"_Incoming/{token}.mkv", (40,)).values()))
            self.assertEqual((signal.kind, signal.order), ("tv", "absolute"))
