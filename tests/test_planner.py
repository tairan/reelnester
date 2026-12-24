import unittest
from copy import deepcopy
from pathlib import PurePosixPath as Path

from reelnester.catalog import Catalog
from reelnester.planner import plan_library
from reelnester.projection import project
from reelnester.resolve import Decision
from reelnester.review import prior_targets
from reelnester.signals import extract
from reelnester.tree import digest


def snapshot(*files, existing=(), directories=()):
    rows = {}
    for name in (*directories, *existing, *files):
        for folder in Path(name).parents[:-1]:
            rows[str(folder)] = dict(kind="dir", change="unchanged", inode=1, size=0, mtime=1)
        rows[name] = dict(
            kind="dir" if name in directories else "file",
            inode=len(rows) + 100,
            size=64,
            mtime=1,
            change="unchanged" if name in existing else "new",
        )
    data = dict(rows=rows, missing=[])
    return dict(data, scan_id=digest(data))


def episode(ident=1, title="Aurora", n=2):
    return Decision(
        "verified",
        dict(kind="tv", id=ident, name=title, year="2020", season=1, episode=n, season_size=6),
        ("evidence",),
    )


def build(index, decisions, *, streams=None, catalog=None):
    signals = extract(index["rows"], streams or {})
    decisions = {p: decisions.get(p, Decision("待确认")) for p in signals}
    return plan_library(index, signals, decisions, catalog or Catalog())


class Planning(unittest.TestCase):
    source = "_Incoming/Aurora.S01E02.mkv"
    root = "TV Shows/Aurora (2020)"
    destination = root + "/Season 01/Aurora (2020) - S01E02.mkv"

    def test_release_order_and_copy_selection_have_different_review_instructions(self):
        path = "_Review/NeedsIdentification/TV Shows/unsorted/Season 01/Aurora.S01E01.mp4"
        index = snapshot(existing=[path])
        for reason, expected in (
            ("更完整的片名候选存在冲突，需确认发行顺序或版本", "发行顺序"),
            ("同一作品或集号存在无法区分的版本", "音轨"),
            ("多个候选均符合，需确认版本或年份", "分集编号"),
            ("分集时长不符", "时长"),
        ):
            with self.subTest(reason=reason):
                plan, review = build(index, {path: Decision(reason)})
                self.assertEqual(plan["stats"]["proposed_moves"], 0)
                self.assertIn(expected, review["items"][path]["check"])

    def test_film_identity_or_edition_uncertainty_does_not_imply_multiple_copies(self):
        path = "_Review/NeedsIdentification/Movies/Aurora/Aurora.mp4"
        for reason in ("多个候选均符合，需确认版本或年份", "发行版本片长无法核实"):
            with self.subTest(reason=reason):
                plan, review = build(snapshot(existing=[path]), {path: Decision(reason)})
                self.assertEqual(plan["stats"]["proposed_moves"], 0)
                self.assertIn("发行版", review["items"][path]["check"])
                self.assertNotIn("副本", review["items"][path]["check"])

    def test_review_partitions_do_not_imply_a_verified_primary(self):
        copy = "_Review/Duplicates/Archive/Season 01/S01E01.mp4"
        other = "_Review/Unclassified/Archive.zip"
        hidden = "_Review/Duplicates/.DS_Store"
        ix = snapshot(copy, other, hidden)
        ix["rows"][hidden]["change"] = "system"
        plan, review = build(ix, {})
        self.assertEqual(plan["stats"]["proposed_moves"], 0)
        self.assertFalse(review["items"])
        for path in (copy, other):
            self.assertEqual(plan["entries"][path]["status"], "keep")
        self.assertIn("未核验主版", plan["entries"][copy]["reason"])
        self.assertIn("复核分区", plan["entries"][other]["reason"])
        self.assertEqual(plan["entries"][hidden]["status"], "system")

    def test_history_never_narrows_an_ambiguous_hint_due_to_source_changes(self):
        pending = "_Review/NeedsIdentification/Aurora/sub.srt"
        targets = [self.destination, self.destination.replace("02.mkv", "03.mkv")]
        plan = {"entries": {pending: {"status": "review", "reason": "待核", "target": pending}}}
        hints = {pending: targets}
        snapshot_rows = snapshot(existing=[pending, *targets])["rows"]
        self.assertEqual(prior_targets(plan, snapshot_rows, hints), hints)
        for path in (pending, *targets):
            with self.subTest(path=path):
                changed = deepcopy(snapshot_rows)
                changed[path]["change"] = "modified"
                self.assertFalse(prior_targets(plan, changed, hints))
                del changed[path]
                self.assertFalse(prior_targets(plan, changed, hints))

    def test_old_hint_is_not_shown_when_current_folder_has_too_many_candidates(self):
        prefix = "_Review/NeedsIdentification/TV Shows/Aurora"
        sub = prefix + "/unknown.srt"
        files = [f"{prefix}/Aurora.S01E{n:02}.mkv" for n in range(1, 5)]
        old = "Movies/Previous (2022)/Previous (2022).mkv"
        index = snapshot(*files, existing=[old, sub])
        signals = extract(index["rows"], {})
        decisions = {p: episode(n=n) for n, p in enumerate(files, 1)}
        plan, review = plan_library(index, signals, decisions, Catalog(), review_hints={sub: [old]})
        self.assertEqual(plan["stats"]["proposed_moves"], 4)
        self.assertEqual(review["items"][sub]["possible_video_targets"], [])

    def test_unverified_occupied_folder_cannot_be_merged(self):
        ix = snapshot(self.source, existing=[self.root + "/Season 01/Unrelated.S01E01.mkv"])
        plan, _ = build(ix, {self.source: episode()})
        self.assertEqual(plan["entries"][self.source]["status"], "review")

    def test_disc_must_stay_intact_on_incremental_changes(self):
        for folder in ("bdmv", "BDMV"):
            prefix = "Movies/Disc/" + folder
            files = [prefix + "/STREAM/00002.m2ts", prefix + "/PLAYLIST/2.mpls"]
            ix = snapshot(
                *files, existing=[prefix + "/STREAM/00001.m2ts", "Movies/Disc/CERTIFICATE/id.bdmv"]
            )
            plan, _ = build(ix, {})
            self.assertTrue(all(p == e["target"] for p, e in plan["entries"].items()))

    def test_both_versions_retained_and_unknown_conflicts_held(self):
        ix = snapshot(self.source, existing=[self.destination.replace(".mkv", " [1080p].mp4")])
        cat = Catalog()
        cat.add(episode().media, self.root)
        for width, status in ((1920, "review"), (0, "review"), (1280, "move")):
            streams = {self.source: dict(width=width, height=width * 9 // 16)}
            plan, _ = build(ix, {self.source: episode()}, streams=streams, catalog=cat)
            self.assertEqual(plan["entries"][self.source]["status"], status)
        self.assertIn("[720p]", plan["entries"][self.source]["target"])

    def test_group_hold_is_order_independent(self):
        other = "_Incoming/New/Aurora.S01E02.mp4"
        ix = snapshot(self.source, other)
        plans = [
            build(ix, {a: episode(), b: episode()})[0]
            for a, b in [(self.source, other), (other, self.source)]
        ]
        self.assertEqual(plans[0], plans[1])
        self.assertEqual(plans[0]["stats"]["videos_by_status"], {"review": 2})

    def test_exact_owner_and_subtitle_move_together(self):
        sub = self.source[:-4] + ".en.srt"
        ix = snapshot(self.source, sub)
        initial = deepcopy(ix)
        plan, review = build(ix, {self.source: episode()})
        self.assertFalse(review["items"])
        self.assertEqual(plan["entries"][self.source]["target"], self.destination)
        self.assertEqual(plan["entries"][sub]["related"], self.source)
        self.assertEqual(plan["entries"][sub]["target"], self.destination[:-4] + ".en.srt")
        self.assertEqual(initial, ix)
        self.assertEqual(build(project(ix, plan), {})[0]["stats"]["proposed_moves"], 0)

    def test_new_unknown_enters_review_once_with_collision(self):
        known = "_Review/NeedsIdentification/" + self.source
        ix = snapshot(self.source, existing=[known])
        plan, review = build(ix, {})
        self.assertEqual(len(review["items"]), 2)
        self.assertNotEqual(plan["entries"][self.source]["target"], known)
        projected = project(ix, plan)
        rerun, still = build(projected, {})
        self.assertEqual(len(still["items"]), 2)
        self.assertEqual(rerun["stats"]["proposed_moves"], 0)

    def test_source_identity_collisions_and_reserved_names(self):
        other = "_Incoming/Other.mp4"
        ix = snapshot(self.source, other)
        _, review = build(ix, {self.source: episode(), other: episode(2, n=1)})
        self.assertEqual(set(review["items"]), {self.source, other})
        plan, _ = build(snapshot(self.source), {self.source: episode(title="../" + "极" * 130 + "?")})
        dest = Path(plan["entries"][self.source]["target"])
        self.assertNotIn("..", dest.parts)
        self.assertTrue(all(len(c.encode()) <= 255 for c in dest.parts))
        self.assertTrue(dest.name.endswith("S01E02.mkv"))

    def test_repeated_review_path_never_overwrites_earlier_arrival(self):
        name = self.source
        base = "_Review/NeedsIdentification/"
        prior = [base + name, base + "pending-" + digest(name)[:12] + "/" + name]
        plan, _ = build(snapshot(name, existing=prior), {})
        self.assertNotIn(plan["entries"][name]["target"], prior)

    def test_nonportable_names_do_not_break_other_proposals(self):
        odd = ["new.mkv ", "Movie.srt.", "release.txt?", "Photo.JPG\n", "超" * 90 + ".mkv"]
        ix = snapshot(self.source, *odd)
        plan, review = build(ix, {self.source: episode()})
        self.assertEqual(plan["entries"][self.source]["status"], "move")
        self.assertEqual(set(review["items"]), set(odd))
        for name in odd:
            self.assertEqual(review["items"][name]["target"], name)
        _, after = build(project(ix, plan), {})
        self.assertEqual(set(after["items"]), set(odd))

    def test_review_area_blocked_by_a_file_never_discards_a_batch(self):
        for blocker in ("_Review", "_Review/NeedsIdentification", "_review/held.txt"):
            ix = snapshot(self.source, "unknown.mp4", existing=[blocker])
            plan, review = build(ix, {self.source: episode()})
            self.assertEqual(plan["entries"][self.source]["status"], "move")
            self.assertEqual(review["items"]["unknown.mp4"]["target"], "unknown.mp4")

    def test_preserve_explicit_version_information(self):
        for tag, expected in (
            ("1080p.DV.HDR", "DV HDR"),
            ("1080p.HDR10", "HDR10"),
            ("1080p.SDR", "SDR"),
            ("1080P.DVDScr", "DVDScr"),
            ("Uncut.1080p", "Uncut"),
        ):
            p = "_Incoming/Aurora.S01E02." + tag + ".mkv"
            plan, _ = build(snapshot(p), {p: episode()}, streams={p: {"width": 1916, "height": 804}})
            version = plan["entries"][p]["media"]["version"]
            self.assertIn(expected, version)
            self.assertIn("1080p", version)

    def test_in_place_canonical_media_with_subtitle_kept(self):
        sub = self.destination[:-4] + ".en.srt"
        ix = snapshot(self.destination, sub)
        plan, review = build(ix, {self.destination: episode()})
        self.assertEqual(plan["stats"]["proposed_moves"], 0)
        self.assertFalse(review["items"])

    def test_disc_at_collector_does_not_hide_other_uploads(self):
        for prefix in ("", "_Incoming/"):
            disc = prefix + "BDMV/STREAM/00001.m2ts"
            p = prefix + "Aurora.S01E02.mkv"
            ix = snapshot(p, disc)
            plan, review = build(ix, {p: episode()})
            self.assertEqual(plan["entries"][p]["status"], "move")
            self.assertIn(disc, review["items"])
            self.assertEqual(plan["entries"][disc]["target"], disc)
