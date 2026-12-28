"""Synthetic, offline tests for bounded title nominations."""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from reelnester import content, feedback_rules
from reelnester.catalog import Catalog, fingerprint
from reelnester.episodes import Episodes, Missing
from reelnester.pipeline import calculate
from reelnester.research import acquire
from reelnester.resolve import _decide, resolve
from reelnester.signals import extract
from reelnester.tree import digest
from tests.test_planner import snapshot
from tests.test_resolve import MemoryStore, episode_list, feature


def path(n):
    return f"_Incoming/Box/Lantern.S01E{n:02}.mkv"


def fixture(
    *extra,
    aliases=None,
    streams=None,
    nfos=None,
    votes=(1, 2),
    links=(),
    prefix="_Incoming/Box/Lantern",
    orders=None,
    count=4,
    root=None,
):
    def item(n):
        return f"{prefix}.S01E{n:02}.mkv"

    index = snapshot(*(item(n) for n in range(1, count + 1)), *extra, *(nfos or {}))
    index.update(root="/sample", root_inode=21, baseline_fingerprint="library")
    rows = index["rows"]
    if root:
        for p, row in rows.items():
            st = (root / p).stat()
            row.update(inode=st.st_ino, size=st.st_size, mtime=st.st_mtime_ns)
    for a, b in links:
        rows[b].update(rows[a])
    for name, nfo in (nfos or {}).items():
        rows[name]["nfo"] = nfo
    refs = {
        item(n): dict(
            kind="tv",
            id=901,
            season=1,
            episode=n,
            source=f"Episode credits {n}",
            fingerprint=fingerprint(rows[item(n)]),
        )
        for n in votes
    }
    provider = MemoryStore(
        [feature("Beacon", 901, seasons={"1": count})], {(901, 1): episode_list(1, [40] * count)}
    )
    streams = streams or {}
    signals = extract(rows, streams, orders=orders or ())
    facts = acquire(signals, provider, Catalog(), aliases=aliases, corrections=refs, orders=orders)
    bundle = dict(
        scan_id=index["scan_id"], facts=facts, streams=streams, catalog={}, aliases=aliases or {}
    )
    if root:
        bundle["content"] = content.collect(
            index, signals, resolve(signals, facts), Catalog(), root, native=True
        )
    return index, bundle, calculate(index, bundle).plan


class FeedbackRules(unittest.TestCase):
    def test_exact_bounded_alias_never_leaks_into_shared_subjects(self):
        outside = (
            "_Incoming/Other/Lantern.S01E03.mkv",
            "_Incoming/Box/Lantern.S02E03.mkv",
            "_Incoming/Box/Lantern.S01E05.mp4",
            "_Incoming/Box/Lantern.S01E05.1080p.mkv",
            "_Incoming/Box/Lantern.S01E05-E06.mkv",
            "_Incoming/Box/Lantern.[Unrelated].S01E05.mkv",
            "_Incoming/Box/Lantern.S01E05.sample.mkv",
            "_Incoming/Box/Lantern.S01E05.DVD.Order.mkv",
            "_Incoming/Box/Lantern-S01E05.mkv",
            "Books/Lantern.S01E05.mkv",
        )
        index, bundle, plan = fixture(*outside)
        frozen = deepcopy((index, bundle, plan))
        rule = feedback_rules.derive(index, bundle, plan, path(1), {path(4): "manual exception"})
        self.assertEqual((index, bundle, plan), frozen)
        self.assertEqual(rule, json.loads(json.dumps(rule)))
        self.assertFalse(rule["blockers"])
        self.assertEqual(rule["work"], "tv/901")
        self.assertEqual(rule["sources"], bundle["facts"]["corrections"])
        self.assertEqual(set(rule["matches"]), {path(3)})
        self.assertEqual(rule["exceptions"][path(4)]["reason"], "manual exception")
        self.assertEqual(rule["scope"]["pattern"], "Lantern.S01E{episode:02}.mkv")
        self.assertTrue(all(not feedback_rules.in_scope(p, rule["scope"]) for p in outside))
        signals = extract(index["rows"], bundle["streams"])
        facts = bundle["facts"]
        for subject in facts["subjects"].values():
            subject["ids"] = []
        before = resolve(signals, facts)
        original = deepcopy(facts)
        after = resolve(signals, facts, feedback=rule)
        self.assertEqual(facts, original)
        self.assertEqual({p for p in before if before[p] != after[p]}, {path(3)})
        decision = after[path(3)]
        self.assertEqual((decision.media["id"], decision.media["episode_id"]), (901, 1003))
        self.assertIn(rule["version"], " ".join(decision.evidence))
        self.assertNotIn("文件指纹与复核记录一致", decision.evidence)
        self.assertEqual(before, resolve(signals, facts))

    def test_single_or_linked_corrections_cannot_propagate(self):
        for data in (fixture(votes=(1,)), fixture(links=[(path(1), path(2))])):
            index, bundle, _ = data
            rule = feedback_rules.derive(*data, path(1), {})
            self.assertTrue(rule["blockers"])
            signals = extract(index["rows"], bundle["streams"])
            facts = bundle["facts"]
            self.assertEqual(resolve(signals, facts, feedback=rule), resolve(signals, facts))

    def test_rejected_votes_are_visible_and_cannot_be_removed_by_exclusion(self):
        for override in (
            {"id": 902},
            {"episode": 4},
            {"season": 2},
            {"source": " "},
            {"fingerprint": "stale"},
            {"hold": True},
        ):
            with self.subTest(override=override):
                index, bundle, plan = fixture(votes=(1, 2, 3))
                bundle["facts"]["corrections"][path(3)].update(override)
                rule = feedback_rules.derive(index, bundle, plan, path(1), {})
                self.assertIn(path(3), [b["source"] for b in rule["blockers"]])
                with self.assertRaises(ValueError):
                    feedback_rules.derive(index, bundle, plan, path(1), {path(3): "ignore"})

    def test_invalid_exclusions_and_non_correction_seed(self):
        data = fixture()
        for excluded in ({path(3): " "}, {path(1): "source"}, {path(9): "missing"}):
            with self.assertRaises(ValueError):
                feedback_rules.derive(*data, path(1), excluded)
        with self.assertRaises(ValueError):
            feedback_rules.derive(*data, path(3), {})

    def test_existing_alias_and_failing_search_cannot_be_overwritten(self):
        for overrides in (
            {"errors": [[["search"], "failed"]]},
            {"truncated": True},
            {"crowded": True},
            {"refs": {"Lantern": {"title": "Other", "source": "local"}}},
        ):
            with self.subTest(overrides=overrides):
                index, bundle, plan = fixture()
                for subject in bundle["facts"]["subjects"].values():
                    subject.update(overrides)
                rule = feedback_rules.derive(index, bundle, plan, path(1), {})
                self.assertTrue(rule["blockers"])
                self.assertNotIn(path(3), rule["matches"])

    def test_duration_and_competing_missing_details_still_veto_a_nomination(self):
        rule = feedback_rules.derive(*fixture(), path(1), {})
        self.assertIn(path(3), rule["matches"])
        for case in ("duration", "missing"):
            with self.subTest(case=case):
                streams = {path(3): dict(seconds=300)} if case == "duration" else {}
                index, bundle, _ = fixture(streams=streams)
                facts = bundle["facts"]
                signals = extract(index["rows"], streams)
                sig = signals[path(3)]
                subject, _ = feedback_rules.nomination(sig, facts, rule)
                if case == "missing":
                    for original in facts["subjects"].values():
                        original["ids"].append(902)
                    subject["ids"].append(902)
                # Keep checking the underlying resolver's rejection, even though
                # v2 filters failed trials before publishing the match list.
                trial = _decide(sig, facts, Episodes(signals, facts), nominated=subject)
                self.assertIsNone(trial.media)
                self.assertIn(901 if case == "duration" else 902, trial.rejected)
                if case == "duration":
                    self.assertIn("300 秒", " ".join(trial.evidence))
                else:
                    self.assertEqual(trial.rejected[902], Missing.WORK)
                plan = calculate(index, bundle).plan
                checked = feedback_rules.derive(index, bundle, plan, path(1), {})
                self.assertNotIn(path(3), checked["matches"])
                self.assertIn(
                    "时长" if case == "duration" else "tv/902", checked["exceptions"][path(3)]["reason"]
                )
                if case == "missing":
                    self.assertIn("详情", checked["exceptions"][path(3)]["reason"])
                before = resolve(signals, facts)[path(3)]
                for candidate in (rule, checked):
                    decisions = resolve(signals, facts, feedback=candidate)
                    self.assertIsNone(decisions[path(3)].media)
                    self.assertIn(901 if case == "duration" else 902, decisions[path(3)].rejected)
                    self.assertEqual(decisions[path(3)], before)

    def test_other_ids_remain_competitors_after_an_ordinary_title_rejection(self):
        for ids in ([902], [901, 902], [901], []):
            with self.subTest(ids=ids):
                index, bundle, _ = fixture(nfos={path(3)[:-4] + ".nfo": dict(type="tvshow", year=2020)})
                facts = bundle["facts"]
                signals = extract(index["rows"], {})
                facts["subjects"][digest(signals[path(3)].key)]["ids"] = ids
                facts["works"]["tv/902"] = feature("Another", 902, seasons={"1": 4})
                plan = calculate(index, bundle).plan
                rule = feedback_rules.derive(index, bundle, plan, path(1), {})
                self.assertFalse(rule["blockers"])
                self.assertIn(path(4), rule["matches"])
                before = resolve(signals, facts)
                after = resolve(signals, facts, feedback=rule)
                if 902 in ids:
                    self.assertIn("片名", before[path(3)].rejected[902])
                    self.assertNotIn(path(3), rule["matches"])
                    self.assertIn("tv/902", rule["exceptions"][path(3)]["reason"])
                    self.assertEqual(before[path(3)], after[path(3)])
                else:
                    self.assertIn(path(3), rule["matches"])
                    self.assertEqual(after[path(3)].media["id"], 901)

    def test_v2_requires_an_exact_verified_episode_before_listing_a_match(self):
        index, bundle, plan = fixture(
            path(5),
            path(6),
            nfos={
                path(3)[:-4] + ".nfo": dict(type="episodedetails", tmdb=7744),
                path(6)[:-4] + ".nfo": dict(type="episodedetails", episode=1),
            },
        )
        rule = feedback_rules.derive(index, bundle, plan, path(1), {})
        self.assertEqual(set(rule["matches"]), {path(4)})
        self.assertIn("NFO", rule["exceptions"][path(3)]["reason"])
        self.assertIn("范围", rule["exceptions"][path(5)]["reason"])
        self.assertIn("NFO", rule["exceptions"][path(6)]["reason"])
        self.assertEqual(rule["version"], "tv-alias-v2")
        feedback = dict(
            rule=rule, exclude={}, base_plan_id=plan["plan_id"], base_evidence_id=plan["evidence_id"]
        )
        after = calculate(index, dict(bundle, feedback=feedback)).plan
        changed = {p for p, entry in plan["entries"].items() if after["entries"][p] != entry}
        self.assertEqual(changed, {path(4)})

    def test_training_rechecks_work_year_and_titles_bypassed_by_direct_review(self):
        for nfo in (dict(type="tvshow", year=2019), dict(type="tvshow", title="Unrelated")):
            with self.subTest(nfo=nfo):
                data = fixture(nfos={path(2)[:-4] + ".nfo": nfo})
                self.assertEqual(data[2]["entries"][path(2)]["status"], "move")
                rule = feedback_rules.derive(*data, path(1), {})
                self.assertIn(path(2), [b["source"] for b in rule["blockers"]])

    def test_active_exceptions_are_distinct_from_automatic_ones(self):
        sidecar = path(4)[:-4] + ".nfo"
        for nfo in (dict(type="tvshow", year=2019), dict(type="tvshow", title="Unrelated")):
            with self.subTest(nfo=nfo):
                data = fixture(nfos={sidecar: nfo})
                rule = feedback_rules.derive(*data, path(1), {path(3): "intentionally held"})
                self.assertFalse(rule["blockers"])
                self.assertFalse(rule["matches"])
                self.assertTrue(rule["exceptions"][path(3)]["manual"])
                self.assertFalse(rule["exceptions"][path(4)]["manual"])

    def test_resolved_titles_and_other_versions_are_not_feedback_targets(self):
        alias = {"Lantern": dict(title="Beacon", year="2020", source="show credits")}
        for data in (
            fixture(aliases=alias),
            fixture(links=[(path(3), path(4))]),
            fixture(path(3)[:-4] + ".mp4", path(4) + ".part"),
        ):
            rule = feedback_rules.derive(*data, path(1), {})
            self.assertFalse(rule["matches"])
            self.assertEqual(set(rule["exceptions"]), {path(3), path(4)})

    def test_hold_and_dissenting_container_cannot_be_filtered_out(self):
        for other in (path(3), path(3)[:-4] + ".mp4"):
            with self.subTest(other=other):
                data = fixture(*([other] if other != path(3) else []))
                ref = dict(fingerprint=fingerprint(data[0]["rows"][other]), source="new evidence")
                ref.update(
                    dict(hold=True) if other == path(3) else dict(kind="tv", id=902, season=1, episode=3)
                )
                data[1]["facts"]["corrections"][other] = ref
                rule = feedback_rules.derive(*data, path(1), {})
                self.assertTrue(rule["blockers"])

    def test_wrong_final_episode_id_and_missing_identity_never_count(self):
        for status in ("move", "review"):
            data = fixture()
            entry = data[2]["entries"][path(2)]
            entry.update(status=status)
            if status == "move":
                entry["media"]["episode_id"] = 123456
            rule = feedback_rules.derive(*data, path(1), {})
            self.assertTrue(rule["blockers"])
            self.assertNotIn(path(2), rule["sources"])

    def test_an_alias_cannot_break_a_tie_between_valid_works(self):
        index, bundle, plan = fixture()
        facts = bundle["facts"]
        for ident in (902, 903):
            facts["works"][f"tv/{ident}"] = feature("Lantern", ident, seasons={"1": 4})
            facts["seasons"][f"{ident}/1"] = episode_list(1, [40] * 4)
        for subject in facts["subjects"].values():
            subject["ids"] = [902, 903]
        rule = feedback_rules.derive(index, bundle, plan, path(1), {})
        decisions = resolve(extract(index["rows"], {}), facts, feedback=rule)
        self.assertIsNone(decisions[path(3)].media)
        self.assertIn("多个候选", decisions[path(3)].reason)
        self.assertFalse(rule["matches"])
        for label in ("tv/902", "tv/903"):
            self.assertIn(label, rule["exceptions"][path(3)]["reason"])
            self.assertIn(label, next(b["reason"] for b in rule["blockers"] if b["source"] == path(1)))

    def test_order_table_applies_even_without_a_marker_in_the_filename(self):
        table = dict(
            id=901,
            folder="_Incoming/Box",
            order="dvd",
            source="dvd sleeve",
            episodes=[dict(season=1, episode=1, episode_id=1001, **{"from": "S01E01"})],
        )
        rule = feedback_rules.derive(*fixture(orders=[table]), path(1), {})
        self.assertTrue(rule["blockers"])
        self.assertFalse(rule["matches"])

    def test_unsafe_release_paths_never_become_aliases(self):
        for prefix in (
            "_Incoming/Extras.1080p.WEB-DL/Box/Lantern",
            "_Incoming/花絮/Box/Lantern",
            "_Incoming/Box.aria2/Lantern",
            "_Incoming/Box/Season 02/Lantern",
            "_Incoming/Box/DVD Order/Lantern",
            "_Incoming/Box/Lantern[Other]",
            "_Incoming/Box/Series",
        ):
            with self.subTest(prefix=prefix):
                data = fixture(prefix=prefix)
                rule = feedback_rules.derive(*data, prefix + ".S01E01.mkv", {})
                self.assertTrue(rule["blockers"])
                self.assertFalse(rule["matches"])
        for prefix in ("TV Shows/Bonus/Bonus", "_Incoming/Box/Extra.Time"):
            with self.subTest(prefix=prefix):
                data = fixture(prefix=prefix)
                rule = feedback_rules.derive(*data, prefix + ".S01E01.mkv", {})
                self.assertFalse(rule["blockers"])
                self.assertEqual(len(rule["matches"]), 2)

    def test_extra_numbering_and_non_regular_seasons_cannot_define_a_pattern(self):
        for title in (
            "Lantern.S00E01",
            "Lantern.S01E00",
            "Lantern.S01E01-E02",
            "Lantern.S01.S01E01",
            "Lantern.1x02.S01E01",
            "Lantern.E01",
            "Lantern.S01E01.1080p",
        ):
            with self.subTest(title=title):
                episode = f"_Incoming/Box/{title}.mkv"
                index, bundle, plan = fixture(episode)
                bundle["facts"]["corrections"][episode] = dict(
                    bundle["facts"]["corrections"][path(1)],
                    fingerprint=fingerprint(index["rows"][episode]),
                )
                with self.assertRaises(ValueError):
                    feedback_rules.derive(index, bundle, plan, episode, {})

    def test_hold_reason_survives_absent_retrieval(self):
        data = fixture(nfos={path(3)[:-4] + ".nfo": dict(type="tvshow", year=2020)})
        index, bundle, _ = data
        facts = bundle["facts"]
        facts["corrections"][path(3)] = dict(
            hold=True, source="do not move", fingerprint=fingerprint(index["rows"][path(3)])
        )
        facts["subjects"] = {k: s for k, s in facts["subjects"].items() if not s["year"]}
        rule = feedback_rules.derive(*data, path(1), {})
        self.assertIn("保留", rule["exceptions"][path(3)]["reason"])

    def test_automatic_exclusion_does_not_hide_a_dissenting_link(self):
        other = path(3)[:-4] + ".mp4"
        data = fixture(other, links=[(path(3), other)])
        data[1]["facts"]["corrections"][other] = dict(
            kind="tv",
            id=902,
            season=1,
            episode=3,
            source="other credits",
            fingerprint=fingerprint(data[0]["rows"][other]),
        )
        rule = feedback_rules.derive(*data, path(1), {})
        self.assertIn(other, [b["source"] for b in rule["blockers"]])

    def test_byte_copies_cannot_vote_or_be_nominated_as_different_episodes(self):
        for left, right in ((2, 3), (2, 5), (4, 5)):
            with self.subTest(pair=(left, right)):
                a, b = path(left), path(right)
                with TemporaryDirectory() as folder:
                    root = Path(folder).resolve()
                    (root / a).parent.mkdir(parents=True)
                    for n in range(1, 6):
                        (root / path(n)).write_bytes(b"x" * n)
                    copyfile(root / a, root / b)
                    index, bundle, plan = fixture(votes=(2, 3), count=5, root=root)
                self.assertNotEqual(index["rows"][a]["inode"], index["rows"][b]["inode"])
                self.assertEqual(plan["content"]["pairs"][0]["file"], "identical")
                self.assertEqual(plan["content"]["digests"][a], plan["content"]["digests"][b])
                old = deepcopy((index, bundle, plan))
                rule = feedback_rules.derive(index, bundle, plan, path(2), {})
                self.assertEqual((index, bundle, plan), old)
                self.assertTrue(rule["blockers"])
                for p in (a, b):
                    self.assertNotIn(p, rule["sources"])
                    self.assertNotIn(p, rule["matches"])
                    self.assertIn("SHA-256", rule["exceptions"][p]["reason"])

    def test_unrelated_and_unknown_digests_do_not_create_episodes_in_conflict(self):
        other = "_Incoming/Box/Other.S01E01.mkv"
        for unknown in ("", None, "not-a-digest", "G" * 64):
            with self.subTest(unknown=unknown):
                index, bundle, plan = fixture(other)
                plan["content"] = dict(
                    digests={path(1): unknown, path(2): unknown, path(3): "a" * 64, other: "a" * 64}
                )
                rule = feedback_rules.derive(index, bundle, plan, path(1), {})
                self.assertFalse(rule["blockers"])
                self.assertEqual(set(rule["matches"]), {path(3), path(4)})

    def test_same_scope_archived_copy_is_evidence_even_when_not_a_signal(self):
        prefix = "TV Shows/Box/Lantern"
        index, bundle, _ = fixture(prefix=prefix, count=5)
        target = prefix + ".S01E04.mkv"
        stable = prefix + ".S01E05.mkv"
        index["rows"][stable]["change"] = "unchanged"
        self.assertNotIn(stable, extract(index["rows"], {}))
        plan = calculate(index, bundle).plan
        plan["content"] = dict(digests={target: "a" * 64, stable: "a" * 64})
        rule = feedback_rules.derive(index, bundle, plan, prefix + ".S01E01.mkv", {})
        self.assertNotIn(target, rule["matches"])
        self.assertIn(target, [b["source"] for b in rule["blockers"]])
