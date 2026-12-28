"""Exercise batch grouping against the real offline resolver and planner."""

import json
import unittest
from copy import deepcopy

from reelnester import batch_groups, pipeline
from reelnester.catalog import Catalog
from reelnester.quality import POLICY
from reelnester.tree import digest
from tests.test_disc_planner import FILES, ROOT, disc
from tests.test_planner import snapshot
from tests.test_selection import probe

A = "_Incoming/A/Aurora.S01E02.mkv"
B = "_Incoming/B/Aurora.S01E02.mkv"
ARCHIVE = "TV Shows/Aurora (2020)"
OLD = ARCHIVE + "/Season 01/Aurora (2020) - S01E02 [1080p].mkv"
TV = dict(kind="tv", id=17, name="Aurora", year="2020", seasons={"1": 3}, imdb="")
FILM = dict(kind="movie", id=17, name="Aurora", year="2020", runtime=90, imdb="")


def inputs(index, refs, probes=None, streams=None):
    catalog = Catalog()
    if OLD in index["rows"]:
        catalog.add(TV, ARCHIVE)
    facts = dict(
        works={"tv/17": TV},
        seasons={"17/1": [dict(season=1, episode=n, id=n + 50, runtime=45) for n in range(1, 4)]},
        subjects={},
        corrections={
            p: dict(kind="tv" if episode else "movie", id=17, season=1, episode=episode, source="样本")
            for p, episode in refs.items()
        },
    )
    if None in refs.values():
        facts["works"]["movie/17"] = FILM
    bundle = dict(scan_id=index["scan_id"], catalog=catalog.export(), facts=facts, streams=streams or {})
    if probes is not None:
        bundle["quality"] = dict(policy=POLICY, probes=probes, alignments=[])
    return bundle


def members(group):
    return {m["source"]: m for m in group["members"]}


class BatchGroups(unittest.TestCase):
    def groups(self, index, refs, probes=None, streams=None):
        bundle = inputs(index, refs, probes, streams)
        result = pipeline.calculate(index, bundle)
        data = (index, bundle, result.plan, result.review)
        original = deepcopy(data)
        groups = batch_groups.build(*data)
        self.assertEqual(original, data)
        self.assertEqual(json.loads(json.dumps(groups)), groups)
        paths = [m["source"] for g in groups for m in g["members"]]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual(len(groups), len({g["id"] for g in groups}))
        for group in groups:
            self.assertRegex(group["id"], r"^[a-f0-9]{64}$")
            for item in group["members"]:
                entry = result.plan["entries"][item["source"]]
                self.assertEqual(item["status"], entry["status"])
                self.assertEqual(item["target"], entry["target"])
        for p, entry in result.plan["entries"].items():
            if entry["status"] == "review" or entry["target"] != p:
                self.assertIn(p, paths)
        return groups

    def test_selection_with_subtitle_pair_and_archived_winner_or_loser(self):
        idx, sub = (A[:-4] + ".en." + ext for ext in ("idx", "sub"))
        image = A[:-4] + "-poster.jpg"
        index = snapshot(A, idx, sub, image, existing=[OLD, "Movies/Untouched.mkv"])
        for width, winner in [(1280, OLD), (3840, A)]:
            probes = {A: probe(width), OLD: probe()}
            (group,) = self.groups(index, {A: 2}, probes)
            self.assertEqual(group["kind"], "selection")
            self.assertEqual(group["primary"], winner)
            self.assertEqual(group["members"][0]["source"], winner)
            items = members(group)
            self.assertEqual(set(items), {A, OLD, idx, sub, image})
            self.assertEqual(items[A]["external"], [idx, sub])
            for p in (A, OLD):
                self.assertEqual(items[p]["role"], "primary" if p == winner else "candidate")
                self.assertEqual(items[p]["probe"], probes[p])
                self.assertIn("实测画面像素", items[p]["reason"])
            for p in (idx, sub, image):
                self.assertEqual(items[p]["role"], "attachment")
                self.assertEqual(items[p]["status"], items[A]["status"])

    def test_unresolved_versions_keep_archived_candidate_and_missing_or_contradictory_evidence(self):
        index = snapshot(A, existing=[OLD])
        for measured, light, reason in (
            ({}, dict(seconds=2700, width=720), "缺失"),
            (probe(1280), dict(width=720), "首次探测"),
            (probe(seconds=2500), {}, "时长差异"),
        ):
            (group,) = self.groups(index, {A: 2}, {OLD: probe(), A: measured}, {A: light})
            self.assertEqual((group["kind"], group["primary"]), ("conflict", None))
            self.assertEqual((group["work_id"], group["label"]), ("tv/17", "S01E02"))
            items = members(group)
            self.assertEqual(set(items), {A, OLD})
            self.assertEqual({m["role"] for m in items.values()}, {"candidate"})
            self.assertEqual(items[A]["probe"], measured or light)
            self.assertEqual(items[OLD]["probe"], probe())
            self.assertIn(reason, items[A]["reason"])
            if reason == "首次探测":
                self.assertIn("720", " ".join(items[A]["evidence"]))

    def test_without_quality_identical_failures_do_not_join_different_episodes_or_unknowns(self):
        c, d = (p.replace("02", "01") for p in (A, B))
        unknowns = ["_Incoming/A/unknown.mkv", "_Incoming/B/unknown.mkv"]
        groups = self.groups(snapshot(A, B, c, d, *unknowns), {A: 2, B: 2, c: 1, d: 1})
        known = [g for g in groups if g["work_id"] == "tv/17"]
        self.assertEqual([g["label"] for g in known], ["S01E01", "S01E02"])
        self.assertEqual([set(members(g)) for g in known], [{c, d}, {A, B}])
        self.assertTrue(all(g["kind"] == "conflict" for g in known))
        unresolved = [g for g in groups if g["work_id"].startswith("unresolved/")]
        self.assertEqual(len({g["work_id"] for g in unresolved}), len(unknowns))
        self.assertCountEqual([list(members(g)) for g in unresolved], [[p] for p in unknowns])

    def test_episode_cut_type_and_actual_source_spelling_are_distinct(self):
        movie = "_Incoming/Cafe\u0301/Aurora.2020.mkv"
        cut = "_Incoming/Aurora.2020.Directors.Cut.mkv"
        sources = {movie: None, cut: None, A: 2}
        groups = self.groups(snapshot(*sources), sources, {})
        self.assertEqual([g["work_id"] for g in groups], ["movie/17", "movie/17", "tv/17"])
        self.assertEqual(len({g["label"] for g in groups[:2]}), 2)
        self.assertEqual({m["source"] for g in groups for m in g["members"]}, sources.keys())

    def test_unbound_vobsub_stays_together_without_guessing_a_video(self):
        idx = "_Incoming/sub.en.idx"
        sub = "_Incoming/sub.en.sub"
        groups = self.groups(snapshot(idx, sub, A), {A: 2})
        self.assertEqual(len(groups), 2)
        group = next(g for g in groups if idx in members(g))
        self.assertEqual(set(members(group)), {idx, sub})
        self.assertTrue(all(m["role"] == "attachment" for m in group["members"]))

    def test_held_identification_preserves_matching_nfo_and_check(self):
        nfo = A[:-4] + ".nfo"
        index = snapshot(A, nfo)
        index["rows"][nfo]["nfo"] = dict(type="episodedetails", season=1, episode=3, tmdb=53)
        (group,) = self.groups(index, {A: 2})
        items = members(group)
        self.assertEqual(group["kind"], "conflict")
        self.assertTrue(group["work_id"].startswith("unresolved/"))
        self.assertEqual(items[nfo]["role"], "attachment")
        self.assertIn("NFO", items[A]["reason"])
        self.assertIn("TMDB", " ".join(items[A]["evidence"]))
        self.assertEqual({m["status"] for m in items.values()}, {"review"})

    def test_shared_show_and_season_art_is_atomic_but_does_not_collect_unrelated_sources(self):
        folder = "_Incoming/Aurora"
        first, second = (f"{folder}/Season 01/Aurora.S01E0{n}.mkv" for n in (1, 2))
        other = "_Incoming/Other/Aurora.S01E03.mkv"
        copy1, copy2 = (path.replace(folder, "_Incoming/Release") for path in (first, second))
        art = [folder + "/poster.jpg", folder + "/Season 01/banner.jpg"]
        refs = {first: 1, second: 2, copy1: 1, copy2: 2, other: 3}
        probes = {p: probe(1280 if p in (copy1, copy2) else 1920) for p in refs}
        groups = self.groups(snapshot(*refs, *art), refs, probes)
        self.assertEqual(len(groups), 2)
        linked = next(g for g in groups if art[0] in members(g))
        self.assertEqual(set(members(linked)), {first, second, copy1, copy2, *art})
        self.assertIsNone(linked["primary"])
        items = members(linked)
        self.assertEqual({p for p, m in items.items() if m["role"] == "primary"}, {first, second})
        self.assertEqual(items[first]["label"], items[copy1]["label"])
        self.assertNotEqual(items[first]["label"], items[second]["label"])

    def test_disc_remains_whole_with_inactive_member_and_missing_proof(self):
        for held in (False, True):
            index = disc()
            if held:
                index["rows"][ROOT + "/" + FILES[2]]["change"] = "unchanged"
            (group,) = self.groups(index, {})
            self.assertEqual(group["kind"], "disc")
            self.assertEqual(set(members(group)), {ROOT + "/" + f for f in FILES})
            self.assertTrue(all(m["role"] == "disc" for m in group["members"]))
            if held:
                self.assertIn("已有", str(group["members"]))
            else:
                self.assertEqual(group["work_id"], "movie/111")

    def test_group_ids_and_display_order_are_independent_of_plan_id_and_mapping_order(self):
        index = snapshot(A, B, "_Incoming/余.bin")
        bundle = inputs(index, {A: 2, B: 2}, {A: probe(), B: probe(1280)})
        result = pipeline.calculate(index, bundle)
        original = batch_groups.build(index, bundle, result.plan, result.review)
        index["rows"] = dict(reversed(index["rows"].items()))
        plan = dict(
            result.plan, entries=dict(reversed(result.plan["entries"].items())), plan_id=digest(1)
        )
        self.assertEqual(batch_groups.build(index, bundle, plan, result.review), original)

    def test_uncorroborated_file_in_the_destination_cannot_inherit_the_film_identity(self):
        other = ARCHIVE + "/Season 01/Unknown.S01E02.mkv"
        groups = self.groups(snapshot(A, other, existing=[OLD]), {A: 2})
        self.assertEqual(len(groups), 2)
        self.assertEqual(set(members(next(g for g in groups if g["work_id"] == "tv/17"))), {A, OLD})
        self.assertEqual(
            set(members(next(g for g in groups if g["work_id"].startswith("unresolved/")))), {other}
        )

    def test_non_file_and_system_disc_nodes_are_outside_the_action(self):
        for state in ("special", "system"):
            index = disc()
            excluded = ROOT + "/" + FILES[2]
            index["rows"][excluded]["kind" if state == "special" else "change"] = state
            (group,) = self.groups(index, {})
            self.assertNotIn(excluded, members(group))
            self.assertEqual(group["kind"], "disc")
            self.assertEqual(len(group["members"]), len(FILES) - 1)

    def test_id_binds_source_fingerprint_destination_and_measurements(self):
        index = snapshot(A, B)
        bundle = inputs(index, {A: 2, B: 2}, {A: probe(), B: probe(1280)})
        result = pipeline.calculate(index, bundle)

        def key():
            return batch_groups.build(index, bundle, result.plan, result.review)[0]["id"]

        original = key()
        index["rows"][A]["mtime"] += 1
        self.assertNotEqual(key(), original)
        index["rows"][A]["mtime"] -= 1
        bundle["quality"]["probes"][B]["audio"][0]["bitrate"] += 1
        self.assertNotEqual(key(), original)
        bundle["quality"]["probes"][B]["audio"][0]["bitrate"] -= 1
        self.assertEqual(key(), original)
        result.plan["entries"][A]["target"] = "TV Shows/Alternate/Aurora.mkv"
        self.assertNotEqual(key(), original)

    def test_unchanged_subtitle_explains_blocked_upgrade_without_claiming_other_episode(self):
        subtitle = OLD[:-4] + ".en.srt"
        other = OLD.replace("S01E02", "S01E03")
        index = snapshot(A, existing=[OLD, subtitle, other, other[:-4] + ".en.srt"])
        (group,) = self.groups(index, {A: 2}, {A: probe(3840), OLD: probe()})
        self.assertEqual(group["kind"], "conflict")
        items = members(group)
        self.assertEqual(set(items), {A, OLD, subtitle})
        self.assertEqual(items[OLD]["external"], [subtitle])
        self.assertIn("附件", items[A]["reason"])

    def test_unranked_retained_versions_are_visible_without_claiming_a_winner(self):
        streams = {A: probe(1280), B: probe(3840)}
        (group,) = self.groups(snapshot(A, B), {A: 2, B: 2}, streams=streams)
        self.assertIsNone(group["primary"])
        self.assertEqual({m["role"] for m in group["members"]}, {"video"})
        self.assertEqual({m["source"]: m["probe"] for m in group["members"]}, streams)

    def test_media_in_extras_is_not_a_corroborated_incumbent(self):
        extra = ARCHIVE + "/Extras/trailer.S01E02.mkv"
        (group,) = self.groups(snapshot(A, existing=[OLD, extra]), {A: 2})
        self.assertEqual(set(members(group)), {A, OLD})

    def test_shared_film_art_links_different_cuts_without_folding_their_labels(self):
        film = "_Incoming/Aurora/Aurora.2020.mkv"
        cut = film[:-4] + ".Directors.Cut.mkv"
        art = "_Incoming/Aurora/poster.jpg"
        (group,) = self.groups(snapshot(film, cut, art), {film: None, cut: None}, {})
        items = members(group)
        self.assertEqual(set(items), {film, cut, art})
        self.assertNotEqual(items[film]["label"], items[cut]["label"])
        self.assertEqual(items[art]["role"], "attachment")
        self.assertEqual(items[art]["status"], "move")
