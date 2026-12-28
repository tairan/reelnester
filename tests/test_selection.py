"""Contracts for one primary per verified cut, with no deletion or overwrite."""

import unittest
from copy import deepcopy
from itertools import permutations

from reelnester.catalog import Catalog
from reelnester.planner import plan_library
from reelnester.projection import project, validate
from reelnester.resolve import Decision
from reelnester.signals import extract
from tests.test_planner import episode, snapshot


def probe(width=1920, seconds=2700, rate=5000000, tracks=1, **values):
    return dict(
        dict(
            width=width,
            height=width * 9 // 16,
            codec="hevc",
            bit_depth=10,
            hdr="SDR",
            seconds=seconds,
            video_bitrate=rate,
            bitrate=rate + 192000 * tracks,
            audio=[dict(codec="aac", channels=2, language="und", bitrate=192000) for _ in range(tracks)],
            subtitles=[],
        ),
        **values,
    )


def build(ix, probes, *, matches=None, catalog=None, streams=None):
    signals = extract(ix["rows"], probes if streams is None else streams)
    decisions = {p: episode() for p in signals} if matches is None else matches
    return plan_library(
        ix, signals, decisions, catalog or Catalog(), quality={"policy": "best-v1", "probes": probes}
    )


class SelectionTests(unittest.TestCase):
    a = "_Incoming/A/Aurora.S01E02.mkv"
    b = "_Incoming/B/Aurora.S01E02.mkv"
    root = "TV Shows/Aurora (2020)"
    stable = root + "/Season 01/Aurora (2020) - S01E02 [1080p].mkv"

    def setUp(self):
        self.catalog = Catalog()
        self.catalog.add(episode().media, self.root)

    def test_rank_quality_and_preserve_every_source(self):
        ix = snapshot(self.a, self.b)
        for better, other in [
            (probe(3840), probe()),
            (probe(tracks=2), probe()),
            (probe(rate=8000000), probe(rate=4000000)),
            (probe(hdr="PQ"), probe()),
            (probe(bit_depth=10), probe(bit_depth=8)),
        ]:
            for primary, second in ((self.a, self.b), (self.b, self.a)):
                plan, review = build(ix, {primary: better, second: other})
                self.assertFalse(review["items"])
                self.assertEqual(set(plan["selections"]), {primary})
                self.assertEqual(plan["entries"][primary]["status"], "move")
                duplicate = plan["entries"][second]
                self.assertEqual(duplicate["status"], "duplicate")
                self.assertEqual(duplicate["winner"], primary)
                self.assertTrue(duplicate["target"].startswith("_Review/Duplicates/"))
                after = project(ix, plan)
                self.assertEqual(
                    after["rows"][duplicate["target"]]["inode"], ix["rows"][second]["inode"]
                )
                self.assertEqual(build(after, {})[0]["stats"]["proposed_moves"], 0)

    def test_incomplete_or_conflicting_evidence_holds_entire_group(self):
        ix = snapshot(self.a, self.b)
        for unknown in ({}, probe(seconds=2450), probe(audio=[]), probe(width=0), probe(codec="")):
            plan, review = build(ix, {self.a: probe(), self.b: unknown})
            self.assertFalse(plan["selections"])
            self.assertEqual(set(review["items"]), {self.a, self.b})
        plan, review = build(ix, {self.a: probe(), self.b: probe(3840)}, streams={self.b: probe()})
        self.assertFalse(plan["selections"])
        self.assertEqual(len(review["items"]), 2)

    def test_existing_wins_tie_and_an_upgrade_does_not_reuse_occupied_name(self):
        ix = snapshot(self.a, existing=[self.stable])
        for quality, winner in (
            (probe(), self.stable),
            (probe(1280), self.stable),
            (probe(rate=8000000), self.a),
        ):
            plan, review = build(ix, {self.a: quality, self.stable: probe()}, catalog=self.catalog)
            self.assertFalse(review["items"])
            self.assertEqual(set(plan["selections"]), {winner})
            self.assertEqual(plan["selections"][winner]["incumbents"], [self.stable])
            if winner == self.a:
                self.assertNotEqual(plan["entries"][winner]["target"], self.stable)
            project(ix, plan)

    def test_equal_sizes_and_probes_preserve_both_files_without_claiming_identity(self):
        ix = snapshot(self.a, existing=[self.stable])
        plan, _ = build(ix, {self.a: probe(), self.stable: probe()}, catalog=self.catalog)
        self.assertIn("未判定内容相同", plan["selections"][self.stable]["reason"])
        self.assertEqual(plan["entries"][self.a]["status"], "duplicate")
        after = project(ix, plan)["rows"]
        for path in (self.a, self.stable):
            target = plan["entries"][path]["target"]
            self.assertEqual(after[target]["inode"], ix["rows"][path]["inode"])

    def test_ambiguous_or_attached_incumbent_cannot_be_displaced(self):
        for existing in (
            [self.stable, self.stable[:-4] + ".en.srt"],
            [self.root + "/Extras/x.S01E02.mkv"],
        ):
            ix = snapshot(self.a, existing=existing)
            plan, review = build(ix, {self.a: probe(3840), existing[0]: probe()}, catalog=self.catalog)
            self.assertIn(self.a, review["items"])
            self.assertTrue(all(plan["entries"][p]["target"] == p for p in existing))

    def test_clip_and_director_cut_are_never_folded_into_main_feature(self):
        title = dict(id=3, kind="movie", name="Aurora", year="2020", season=None, episode=None)
        movie = "_Incoming/Aurora.2020.mkv"
        other = "_Incoming/Aurora.2020.Directors.Cut.mkv"
        sample = "_Incoming/Aurora.sample.mkv"
        ix = snapshot(movie, other, sample)
        plan, review = build(
            ix,
            {},
            matches={
                movie: Decision("verified", title),
                other: Decision("verified", title),
                sample: Decision("样片或花絮"),
            },
        )
        self.assertFalse(plan["selections"])
        self.assertEqual(plan["stats"]["files_by_status"], {"move": 2, "review": 1})
        self.assertEqual(set(review["items"]), {sample})

    def test_no_orphan_loser_or_unrelated_primary(self):
        ix = snapshot(self.a, self.b, existing=["Movies/Stable/film.mkv"])
        plan, _ = build(ix, {self.a: probe(3840), self.b: probe()})
        for patch in (
            dict(winner=self.b),
            dict(winner="Movies/Stable/film.mkv"),
            dict(target="Movies/X.mkv"),
        ):
            bad = deepcopy(plan)
            bad["entries"][self.b].update(patch)
            with self.assertRaises(ValueError):
                validate(ix, bad)
        bad = deepcopy(plan)
        bad["selections"].clear()
        with self.assertRaises(ValueError):
            validate(ix, bad)

    def test_archived_cuts_stay_separate_and_can_be_upgraded_again(self):
        title = dict(id=3, kind="movie", name="Aurora", year="2020", season=None, episode=None)
        catalog = Catalog()
        catalog.add(title, "Movies/Aurora (2020)")
        ordinary = "_Incoming/Aurora.2020.mkv"
        for tag, custom, expected in (
            ("Directors.Cut", "", "director cut"),
            ("Director.Cut", "", "director cut"),
            ("HDR.REMUX", "Festival Edition", "festival edition"),
            ("HDR", "特别放映版", "特别放映版"),
            ("Custom", "Extended Festival Edition", "extended festival edition"),
            ("Custom", "HDR", "hdr"),
            ("Custom", "加长版", "extended"),
            ("Directors.Cut", "加长版", "extended"),
        ):
            with self.subTest(tag=tag):
                src = "_Incoming/Aurora.2020." + tag + ".mkv"
                ref = Decision("verified", dict(title, edition=custom))
                initial, _ = build(snapshot(src), {src: probe()}, matches={src: ref})
                archived = initial["entries"][src]["target"]
                ix = snapshot(ordinary, existing=[archived])
                plan, review = build(
                    ix,
                    {ordinary: probe(3840), archived: probe()},
                    matches={ordinary: Decision("verified", title)},
                    catalog=catalog,
                )
                self.assertFalse(review["items"])
                self.assertFalse(plan["selections"])
                self.assertEqual(plan["entries"][archived]["target"], archived)
                # A new release of this exact cut can replace its own archived version.
                upgrade, _ = build(
                    snapshot(src, existing=[archived]),
                    {src: probe(rate=8000000), archived: probe()},
                    matches={src: ref},
                    catalog=catalog,
                )
                self.assertEqual(upgrade["selections"][src]["edition"], expected)
                if custom == "Festival Edition":
                    forged = deepcopy(upgrade)
                    forged["selections"][src]["edition"] = ""
                    forged["entries"][src]["media"].pop("edition")
                    with self.assertRaisesRegex(ValueError, "different cut"):
                        validate(snapshot(src, existing=[archived]), forged)
                tagged = upgrade["entries"][src]["target"]
                self.assertIn("[main-", tagged)
                next_plan, _ = build(
                    snapshot(src, existing=[tagged]),
                    {src: probe(), tagged: probe(rate=8000000)},
                    matches={src: ref},
                    catalog=catalog,
                )
                self.assertEqual(next_plan["selections"][tagged]["edition"], expected)

    def test_archived_technical_labels_do_not_change_the_cut(self):
        title = dict(id=3, kind="movie", name="Aurora", year="2020", season=None, episode=None)
        catalog = Catalog()
        catalog.add(title, "Movies/Aurora (2020)")
        for tag, source, cut in (
            ("加长版", "Extended", "extended"),
            ("导演剪辑版", "Directors.Cut", "director cut"),
            ("终极剪辑版", "Final.Cut", "final cut"),
            ("院线版", "Theatrical", "theatrical"),
            ("DiReCtOr CuT", "Director.Cut", "director cut"),
            ("国语", "SDR", ""),
        ):
            src = f"_Incoming/Aurora.2020.{source}.mkv"
            labels = ((tag, "1080P"), *permutations((tag, "1080P", "hDr10+")))
            for tokens in labels:
                with self.subTest(tag=tag, tokens=tokens):
                    suffix = " ".join(f"[{token}]" for token in tokens)
                    previous = f"Movies/Aurora (2020)/Aurora (2020) {suffix}.mp4"
                    ix = snapshot(src, existing=[previous])
                    plan, review = build(
                        ix,
                        {src: probe(3840), previous: probe()},
                        matches={src: Decision("verified", title)},
                        catalog=catalog,
                    )
                    self.assertFalse(review["items"])
                    self.assertEqual(set(plan["selections"]), {src})
                    self.assertEqual(plan["selections"][src]["edition"], cut)
                    self.assertEqual(plan["entries"][previous]["status"], "duplicate")

    def test_reused_source_path_allocates_stable_copy_and_subtitle_names(self):
        sub = self.a[:-4] + ".en.srt"
        existing = [self.stable]
        for _ in range(3):
            ix = snapshot(self.a, sub, existing=existing)
            tech = {self.a: probe(1280), self.stable: probe()}
            plan, review = build(ix, tech, catalog=self.catalog)
            self.assertFalse(review["items"])
            self.assertEqual(build(ix, tech, catalog=self.catalog)[0], plan)
            item, sidecar = (plan["entries"][p] for p in (self.a, sub))
            self.assertEqual((item["status"], sidecar["status"]), ("duplicate", "duplicate"))
            self.assertNotIn(item["target"], existing)
            self.assertEqual(sidecar["target"], item["target"][:-4] + ".en.srt")
            self.assertTrue(all(plan["entries"][p]["target"] == p for p in existing))
            self.assertEqual(
                build(project(ix, plan), {}, catalog=self.catalog)[0]["stats"]["proposed_moves"], 0
            )
            existing.extend((item["target"], sidecar["target"]))

    def test_existing_copy_sidecar_reserves_its_tag_even_without_the_video(self):
        sub = self.a[:-4] + ".en.srt"
        tech = {self.a: probe(1280), self.stable: probe()}
        initial, _ = build(snapshot(self.a, existing=[self.stable]), tech, catalog=self.catalog)
        old = initial["entries"][self.a]["target"]
        folder, _, name = old.rpartition("/")
        for occupied in (
            old[:-4] + ".EN.SRT",
            old[:-4] + ".nfo",
            old[:-4] + "-poster.jpg",
            folder + "/Subs/" + name[:-4] + ".en.srt",
        ):
            with self.subTest(occupied=occupied):
                ix = snapshot(self.a, sub, existing=[self.stable, occupied])
                plan, review = build(ix, tech, catalog=self.catalog)
                self.assertFalse(review["items"])
                self.assertEqual(plan["entries"][occupied]["target"], occupied)
                target = plan["entries"][self.a]["target"]
                self.assertNotEqual(target, old)
                self.assertEqual(plan["entries"][sub]["target"], target[:-4] + ".en.srt")

    def test_same_name_upgrade_reserves_in_use_primary_and_copy_tags(self):
        tech = {self.a: probe(rate=8000000), self.stable: probe()}
        initial, _ = build(snapshot(self.a, existing=[self.stable]), tech, catalog=self.catalog)
        main = initial["entries"][self.a]["target"]
        saved = initial["entries"][self.stable]["target"]
        sub = self.a[:-4] + ".en.srt"
        ix = snapshot(self.a, sub, existing=[self.stable, main, saved])
        plan, review = build(ix, dict(tech, **{main: probe()}), catalog=self.catalog)
        self.assertFalse(review["items"])
        self.assertEqual(set(plan["selections"]), {self.a})
        target = plan["entries"][self.a]["target"]
        self.assertNotIn(target, ix["rows"])
        self.assertIn("[main-", target)
        self.assertEqual(plan["entries"][sub]["target"], target[:-4] + ".en.srt")
        self.assertEqual(plan["entries"][saved]["target"], saved)
        self.assertNotEqual(plan["entries"][self.stable]["target"], saved)

    def test_version_bound_subtitle_follows_its_own_copy(self):
        sub = self.b[:-4] + ".en.srt"
        ix = snapshot(self.a, self.b, sub)
        plan, review = build(ix, {self.a: probe(3840), self.b: probe()})
        self.assertFalse(review["items"])
        companion = plan["entries"][sub]
        self.assertEqual(companion["status"], "duplicate")
        self.assertEqual(companion["related"], self.b)
        self.assertEqual(companion["target"], plan["entries"][self.b]["target"][:-4] + ".en.srt")

    def test_blocked_destination_reverts_whole_group(self):
        ix = snapshot(self.a, self.b, existing=["_Review/Duplicates"])
        plan, review = build(ix, {self.a: probe(3840), self.b: probe()})
        self.assertFalse(plan["selections"])
        self.assertEqual(set(review["items"]), {self.a, self.b})
        self.assertNotIn("duplicate", plan["stats"]["files_by_status"])

    def test_blocked_companion_reverts_only_its_version_group(self):
        c, d = (p.replace("E02", "E03") for p in (self.a, self.b))
        untouched = d[:-4] + ".en.srt"
        matches = {self.a: episode(), self.b: episode(), c: episode(n=3), d: episode(n=3)}
        tech = {self.a: probe(3840), self.b: probe(1280), c: probe(), d: probe(1280)}
        bound = [self.a[:-4] + ".zh.ass", self.b[:-4] + "-thumb.jpg", "_Incoming/A/poster.jpg"]
        blocked = "_Review/Duplicates/" + self.root + "/Season 01/Subs"
        sub = "_Incoming/B/Subs/Aurora.S01E02.en.srt"
        for case, files, occupied, incumbent in (
            ("parent", [sub], [blocked], probe()),
            ("length", [self.b[:-4] + ".en" * 72 + ".srt"], [], probe()),
            ("collision", [self.a[:-4] + suffix for suffix in (".en.srt", "-en.srt")], [], probe()),
            ("directory alias", [sub, "_Incoming/A/subs/Aurora.S01E02.en.srt"], [], probe(3840)),
        ):
            with self.subTest(case=case):
                tech[self.stable] = incumbent
                pending = [self.a, self.b, *bound, *files]
                ix = snapshot(*pending, c, d, untouched, existing=[self.stable, *occupied])
                plan, review = build(ix, tech, matches=matches, catalog=self.catalog)
                self.assertEqual(set(plan["selections"]), {c})
                self.assertEqual(set(review["items"]), set(pending))
                self.assertEqual(plan["entries"][self.stable]["target"], self.stable)
                self.assertEqual(plan["entries"][untouched]["related"], d)
                self.assertEqual(plan["entries"][untouched]["status"], "duplicate")
                self.assertEqual(build(ix, tech, matches=matches, catalog=self.catalog)[0], plan)
                after = project(ix, plan)
                self.assertEqual(build(after, {}, catalog=self.catalog)[0]["stats"]["proposed_moves"], 0)

    def test_companion_conflict_without_selection_does_not_hold_independent_versions(self):
        subs = [self.a[:-4] + suffix for suffix in (".en.srt", "-en.srt")]
        ix = snapshot(self.a, self.b, *subs)
        signals = extract(ix["rows"], {self.a: probe(3840), self.b: probe()})
        plan, review = plan_library(ix, signals, {p: episode() for p in signals}, self.catalog)
        self.assertNotIn("selections", plan)
        self.assertEqual(plan["stats"]["videos_by_status"], {"move": 2})
        self.assertEqual(set(review["items"]), set(subs))

    def test_ambiguous_subtitle_does_not_invalidate_a_confirmed_selection(self):
        other = self.a[:-4] + ".mp4"
        sub = self.a[:-4] + ".en.srt"
        ix = snapshot(self.a, other, sub)
        plan, review = build(ix, {self.a: probe(3840), other: probe()})
        self.assertEqual(set(plan["selections"]), {self.a})
        self.assertEqual(set(review["items"]), {sub})
