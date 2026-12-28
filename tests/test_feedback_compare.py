"""Frozen-plan tests for correction holdouts, changes and attribution."""

import unittest
from copy import deepcopy

from reelnester import feedback_compare, feedback_rules, pipeline
from reelnester.catalog import fingerprint
from tests.test_feedback_rules import fixture, path

FOLDER = "_Incoming/Name"
TRAIN, SECOND, HIT, EXTRA = [f"{FOLDER}/Lantern.S01E{i:02}.mkv" for i in range(1, 5)]
NEGATIVE = "_Incoming/Elsewhere/Lantern.S01E05.mkv"
OTHER = "_Incoming/Other.S01E01.mkv"
SIDE = HIT.replace(".mkv", ".en.srt")


def expected(episode=3, work="tv/901", **options):
    return dict(work=work, season=1, episode=episode, edition="", **options)


def review(path):
    return dict(kind="file", status="review", reason="unresolved", target=path)


def move(episode, ident=901):
    name = "Light" if ident == 901 else "Other"
    target = f"TV Shows/{name} (2019)/Season 01/{name} (2019) - S01E{episode:02}.mkv"
    media = dict(kind="tv", id=ident, name=name, season=1, episode=episode)
    return dict(kind="file", status="move", target=target, media=media, reason="identified")


class FeedbackCompareTests(unittest.TestCase):
    def setUp(self):
        paths = [TRAIN, SECOND, HIT, EXTRA, NEGATIVE, OTHER]
        self.rows = {
            p: dict(kind="file", change="new", inode=i, size=100, mtime=1)
            for i, p in enumerate(paths, 1)
        }
        self.index = dict(rows=self.rows)
        self.base = dict(entries={p: review(p) for p in paths})
        self.base["entries"].update({TRAIN: move(1), SECOND: move(2), OTHER: move(1, 902)})
        self.candidate = deepcopy(self.base)
        self.entries = self.candidate["entries"]
        self.entries.update({HIT: move(3), EXTRA: move(4)})
        records = {
            p: dict(episode=i, fingerprint=fingerprint(self.rows[p])) for i, p in enumerate(paths, 1)
        }
        self.rule = dict(
            scope=dict(folder=FOLDER, season=1, title="Lantern", pattern="Lantern.S01E{episode:02}.mkv"),
            work="tv/901",
            sources={p: records[p] for p in (TRAIN, SECOND)},
            matches={p: records[p] for p in (HIT, EXTRA)},
            exceptions={},
        )
        self.corrections = {
            p: dict(records[p], kind="tv", id=901, season=1) for p in self.rule["sources"]
        }
        self.bundle = dict(facts=dict(corrections=self.corrections), streams={})
        self.truth = {HIT: expected(), NEGATIVE: dict(status="review")}

    def compare(self):
        return feedback_compare.compare(
            self.index, self.bundle, self.base, self.candidate, self.rule, self.truth
        )

    def codes(self):
        return {item["code"] for item in self.compare()["blockers"]}

    def test_new_work_must_be_corroborated_and_unlabelled_matches_stay_visible(self):
        data = deepcopy((self.index, self.bundle, self.base, self.candidate, self.rule, self.truth))
        result = self.compare()
        self.assertEqual(result["blockers"], [])
        self.assertEqual(result["unlabelled"], [EXTRA])
        self.assertEqual(set(result["changes"]), {HIT, EXTRA})
        self.assertEqual(
            result["labels"][HIT],
            dict(before=False, after=True, expected=expected(), category="new_correct"),
        )
        self.assertEqual(result["labels"][NEGATIVE]["category"], "counterexample")
        self.assertEqual(result, self.compare())
        self.assertEqual(
            data, (self.index, self.bundle, self.base, self.candidate, self.rule, self.truth)
        )

    def test_status_or_existing_result_does_not_verify_an_episode(self):
        self.truth[HIT] = dict(status="move")
        self.truth[OTHER] = expected(1, "tv/902")
        result = self.compare()
        self.assertIn("positive", self.codes())
        self.assertEqual(result["labels"][HIT]["category"], "status_only")
        self.assertEqual(result["unlabelled"], sorted([HIT, EXTRA]))
        self.truth = {HIT: expected(), OTHER: expected(1, "tv/902")}
        self.assertEqual(self.compare()["labels"][OTHER]["category"], "counterexample")
        self.assertFalse(self.codes())
        self.truth[OTHER] = dict(status="move")
        self.assertIn("negative", self.codes())

    def test_approval_needs_both_independent_holdouts(self):
        self.truth = {}
        self.assertEqual(self.codes(), {"positive", "negative"})
        self.truth = {HIT: expected(), TRAIN: expected(1)}
        self.assertEqual(self.compare()["labels"][TRAIN]["category"], "excluded")
        self.assertTrue({"negative", "overlap"} <= self.codes())
        self.truth = {HIT: expected(), NEGATIVE: dict(status="review")}
        self.corrections[NEGATIVE] = dict(hold=True)
        self.assertTrue({"negative", "overlap"} <= self.codes())

    def test_hardlinks_known_copies_and_other_editions_are_not_holdouts(self):
        self.rows[NEGATIVE]["inode"] = self.rows[TRAIN]["inode"]
        self.assertTrue({"negative", "overlap"} <= self.codes())
        self.rows[NEGATIVE]["inode"] = 91
        self.base["content"] = dict(digests={TRAIN: "d" * 64, NEGATIVE: "d" * 64})
        self.assertTrue({"negative", "overlap"} <= self.codes())
        self.base.pop("content")
        variant = "_Incoming/Copy/Lantern.S01E01.Extended.mp4"
        self.rows[variant] = dict(self.rows[NEGATIVE])
        self.base["entries"][variant] = self.entries[variant] = review(variant)
        self.truth[variant] = self.truth.pop(NEGATIVE)
        self.assertTrue({"negative", "overlap"} <= self.codes())
        self.truth[variant] = dict(expected(1), edition="extended")
        self.assertIn("overlap", self.codes())

    def test_new_false_positives_are_distinct_from_existing_errors_and_pending_items(self):
        self.truth[OTHER] = expected(1, "tv/903")
        self.truth[NEGATIVE] = expected(5)
        for wrong in (
            dict(status="review"),
            expected(3, "tv/902"),
            expected(4),
            dict(expected(), edition="extended"),
        ):
            with self.subTest(expected=wrong):
                self.truth[HIT] = wrong
                result = self.compare()
                self.assertEqual(result["labels"][HIT]["category"], "new_error")
                self.assertEqual(result["labels"][OTHER]["category"], "known_error")
                self.assertEqual(result["labels"][NEGATIVE]["category"], "unresolved")
                self.assertEqual(
                    [b["source"] for b in result["blockers"] if b["code"] == "truth"], [HIT]
                )

    def test_training_overlap_cannot_hide_a_new_false_positive(self):
        self.truth[HIT] = expected(1)
        self.assertEqual(self.compare()["labels"][HIT]["category"], "new_error")
        self.assertTrue({"truth", "overlap", "positive"} <= self.codes())

    def test_scope_identity_and_confirmed_work_are_checked_without_truth(self):
        self.entries[OTHER] = review(OTHER)
        self.entries[NEGATIVE] = move(5)
        self.entries[EXTRA]["media"]["episode"] = 5
        self.truth[OTHER] = expected(1, "tv/902")
        self.assertEqual(self.compare()["labels"][OTHER]["category"], "regression")
        blocked = {(b["source"], b["code"]) for b in self.compare()["blockers"]}
        self.assertTrue({(OTHER, "regression"), (NEGATIVE, "scope"), (EXTRA, "identity")} <= blocked)
        self.rule["matches"][NEGATIVE] = dict(fingerprint=fingerprint(self.rows[NEGATIVE]), episode=5)
        self.assertIn("scope", self.codes())

    def test_manual_exemption_is_not_independent_evidence(self):
        self.rule["exceptions"][NEGATIVE] = dict(reason="manual", manual=True)
        self.assertEqual(self.codes(), {"negative"})
        self.rule["exceptions"][NEGATIVE] = dict(reason="automatic", manual=False)
        self.assertFalse(self.codes())

    def test_every_hit_is_bound_to_the_original_file_work_and_episode(self):
        for key, value in (("id", 902), ("season", 2), ("episode", 3)):
            with self.subTest(key=key):
                self.entries[EXTRA] = move(4)
                self.entries[EXTRA]["media"][key] = value
                self.assertIn("identity", self.codes())
        self.rule["matches"][EXTRA]["episode"] = 3
        self.assertIn("identity", self.codes())
        self.entries[EXTRA] = move(4)
        self.rule["matches"][EXTRA]["episode"] = 4
        self.entries[EXTRA]["target"] = self.entries[HIT]["target"]
        self.assertIn("destination", self.codes())
        self.rows[EXTRA]["mtime"] += 1
        self.assertIn("scope", self.codes())

    def test_metadata_cannot_mask_a_misrouted_video(self):
        for target in (move(4, 902)["target"], move(6)["target"]):
            with self.subTest(target=target):
                self.entries[EXTRA]["target"] = target
                self.assertIn("destination", self.codes())

    def test_pending_identity_and_destination_conflicts_are_distinct_on_replay(self):
        truth = {path(3): expected(), path(4): expected(4), NEGATIVE: dict(status="review")}
        for files, streams, blockers in (
            ([], {path(4): dict(seconds=300)}, set()),
            (["_Incoming/Beacon.S01E04.mkv"], {}, {"destination", "regression"}),
        ):
            with self.subTest(files=files):
                index, bundle, base = fixture(NEGATIVE, *files, streams=streams)
                rule = feedback_rules.derive(index, bundle, base, path(1), {})
                feedback = dict(
                    base_plan_id=base["plan_id"],
                    base_evidence_id=base["evidence_id"],
                    rule=rule,
                    exclude={},
                )
                proposal = pipeline.calculate(index, dict(bundle, feedback=feedback)).plan
                result = feedback_compare.compare(index, bundle, base, proposal, rule, truth)
                self.assertEqual(result["labels"][path(4)]["category"], "unresolved")
                self.assertEqual({b["code"] for b in result["blockers"]}, blockers)
                if not blockers:
                    labels = {path(3): expected(), path(4): dict(status="review")}
                    held = feedback_compare.compare(index, bundle, base, proposal, rule, labels)
                    self.assertEqual(held["labels"][path(4)]["category"], "counterexample")
                    self.assertFalse(held["unlabelled"])
                    self.assertFalse(held["blockers"])

    def test_only_unique_attachments_of_promoted_videos_may_follow(self):
        self.rows[SIDE] = dict(self.rows[HIT], inode=7)
        self.base["entries"][SIDE] = review(SIDE)
        target = self.entries[HIT]["target"].replace(".mkv", ".en.srt")
        self.entries[SIDE] = dict(kind="file", status="move", target=target, related=HIT, reason="bound")
        self.truth[SIDE] = dict(related=HIT)
        self.assertFalse(self.codes())
        self.assertEqual(self.compare()["labels"][SIDE]["category"], "related_correct")
        self.entries[SIDE]["related"] = EXTRA
        self.assertTrue({"owner", "truth"} <= self.codes())
        self.entries[SIDE]["related"] = None
        self.assertIn("owner", self.codes())
        self.entries[SIDE] = review(SIDE)
        self.assertIn("destination", self.codes())
        self.rows[SIDE + ".part"] = dict(self.rows[SIDE], inode=8)
        self.base["entries"][SIDE + ".part"] = self.entries[SIDE + ".part"] = review(SIDE + ".part")
        self.assertFalse(self.codes())

    def test_review_only_variants_use_the_full_release_context(self):
        self.bundle["facts"]["works"] = {"tv/901": dict(name="Beacon", aliases=["Starlight"])}
        for name, repeated in [
            ("Season 1/Lantern.E01.mkv", True),
            ("Season 1/Lantern.EP01.mkv", True),
            ("Season 1/Lantern.E01.Extended.mkv", True),
            ("Season 1/Lantern.第1集.mkv", True),
            ("Lantern/Season 1/01.mkv", True),
            ("Lantern/Season 1/E01.mkv", True),
            ("Lantern/Season 1/S01E01.mkv", True),
            ("Lantern Season 1/E01.mkv", True),
            ("Lantern.S01/01.mkv", True),
            ("Lantern Season 1/S02/E01.mkv", True),
            ("Lantern Season 1 1080p/E01.mkv", True),
            ("Beacon/Season 1/E01.mkv", True),
            ("Starlight/Season 1/01.mkv", True),
            ("OtherShow/Season 1/01.mkv", False),
            ("Lantern/Season 2/E01.mkv", False),
            ("Lantern/Season 1/E05.mkv", False),
            ("Lantern/Season 1/OtherShow.E01.mkv", False),
            ("Lantern S01/OtherShow.E01.mkv", False),
            ("Lantern Season 2/E01.mkv", False),
            ("Lantern Season 1/E05.mkv", False),
        ]:
            with self.subTest(name=name):
                variant = "_Incoming/" + name
                self.rows[variant] = dict(self.rows[NEGATIVE], inode=101)
                self.base["entries"][variant] = self.entries[variant] = review(variant)
                self.truth = {HIT: expected(), variant: dict(status="review")}
                if repeated:
                    self.assertTrue({"negative", "overlap"} <= self.codes())
                else:
                    self.assertFalse(self.codes())
                del self.rows[variant], self.base["entries"][variant], self.entries[variant]

    def test_renamed_training_file_can_be_identified_by_episode_sidecar(self):
        self.base["entries"][TRAIN]["media"]["episode_id"] = 7021
        self.entries[TRAIN]["media"]["episode_id"] = 7021
        video = "_Incoming/Unknown.S01E01.mkv"
        self.rows[video] = dict(self.rows[NEGATIVE], inode=102)
        self.rows[video[:-4] + ".nfo"] = dict(
            self.rows[NEGATIVE],
            inode=103,
            nfo=dict(type="episodedetails", season=1, episode=1, tmdb=7021),
        )
        self.base["entries"][video] = self.entries[video] = review(video)
        self.truth = {HIT: expected(), video: dict(status="review")}
        self.assertTrue({"negative", "overlap"} <= self.codes())
        self.rows[video[:-4] + ".nfo"]["nfo"]["tmdb"] = 8888
        self.assertFalse(self.codes())

    def test_conflicting_labels_cannot_conceal_the_original_series_or_season(self):
        self.bundle["facts"]["works"] = {"tv/901": dict(name="Beacon", aliases=["Starlight"])}
        for name, show, season, episode, repeated in [
            ("Lantern/Season 1/E01.mkv", "", 2, 1, True),
            ("Season 1/Lantern.E01.mp4", "", 2, 1, True),
            ("Lantern/Season 1/Season 2/E01.mkv", "", 2, 1, True),
            ("Lantern 第一季/Season 2/E01.mkv", "", 2, 6, True),
            ("Season 1/Pilot.S01E01.mkv", "Beacon", 1, 1, True),
            ("Season 1/Pilot.mkv", "Lantern", 1, 2, True),
            ("Season 1/Pilot.mkv", "Starlight", 1, 1, True),
            ("Season 1/Lantern.E06.mkv", "", 1, 1, True),
            ("Lantern/Season 2/S02E06.mkv", "", 1, 1, True),
            ("Lantern/Season 1/E06.mkv", "", 2, 1, False),
            ("Season 2/Lantern.E01.mkv", "", 1, 6, False),
            ("Lantern/Season 2/E01.mkv", "", 1, 6, False),
            ("Lantern/Season 2/01.mkv", "", 1, 6, False),
            ("Lantern Season 2/E01.mkv", "", 1, 6, False),
            ("Lantern/Season 2/S03/E01.mkv", "", 3, 1, False),
            ("Season 2/Lantern.E01.mkv", "", 2, 1, False),
            ("Season 1/Pilot.S01E01.mkv", "Other", 1, 1, False),
            ("Season 1/Lantern.E06.mkv", "", 1, 6, False),
        ]:
            with self.subTest(name=name, show=show, season=season, episode=episode):
                p = "_Incoming/" + name
                side = p[:-4] + ".nfo"
                self.rows[p] = dict(self.rows[NEGATIVE], inode=101)
                self.rows[side] = dict(
                    self.rows[NEGATIVE],
                    inode=102,
                    nfo=dict(type="episodedetails", showtitle=show, season=season, episode=episode),
                )
                self.base["entries"][p] = self.entries[p] = review(p)
                self.truth = {HIT: expected(), p: dict(status="review")}
                codes = self.codes()
                del self.rows[p], self.rows[side], self.base["entries"][p], self.entries[p]
                self.assertEqual(codes, {"negative", "overlap"} if repeated else set())

    def test_conflicting_episode_tags_still_identify_training_copies(self):
        self.base["entries"][TRAIN]["media"]["episode_id"] = 7021
        self.entries[TRAIN]["media"]["episode_id"] = 7021
        video = "_Incoming/Lantern.S02E06.mkv"
        self.rows[video] = dict(self.rows[NEGATIVE], inode=102)
        self.base["entries"][video] = self.entries[video] = review(video)
        self.truth = {HIT: expected(), video: dict(status="review")}
        for fields, repeated in [
            (dict(episode=1, conflicts=dict(season=["S01", "2"])), True),
            (dict(season=1, conflicts=dict(episode=["6", "e01"])), True),
            (dict(conflicts=dict(tmdb=["7021", "8888"])), True),
            (dict(episode=1, conflicts=dict(season=["3", "2"])), False),
            (dict(season=1, conflicts=dict(episode=["6", "e08"])), False),
            (dict(conflicts=dict(tmdb=["8888", "9999"])), False),
        ]:
            with self.subTest(fields=fields):
                self.rows[video[:-4] + ".nfo"] = dict(
                    self.rows[NEGATIVE], inode=103, nfo=dict(type="episodedetails", **fields)
                )
                self.assertEqual(self.codes(), {"negative", "overlap"} if repeated else set())
