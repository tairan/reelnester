"""Edition-specific episode numbering cross-checked against disposable provider records."""

import unittest
from copy import deepcopy
from dataclasses import replace

from reelnester.catalog import Catalog
from reelnester.episodes import Episodes, Fit
from reelnester.orders import check_orders
from reelnester.research import acquire
from reelnester.resolve import resolve
from reelnester.signals import extract
from tests.test_resolve import MemoryStore, batch, episode_list, feature

FOLDER = "_Incoming/Aurora"
PATH = FOLDER + "/Season 01/Aurora.S01E01.mkv"
ITEM = {"from": "S01E01", "season": 2, "episode": 2, "episode_id": 2002}


def table(**changes):
    mapping = {
        "id": 71,
        "folder": FOLDER,
        "order": "dvd",
        "source": "edition 2026",
        "episodes": [ITEM.copy()],
    }
    return [dict(mapping, **changes)]


class OrderTests(unittest.TestCase):
    def setUp(self):
        self.signals = batch(PATH, (41,))
        self.work = feature(ident=71, seasons={"0": 1, "1": 1, "2": 2})
        self.store = MemoryStore(
            [self.work],
            {
                (71, 0): episode_list(0, [41]),
                (71, 1): episode_list(1, [41]),
                (71, 2): episode_list(2, [55, 41]),
            },
        )

    def test_invalid_or_ambiguous_orders_rejected_before_lookup(self):
        check_orders([])
        second = {"from": "S01E02", "season": 2, "episode": 1, "episode_id": 2001}
        invalid = [
            False,
            {},
            [None],
            [{}],
            table(extra=1),
            table(id=True),
            table(source=" "),
            table(order="streaming"),
            table(episodes=[]),
            table(order="absolute"),
            table(order="absolute", episodes=[{**ITEM, "from": "0123"}]),
            table() + table(folder=FOLDER.upper()),
            *(table(folder=f) for f in ("", "../series", "/root", "a/./b", "a//b", "a\\b")),
            *(table(episodes=[{**ITEM, "from": code}]) for code in (1, "S1E1", "S01E00", "S01E01-E02")),
            *(
                table(episodes=[dict(ITEM, **change)])
                for change in ({"season": -1}, {"episode": 0}, {"episode_id": True}, {"bonus": 3})
            ),
            *(table(episodes=[ITEM, {**second, k: ITEM[k]}]) for k in ("from", "episode", "episode_id")),
        ]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                acquire(self.signals, self.store, Catalog(), orders=value)
        self.assertFalse(self.store.requested)

    def test_configured_release_only_fetches_its_target_season_without_mutating_the_source(self):
        expected = deepcopy(self.signals)
        facts = acquire(self.signals, self.store, Catalog(), orders=table())
        self.assertEqual(facts["orders"], table())
        self.assertEqual(set(facts["seasons"]), {"71/2"})
        self.assertNotIn(("season", 71, 1), self.store.requested)
        decision = resolve(self.signals, facts)[PATH]
        self.assertEqual(decision.media["episode_id"], 2002)
        for detail in ("S01E01", "S02E02", "2002", "edition 2026"):
            self.assertIn(detail, " ".join(decision.evidence))
        self.assertEqual(self.signals, expected)

    def test_default_order_and_adjacent_folders_keep_the_original_number(self):
        for value in (None, [], table(folder=FOLDER + " II"), table(folder=FOLDER + "/Season 01")):
            with self.subTest(value=value):
                facts = acquire(self.signals, self.store, Catalog(), orders=value)
                self.assertEqual("orders" in facts, bool(value))
                self.assertEqual(set(facts["seasons"]), {"71/1"})
                self.assertEqual(resolve(self.signals, facts)[PATH].media["episode_id"], 1001)

    def test_explicit_orders_require_a_matching_reference_even_for_aired(self):
        for order, marker, code in (
            ("aired", "Aired.Order.S01E01", "S01E01"),
            ("dvd", "DVD.Order.S01E01", "S01E01"),
            ("absolute", "ABS0123", "123"),
        ):
            path = f"{FOLDER}/Aurora.{marker}.mkv"
            signals = batch(path, (41,))
            mapping = {"from": code, "season": 0, "episode": 1, "episode_id": 1}
            with self.subTest(order=order):
                facts = acquire(signals, self.store, Catalog())
                self.assertFalse(facts["seasons"])
                self.assertIsNone(resolve(signals, facts)[path].media)
                facts = acquire(
                    signals, self.store, Catalog(), orders=table(order=order, episodes=[mapping])
                )
                self.assertEqual(set(facts["seasons"]), {"71/0"})
                decision = resolve(signals, facts)[path]
                self.assertEqual(decision.media["season"], 0)
                self.assertIn("原编号 " + code, " ".join(decision.evidence))

    def test_conflicting_sources_never_fall_back_to_the_same_number(self):
        for path, orders in (
            (PATH, table(id=72)),
            (PATH, table(episodes=[{**ITEM, "from": "S01E02"}])),
            (PATH, table(order="absolute", episodes=[{**ITEM, "from": "1"}])),
            (FOLDER + "/Aurora.Aired.Order.S01E01.mkv", table()),
            (FOLDER + "/Season 02/Aurora.S01E01.mkv", table()),
            (FOLDER + "/Aurora.S01E01-02.mkv", table()),
        ):
            with self.subTest(path=path, orders=orders):
                signals = batch(path, (41,))
                facts = acquire(signals, self.store, Catalog(), orders=orders)
                self.assertFalse(facts["seasons"])
                self.assertIsNone(resolve(signals, facts)[path].media)
        self.assertNotIn(("detail", "tv", 72), self.store.requested)

    def test_failed_mapping_may_not_select_a_different_work_with_the_same_title(self):
        self.store.works.append(feature(ident=72, seasons={"1": 1}))
        self.store.episodes[72, 1] = episode_list(1, [41])
        for episode_id in (2002, 9999):
            with self.subTest(episode_id=episode_id):
                orders = table(episodes=[dict(ITEM, episode_id=episode_id)])
                facts = acquire(self.signals, self.store, Catalog(), orders=orders)
                self.assertEqual(set(facts["works"]), {"tv/71", "tv/72"})
                self.assertEqual(set(facts["seasons"]), {"71/2"})
                decision = resolve(self.signals, facts)[PATH]
                self.assertIn("其他作品", decision.rejected[72])
                if episode_id == 2002:
                    self.assertEqual(decision.media["id"], 71)
                else:
                    self.assertIsNone(decision.media)
                    self.assertIn("分集 ID", decision.rejected[71])
                    self.assertIn("9999", " ".join(decision.evidence))

    def test_source_title_year_and_work_id_are_not_replaced_by_the_table(self):
        for change in ({"file_names": ("Another",)}, {"year": "2019"}, {"nfo_id": 72}):
            with self.subTest(change=change):
                signals = {PATH: replace(self.signals[PATH], **change)}
                self.store.errors["detail", "tv", 72] = "offline cache miss"
                facts = acquire(signals, self.store, Catalog(), orders=table())
                self.assertIsNone(resolve(signals, facts)[PATH].media)

    def test_episode_nfo_is_cross_checked_against_the_destination(self):
        self.store.episodes[71, 2][1].update(name="First Light", year="2024")
        target = dict(
            type="episodedetails",
            tmdb=2002,
            season=2,
            episode=2,
            showtitle="Aurora",
            title="First Light",
            year=2024,
        )
        for change in (
            {},
            {"season": 1},
            {"episode": 1},
            {"tmdb": 1001},
            {"year": 2023},
            {"title": "Other"},
            {"showtitle": "Other"},
        ):
            with self.subTest(change=change):
                rows = {
                    PATH: dict(kind="file", change="new"),
                    PATH[:-3] + "nfo": dict(kind="file", change="new", nfo=dict(target, **change)),
                }
                signals = extract(rows, {}, orders=table())
                self.assertEqual(signals[PATH].episode, 1)
                facts = acquire(signals, self.store, Catalog(), orders=table())
                decision = resolve(signals, facts)[PATH]
                if change:
                    self.assertIsNone(decision.media)
                    self.assertIn("NFO", decision.reason)
                    if "showtitle" in change:
                        aliases = {"Other": dict(title="Aurora", source="verified title card")}
                        facts = acquire(signals, self.store, Catalog(), orders=table(), aliases=aliases)
                        self.assertEqual(resolve(signals, facts)[PATH].media["episode_id"], 2002)
                else:
                    self.assertEqual(decision.media["episode_id"], 2002)

    def test_missing_inconsistent_or_incomplete_target_season_preserves_evidence(self):
        first, second = self.store.episodes[71, 2]
        for items in (
            [],
            [second],
            [first, second, second],
            [dict(first, season=1), second],
            [dict(first, id=2002), second],
            [first, dict(second, runtime=55)],
        ):
            with self.subTest(items=items):
                self.store.episodes[71, 2] = items
                facts = acquire(self.signals, self.store, Catalog(), orders=table())
                decision = resolve(self.signals, facts)[PATH]
                self.assertIsNone(decision.media)
                for detail in ("S01E01", "S02E02", "2002", "edition 2026"):
                    self.assertIn(detail, " ".join(decision.evidence))

    def test_correction_cannot_override_a_release(self):
        correction = dict(kind="tv", id=72, season=1, episode=1, source="other edition")
        facts = acquire(
            self.signals, self.store, Catalog(), orders=table(), corrections={PATH: correction}
        )
        self.assertNotIn(("detail", "tv", 72), self.store.requested)
        self.assertFalse(facts["seasons"])
        self.assertIsNone(resolve(self.signals, facts)[PATH].media)

    def test_a_release_neither_influences_nor_uses_a_duration_cohort(self):
        signals = batch(FOLDER + "/Aurora.S01E{:02}.mkv")
        marked, plain, *_ = signals.values()
        signals[marked.path] = replace(marked, order="dvd")
        work = feature(ident=71, seasons={"1": 4})
        facts = dict(seasons={"71/1": episode_list(1, [41, 42, 43, 44])}, corrections={})
        index = Episodes(signals, facts)
        self.assertIs(index.profile(plain, work, 1), Fit.UNKNOWN)
        index = Episodes({**signals, marked.path: marked}, facts)
        self.assertIs(index.profile(plain, work, 1), Fit.AGREES)
        self.assertIs(index.profile(signals[marked.path], work, 1), Fit.UNKNOWN)
