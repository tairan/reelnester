"""Whole-disc priority competes only with confirmed, entirely new movie releases."""

import unittest
from copy import deepcopy

from reelnester.catalog import Catalog
from reelnester.projection import project
from reelnester.resolve import Decision
from tests.test_disc_planner import DEST, FILES, NFO, ROOT, WORK, disc, plan
from tests.test_planner import episode, snapshot
from tests.test_selection import probe

KEY = "movie/111"
RULES = dict(schema=1, version="disc-1", preference="original", scope=[KEY], template="inherit")
ANCHOR = ROOT + "/" + FILES[0]
FEATURE = "_Incoming/Rip/Aurora.2020.mkv"
REMUX = "_Incoming/Other/Aurora.2020.REMUX.mkv"
CUT = "_Incoming/Other/Aurora.2020.Directors.Cut.mkv"
CAPTION = FEATURE[:-4] + ".zh.srt"


def build(index, videos=(FEATURE,), *, rules=RULES, probes=None, **kwargs):
    decisions = {p: Decision("已核对片名和年份", WORK) for p in videos}
    return plan(
        index,
        decisions=decisions,
        policy={"rules": rules} if rules else None,
        quality={"policy": "best-v1", "probes": probes or {}},
        **kwargs,
    )


class DiscPreference(unittest.TestCase):
    def assert_blocked(self, index, *args, anchors=(ANCHOR,), **kwargs):
        before, _ = build(index, *args, rules=None, **kwargs)
        result, _ = build(index, *args, **kwargs)
        for anchor in anchors:
            self.assertTrue(result["entries"][anchor]["policy_block"])
        for path, entry in result["entries"].items():
            self.assertNotIn("policy_hold", entry)
            self.assertNotIn("policy_original", entry)
            for field in ("status", "target", "winner", "related", "disc"):
                self.assertEqual(entry.get(field), before["entries"][path].get(field), (path, field))
        self.assertEqual(result["create_dirs"], before["create_dirs"])
        self.assertEqual(result.get("disc_dirs"), before.get("disc_dirs"))
        self.assertEqual(result["selections"].keys(), before["selections"].keys())
        project(index, result)
        return result

    def test_withdraw_every_cut_comparison_and_companion_only_for_a_verified_disc(self):
        videos = [FEATURE, REMUX, CUT]
        loose = [
            *videos,
            CAPTION,
            REMUX[:-4] + ".en.idx",
            REMUX[:-4] + ".en.sub",
            CUT[:-4] + "-poster.png",
            "_Incoming/Rip/movie.nfo",
            "_Incoming/Rip/poster.jpg",
        ]
        empty = "/BDMV/BACKUP/CLIPINF"
        ix = disc(ROOT, *loose, ROOT + "/Extras/Clip.mp4", directories=[ROOT + empty])
        ix["rows"]["_Incoming/Rip/movie.nfo"]["nfo"] = NFO.copy()
        measurements = {FEATURE: probe(3840), REMUX: probe()}
        ordinary, _ = build(ix, videos, rules=None, probes=measurements)
        self.assertEqual(ordinary["entries"][ANCHOR]["status"], "review")
        self.assertEqual(ordinary["entries"][loose[4]]["status"], "duplicate")
        self.assertEqual(set(ordinary["selections"]), {FEATURE})
        unchanged = deepcopy(ix)
        result, review = build(ix, videos, probes=measurements)
        self.assertEqual(ix, unchanged)
        self.assertEqual(build(ix, reversed(videos), probes=measurements)[0], result)
        self.assertEqual(set(review["items"]), set(loose))
        self.assertEqual(result["selections"], {})
        self.assertEqual(result["stats"]["version_members"], 0)
        for p in loose:
            item = result["entries"][p]
            self.assertEqual((item["status"], item["target"], item["policy_hold"]), ("review", p, KEY))
            self.assertFalse({"winner", "related", "media"} & item.keys())
            self.assertIn("原盘优先", "".join(review["items"][p]["evidence"]))
        self.assertIn("已核对片名和年份", review["items"][FEATURE]["evidence"])
        self.assertIn("音轨", review["items"][FEATURE]["check"])
        anchor = result["entries"][ANCHOR]
        self.assertEqual(anchor["policy_original"], KEY)
        self.assertEqual(anchor["disc"]["target_root"], DEST)
        self.assertEqual(result["disc_dirs"][ROOT + empty], DEST + empty)
        for p in anchor["disc"]["members"]:
            self.assertEqual(result["entries"][p]["target"], p.replace(ROOT, DEST))
        self.assertFalse(any(p.startswith("_Review") for p in result["create_dirs"]))

    def test_projection_and_executed_holds_need_no_second_action_or_active_rule(self):
        ix = disc(ROOT, FEATURE, CAPTION)
        result, _ = build(ix)
        after = project(ix, result)
        held = {p: e["policy_hold"] for p, e in result["entries"].items() if "policy_hold" in e}
        self.assertEqual(held, {FEATURE: KEY, CAPTION: KEY})
        catalog = Catalog()
        catalog.add(WORK, DEST)
        for rules in (RULES, None, dict(RULES, scope=["tv/111"])):
            again, review = build(after, rules=rules, policy_holds=held, catalog=catalog)
            self.assertEqual(again["stats"]["proposed_moves"], 0)
            self.assertEqual(again["create_dirs"], [])
            self.assertEqual(set(review["items"]), held.keys())
            for p in held:
                self.assertEqual(again["entries"][p]["policy_hold"], KEY)
                self.assertEqual(review["items"][p]["target"], p)
            self.assertFalse(any("policy_block" in e for e in again["entries"].values()))

    def test_iso_and_numbered_dvd_keep_their_own_structure_with_a_player_template(self):
        stem = "_Incoming/Aurora (2020)"
        image = snapshot(stem + ".iso", stem + ".nfo", FEATURE)
        image["rows"][stem + ".nfo"]["nfo"] = NFO.copy()
        names = ("VIDEO_TS/VIDEO_TS.IFO", "VIDEO_TS/VTS_01_0.IFO", "VIDEO_TS/VTS_01_1.VOB")
        paths = [f"{ROOT}/Disc {n}/{p}" for n in (1, 2) for p in names]
        dvd = snapshot(*paths, ROOT + "/movie.nfo", FEATURE)
        dvd["rows"][ROOT + "/movie.nfo"]["nfo"] = NFO.copy()
        for ix, anchor, count in ((image, stem + ".iso", 2), (dvd, paths[0], 7)):
            with self.subTest(anchor=anchor):
                result, _ = build(ix, rules=dict(RULES, template="plex-v1"))
                self.assertEqual(result["entries"][anchor]["policy_original"], KEY)
                self.assertEqual(result["stats"]["proposed_moves"], count)
                self.assertEqual(result["entries"][FEATURE]["target"], FEATURE)
                self.assertEqual(result["entries"][anchor]["disc"]["target_root"], DEST)
                project(ix, result)

    def test_no_preference_outside_scope_or_without_a_matching_disc_identity(self):
        ix = disc(ROOT, FEATURE, CAPTION)
        ordinary, _ = build(ix, rules=None)
        for rules in (dict(RULES, preference="picture"), dict(RULES, scope=["movie/112", "tv/111"])):
            result, _ = build(ix, rules=rules)
            self.assertEqual(result["entries"], ordinary["entries"])
        del ix["rows"][ROOT + "/movie.nfo"]["nfo"]
        self.assertEqual(build(ix)[0]["entries"], build(ix, rules=None)[0]["entries"])
        standalone, _ = build(disc(), ())
        self.assertNotIn("policy_original", standalone["entries"][ANCHOR])
        ix = snapshot(FEATURE, REMUX)
        ix["rows"][REMUX]["size"] = 10**12
        result, _ = build(ix, [FEATURE, REMUX], probes={FEATURE: probe(3840), REMUX: probe()})
        self.assertEqual(set(result["selections"]), {FEATURE})
        self.assertFalse(any("policy_original" in e for e in result["entries"].values()))

    def test_unverified_or_colliding_disc_does_not_consume_the_ordinary_selection(self):
        for conflict in ("damaged", "partial", "second", "mixed", "year", "member", "owner", "alias"):
            with self.subTest(conflict=conflict):
                other = "_Incoming/Second/Aurora (2020)"
                extra = [other + "/" + p for p in FILES] if conflict in ("second", "mixed") else []
                directories = [DEST.lower()] if conflict == "alias" else []
                ix = disc(ROOT, FEATURE, REMUX, CAPTION, *extra, directories=directories)
                anchors = [ANCHOR]
                options = {}
                if conflict == "damaged":
                    ix["rows"][ANCHOR]["size"] = 0
                elif conflict == "partial":
                    del ix["rows"][ROOT + "/" + FILES[1]]
                elif conflict in ("second", "mixed"):
                    ix["rows"][other + "/movie.nfo"]["nfo"] = NFO.copy()
                    if conflict == "mixed":
                        ix["rows"][other + "/movie.nfo"]["nfo"]["year"] = "2021"
                    anchors.append(other + "/" + FILES[0])
                elif conflict == "year":
                    ix["rows"][ROOT + "/movie.nfo"]["nfo"]["year"] = "2021"
                elif conflict == "member":
                    options["corrections"] = {ROOT + "/" + FILES[2]: {"hold": True}}
                elif conflict == "owner":
                    options["works"] = {"movie/112": dict(WORK, id=112)}
                self.assert_blocked(
                    ix,
                    [FEATURE, REMUX],
                    anchors=anchors,
                    probes={FEATURE: probe(3840), REMUX: probe()},
                    **options,
                )

    def test_existing_or_protected_sources_are_never_withdrawn(self):
        for path in (FEATURE, CAPTION, "_Incoming/Rip/poster.jpg"):
            for change in ("unchanged", "pending", "modified", "moved"):
                with self.subTest(path=path, change=change):
                    ix = disc(ROOT, FEATURE, CAPTION, "_Incoming/Rip/poster.jpg")
                    ix["rows"][path]["change"] = change
                    self.assert_blocked(ix)
        for change in ("system", "pending", "unchanged"):
            ix = disc(ROOT, FEATURE)
            ix["rows"][ROOT + "/" + FILES[2]]["change"] = change
            self.assert_blocked(ix)
        for root in ("Movies/Staging", "_Review/NeedsIdentification"):
            path = root + "/Aurora.2020.mkv"
            self.assert_blocked(disc(ROOT, path), [path])
        self.assert_blocked(disc(DEST, FEATURE), anchors=[DEST + "/" + FILES[0]])

    def test_incumbent_is_protected_even_when_the_incoming_video_wins(self):
        incumbent = DEST + "/Aurora (2020) [1080p].mkv"
        catalog = Catalog()
        catalog.add(WORK, DEST)
        ix = disc(ROOT, FEATURE, existing=[incumbent])
        for width in (1280, 3840):
            result = self.assert_blocked(
                ix, catalog=catalog, probes={FEATURE: probe(width), incumbent: probe()}
            )
            self.assertEqual(next(iter(result["selections"].values()))["incumbents"], [incumbent])

    def test_unresolved_versions_and_vetoed_attachment_block_the_entire_arbitration(self):
        self.assert_blocked(disc(ROOT, FEATURE, REMUX), [FEATURE, REMUX])
        veto = dict(owner=FEATURE, block=True, reason="字幕内容与视频冲突")
        result = self.assert_blocked(
            disc(ROOT, FEATURE, CAPTION), subtitles={"external": {CAPTION: veto}}
        )
        self.assertIn("policy_block", result["entries"][FEATURE])

    def test_same_numbered_series_keeps_its_entire_unrelated_comparison(self):
        a, b = (f"_Incoming/{d}/Aurora.S01E02.mkv" for d in ("A", "B"))
        caption = b[:-4] + ".en.srt"
        ix = disc(ROOT, FEATURE, a, b, caption)
        kwargs = dict(
            decisions={FEATURE: Decision("verified", WORK), a: episode(111), b: episode(111)},
            quality={"probes": {a: probe(3840), b: probe()}},
        )
        ordinary, _ = plan(ix, **kwargs)
        result, _ = plan(ix, **kwargs, policy={"rules": RULES})
        self.assertEqual(result["entries"][ANCHOR]["policy_original"], KEY)
        self.assertEqual(set(result["selections"]), {a})
        self.assertEqual(result["selections"], ordinary["selections"])
        for path in (a, b, caption):
            self.assertEqual(result["entries"][path], ordinary["entries"][path])
        project(ix, result)

    def test_rejected_trial_restores_its_paths_without_undoing_an_independent_movie(self):
        other = "_Incoming/Beacon (2022)"
        rip = "_Incoming/Rip/Beacon.2022.mp4"
        ix = disc(ROOT, FEATURE, rip, *(other + "/" + f for f in FILES))
        ix["rows"][other + "/movie.nfo"]["nfo"] = dict(NFO, title="Beacon", year="2022", tmdb=902)
        second = dict(WORK, name="Beacon", year="2022", id=902)
        result, _ = plan(
            ix,
            decisions={FEATURE: Decision("verified", WORK), rip: Decision("verified", second)},
            policy={"rules": dict(RULES, scope=["*"])},
            quality={"probes": {}},
            corrections={ANCHOR: {"hold": True}},
        )
        entries = result["entries"]
        self.assertIn("policy_block", entries[ANCHOR])
        self.assertEqual(entries[FEATURE]["status"], "move")
        self.assertEqual(entries[other + "/" + FILES[0]]["policy_original"], "movie/902")
        self.assertEqual(entries[rip]["policy_hold"], "movie/902")
        self.assertTrue(all(p.startswith(other + "/") for p in result["disc_dirs"]))
        project(ix, result)
