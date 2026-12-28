"""Optical-disc ownership uses only synthetic snapshots and their local metadata."""

import unittest
from copy import deepcopy

from reelnester.discs import discover
from reelnester.projection import project
from reelnester.research import active_corrections
from reelnester.resolve import Decision
from reelnester.signals import disc_members, extract
from tests.test_planner import build, snapshot

ROOT = "_Incoming/Aurora (2020)"
BD = ("BDMV/index.bdmv", "BDMV/PLAYLIST/00001.mpls", "BDMV/STREAM/00001.m2ts")
DVD = ("VIDEO_TS/VIDEO_TS.IFO", "VIDEO_TS/VTS_01_0.IFO", "VIDEO_TS/VTS_01_1.VOB")
META = dict(type="movie", title="Aurora", year=2020, tmdb=71)


def disc_rows(*files, dirs=()):
    rows = snapshot(*(f"{ROOT}/{p}" for p in files), directories=[f"{ROOT}/{p}" for p in dirs])["rows"]
    for p, row in rows.items():
        if p.endswith(".nfo"):
            row["nfo"] = META.copy()
    return rows


class DiscTests(unittest.TestCase):
    def test_hold_whole_disc_when_subtitle_pair_is_incomplete(self):
        for folder in ("", "Subs/"):
            stem = folder + "Aurora (2020).en"
            for ext in (".idx", ".sub"):
                group = discover(disc_rows(*BD, "movie.nfo", stem + ext))[0]
                self.assertIsNone(group.work)
            paired = discover(disc_rows(*BD, "movie.nfo", stem + ".idx", stem + ".sub"))[0]
            self.assertEqual(paired.work["id"], 71)
            rows = disc_rows(*BD, "movie.nfo", stem + ".idx", stem + ".sub")
            rows[ROOT + "/" + stem + ".sub"]["size"] = 0
            self.assertIsNone(discover(rows)[0].work)

    def test_entry_point_preserves_structure_roles_and_real_empty_directories(self):
        roles = {
            BD[0]: "main",
            BD[1]: "structure",
            BD[2]: "structure",
            "BDMV/STREAM/00002.m2ts": "structure",
            "CERTIFICATE/id.bdmv": "structure",
            "movie.nfo": "metadata",
            "Extras/Interview.mkv": "extra",
            "Trailers/First.mp4": "trailer",
            "Samples/Clip.mkv": "sample",
            "Subs/Aurora.en.srt": "subtitle",
            "poster.jpg": "artwork",
        }
        rows = disc_rows(*roles, dirs=("BDMV/BACKUP/CLIPINF",))
        rows[f"{ROOT}/BDMV/STREAM/00002.m2ts"]["size"] = 10**9
        before = deepcopy(rows)
        (disc,) = discover(rows)
        self.assertEqual(disc.root, ROOT)
        self.assertEqual(disc.anchor, f"{ROOT}/{BD[0]}")
        self.assertEqual(disc.members, {f"{ROOT}/{p}": r for p, r in roles.items()})
        self.assertEqual(disc.work["id"], 71)
        self.assertEqual(
            disc.dirs, {p for p, r in rows.items() if r["kind"] == "dir" and p.startswith(ROOT + "/")}
        )
        self.assertEqual(discover(dict(reversed(rows.items()))), [disc])
        self.assertEqual(rows, before)

    def test_only_one_blocked_signal_even_if_only_an_attachment_changed(self):
        rows = disc_rows(*BD, "movie.nfo", "Extras/scene.mkv")
        rows = {p.replace("_Incoming", "Movies"): dict(r, change="unchanged") for p, r in rows.items()}
        self.assertFalse(extract(rows, {}))
        path = "Movies/Aurora (2020)/Extras/scene.mkv"
        rows[path]["change"] = "modified"
        signals = extract(rows, {})
        self.assertEqual(list(signals), [path])
        self.assertTrue(signals[path].blocked)
        self.assertEqual(active_corrections(signals, {path: dict(id=99, kind="movie")}), {})
        self.assertEqual(disc_members(rows), set(discover(rows)[0].members))

    def test_uncertain_metadata_and_partial_or_special_members_hold_the_entire_group(self):
        for override in (
            dict(type="tvshow"),
            dict(tmdb=True),
            dict(tmdb=-1),
            dict(title="Other"),
            dict(title="", originaltitle="Aurora"),
            dict(year=2019),
            dict(year=""),
            dict(error="invalid_xml"),
            dict(conflicts={"tmdb": [1, 2]}),
        ):
            with self.subTest(override=override):
                rows = disc_rows(*BD, "movie.nfo")
                rows[f"{ROOT}/movie.nfo"]["nfo"].update(override)
                self.assertIsNone(discover(rows)[0].work)
        for files in (BD[:-1], DVD[:-1], BD[1:]):
            self.assertIsNone(discover(disc_rows(*files, "movie.nfo"))[0].work)
        rows = disc_rows(*DVD, "movie.nfo", "VIDEO_TS/alias")
        rows[f"{ROOT}/VIDEO_TS/alias"]["kind"] = "link"
        (disc,) = discover(rows)
        self.assertIsNone(disc.work)
        self.assertIn(f"{ROOT}/VIDEO_TS/alias", disc.members)

    def test_numbered_set_requires_complete_and_consistent_volumes(self):
        members = [f"Disc {n}/{f}" for n in (1, 2) for f in DVD]
        rows = disc_rows(*members, "movie.nfo", dirs=("Disc 1/AUDIO_TS", "Disc 2/AUDIO_TS"))
        (disc,) = discover(rows)
        self.assertEqual(disc.root, ROOT)
        self.assertEqual(disc.work["name"], "Aurora")
        self.assertIn(f"{ROOT}/Disc 2/AUDIO_TS", disc.dirs)
        self.assertEqual(len(extract(rows, {})), 1)
        rows.pop(f"{ROOT}/Disc 2/{DVD[-1]}")
        self.assertIsNone(discover(rows)[0].work)
        rows = disc_rows(*members, "Disc 1/movie.nfo", "Disc 2/movie.nfo")
        self.assertEqual(discover(rows)[0].work["id"], 71)
        rows[f"{ROOT}/Disc 2/movie.nfo"]["nfo"]["tmdb"] = 77
        (disc,) = discover(rows)
        self.assertIsNone(disc.work)
        self.assertTrue(disc.reason)

    def test_invalid_navigation_identifiers_cannot_prove_a_complete_volume(self):
        for files in (
            (BD[0], "BDMV/PLAYLIST/2.mpls", BD[2]),
            (BD[0], BD[1], "BDMV/STREAM/3.m2ts"),
            (DVD[0], "VIDEO_TS/VTS_00_0.IFO", "VIDEO_TS/VTS_00_1.VOB"),
        ):
            with self.subTest(files=files):
                self.assertIsNone(discover(disc_rows(*files, "movie.nfo"))[0].work)

    def test_mixed_directory_never_lends_a_disc_nfo_to_a_neighbor(self):
        rows = disc_rows(*BD, "movie.nfo", "Other.2018.mkv", "Other.2018.en.srt")
        (disc,) = discover(rows)
        self.assertIsNone(disc.work)
        neighbor = f"{ROOT}/Other.2018.mkv"
        self.assertNotIn(neighbor, disc.members)
        self.assertNotIn(f"{ROOT}/Other.2018.en.srt", disc.members)
        signals = extract(rows, {})
        self.assertEqual(set(signals), {neighbor, disc.anchor})
        self.assertIsNone(signals[neighbor].nfo_id)

    def test_numbered_disc_cannot_absorb_an_unrelated_film_or_its_subtitle(self):
        paths = [f"Disc {n}/{f}" for n in (1, 2) for f in DVD]
        adjacent = "Disc 1/Other.Movie.2019"
        rows = disc_rows(*paths, "movie.nfo", adjacent + ".mkv", adjacent + ".en.srt")
        (disc,) = discover(rows)
        self.assertIsNone(disc.work)
        self.assertNotIn(f"{ROOT}/{adjacent}.mkv", disc.members)
        self.assertNotIn(f"{ROOT}/{adjacent}.en.srt", disc.members)
        self.assertIn(f"{ROOT}/{adjacent}.mkv", extract(rows, {}))

    def test_possible_second_volume_prevents_a_partial_release(self):
        for other in (
            "Disc 2 - Bonus",
            "Disc1a",
            "Disc Two",
            "Disc 3",
            "Disc 01",
            "Bonus Disc 2",
            "CD2",
            "D2",
        ):
            with self.subTest(other=other):
                files = [f"{label}/{f}" for label in ("Disc 1", other) for f in DVD]
                rows = disc_rows(*files, "movie.nfo")
                (disc,) = discover(rows)
                self.assertIsNone(disc.work)
                self.assertEqual(len(extract(rows, {})), 1)
                self.assertTrue(all(f"{ROOT}/{f}" in disc.members for f in files))

    def test_numbered_volumes_keep_movie_and_image_specific_companions(self):
        first = [f"Disc 1/{p}" for p in DVD]
        for second in (DVD, ("Aurora (2020).iso",)):
            with self.subTest(second=second):
                extras = ("Aurora (2020).nfo", "Aurora (2020).en.srt", "Disc 2.nfo", "Disc 2.en.srt")
                files = [f"Disc 2/{p}" for p in (*second, *extras)]
                rows = disc_rows(*first, *files, "movie.nfo")
                (disc,) = discover(rows)
                self.assertTrue(all(f"{ROOT}/{p}" in disc.members for p in files))
                if second == DVD:
                    self.assertEqual(disc.work["id"], 71)
                else:
                    self.assertIsNone(disc.work)

    def test_iso_subtitle_cannot_choose_between_ordinary_and_image_stems(self):
        rows = disc_rows(
            "Aurora (2020).iso", "Aurora (2020).nfo", "Aurora (2020).en.mkv", "Aurora (2020).en.srt"
        )
        (disc,) = discover(rows)
        sub = f"{ROOT}/Aurora (2020).en.srt"
        self.assertIsNone(disc.work)
        self.assertIn(sub, disc_members(rows))

    def test_contested_subtitle_is_not_reassigned_when_the_ordinary_video_leaves_review(self):
        for folder in ("_Review/NeedsIdentification", "Shelf"):
            with self.subTest(folder=folder):
                base = f"{folder}/Aurora (2020)"
                image, nfo, video, subtitle = (base + s for s in (".iso", ".nfo", ".en.mkv", ".en.srt"))
                ix = snapshot(image, nfo, video, existing=[subtitle])
                ix["rows"][nfo]["nfo"] = META.copy()
                work = dict(kind="movie", id=90, name="Other", year="2019", season=None, episode=None)
                plan, review = build(ix, {video: Decision("verified", work)})
                self.assertEqual(plan["entries"][video]["status"], "move")
                for path in (image, subtitle):
                    self.assertEqual(plan["entries"][path]["target"], path)
                self.assertEqual(plan["entries"][image]["status"], "review")
                self.assertIn(subtitle, review["items"][image]["disc"]["members"])
                _, repeat = build(project(ix, plan), {})
                self.assertEqual(
                    review["items"][image]["disc"]["members"], repeat["items"][image]["disc"]["members"]
                )

    def test_numbered_iso_siblings_are_one_review_even_without_a_second_nfo(self):
        for extra in ((), ("Aurora (2020) Disc 2.nfo",)):
            files = [
                "Aurora (2020).iso",
                "Aurora (2020).nfo",
                "Aurora (2020) Disc 2.iso",
                "Aurora (2020) Disc 2.en.srt",
                *extra,
            ]
            rows = disc_rows(*files)
            (disc,) = discover(rows)
            self.assertIsNone(disc.work)
            self.assertEqual(set(disc.members), {f"{ROOT}/{p}" for p in files})
            self.assertEqual(len(extract(rows, {})), 1)

    def test_foreign_movie_metadata_in_a_bonus_branch_blocks_the_group(self):
        for primary in ((*BD, "movie.nfo"), ("Aurora (2020).iso", "Aurora (2020).nfo")):
            with self.subTest(primary=primary):
                other = "Extras/Second (2020)"
                rows = disc_rows(*primary, other + ".mkv", other + ".nfo")
                rows[f"{ROOT}/{other}.nfo"]["nfo"].update(title="Second", tmdb=72)
                (disc,) = discover(rows)
                self.assertIsNone(disc.work)
                self.assertIn(f"{ROOT}/{other}.mkv", disc.members)

    def test_downloader_controls_stay_with_their_image(self):
        for marker in (".aria2", ".!qB", ".part", ".partial"):
            with self.subTest(marker=marker):
                name = "aurora (2020).ISO" + marker
                (disc,) = discover(disc_rows("Aurora (2020).iso", "Aurora (2020).nfo", name))
                self.assertIn(f"{ROOT}/{name}", disc.members)

    def test_nested_optical_media_are_not_main_features_or_moved_as_extras(self):
        for path in ("Extras/Other.iso", "Extras/BDMV/index.bdmv", "BDMV/VIDEO_TS/VIDEO_TS.IFO"):
            with self.subTest(path=path):
                (disc,) = discover(disc_rows(*BD, "movie.nfo", path))
                self.assertIsNone(disc.work)
                self.assertEqual(disc.anchor, f"{ROOT}/BDMV/index.bdmv")
                self.assertNotEqual(disc.members[f"{ROOT}/{path}"], "main")

    def test_shared_stems_and_shared_extras_are_never_assigned_twice(self):
        rows = disc_rows("X.iso", "X.en.iso", "X.en.srt")
        groups = discover(rows)
        self.assertEqual(len(groups), 2)
        self.assertTrue(all(f"{ROOT}/X.en.srt" not in g.members for g in groups))
        rows = disc_rows("Aurora (2020).iso", "Aurora (2020).nfo", "Other.mkv", "Extras/Cast.mkv")
        (disc,) = discover(rows)
        self.assertIsNone(disc.work)
        self.assertIn(f"{ROOT}/Extras/Cast.mkv", disc.members)
        self.assertNotIn(f"{ROOT}/Other.mkv", disc.members)

    def test_shared_attachments_stay_on_hold_after_a_verified_neighbor_leaves_review(self):
        root = "_Review/NeedsIdentification/Aurora (2020)/"
        for extra in ("poster.jpg", "Extras/clip.mkv", "movie.nfo", "Subs/zh.srt"):
            with self.subTest(extra=extra):
                a, b = root + "Aurora (2020).iso", root + "Beacon (2019).iso"
                nfo = root + "Beacon (2019).nfo"
                ix = snapshot(a, b, nfo, root + extra)
                ix["rows"][nfo]["nfo"] = dict(META, title="Beacon", year=2019, tmdb=81)
                before = discover(ix["rows"])
                self.assertIsNone(before[0].work)
                self.assertEqual(set(before[0].members), {a, root + extra})
                self.assertEqual(before[1].work["id"], 81)
                plan, review = build(ix, {})
                self.assertEqual(plan["entries"][b]["status"], "move")
                self.assertEqual(plan["entries"][root + extra]["target"], root + extra)
                projected = project(ix, plan)
                _, repeat = build(projected, {})
                self.assertEqual(
                    review["items"][a]["disc"]["members"], repeat["items"][a]["disc"]["members"]
                )

    def test_shared_movie_nfo_never_broadcasts_to_a_single_ordinary_video(self):
        rows = disc_rows("A.iso", "B.iso", "movie.nfo", "Other.2018.mkv")
        self.assertIsNone(extract(rows, {})[f"{ROOT}/Other.2018.mkv"].nfo_id)

    def test_iso_requires_its_own_nfo_even_in_a_matching_movie_folder(self):
        rows = disc_rows("Aurora (2020).iso", "movie.nfo")
        self.assertIsNone(discover(rows)[0].work)

    def test_nested_volume_ownership_is_stable_when_neighbors_leave(self):
        nested = "Extras/One/BDMV/index.bdmv"
        for neighbor in ("Other.Movie.2018.mkv", "Beacon (2019).iso"):
            rows = disc_rows("Aurora (2020).iso", nested, neighbor)
            groups = discover(rows)
            rows.pop(f"{ROOT}/{neighbor}")
            remaining = discover(rows)
            self.assertTrue(all(g.work is None for g in remaining))
            self.assertEqual(
                [g.members for g in groups if f"{ROOT}/{neighbor}" not in g.members],
                [g.members for g in remaining],
            )

    def test_iso_has_only_its_own_named_sidecars_in_a_shared_folder(self):
        a, b = "_Incoming/Aurora.2020", "_Incoming/Beacon (2019)"
        rows = snapshot(
            a + ".ISO",
            a + ".nfo",
            a + ".zh.srt",
            a + "-poster.jpg",
            b + ".iso",
            "_Incoming/movie.nfo",
            "_Incoming/Neighbor.2018.mkv",
        )["rows"]
        rows[a + ".nfo"]["nfo"] = META
        rows["_Incoming/movie.nfo"]["nfo"] = dict(META, title="Beacon", year=2019)
        first, second = discover(rows)
        self.assertEqual(first.work["id"], 71)
        self.assertEqual(
            set(first.members), {a + ext for ext in (".ISO", ".nfo", ".zh.srt", "-poster.jpg")}
        )
        self.assertIsNone(second.work)
        self.assertEqual(second.members, {b + ".iso": "main"})
        self.assertFalse(set(first.members) & set(second.members))

    def test_no_phantom_volume_after_moving_files_or_at_a_shared_root(self):
        rows = disc_rows(dirs=("BDMV/STREAM", "CERTIFICATE", "Extras"))
        self.assertFalse(discover(rows))
        self.assertFalse(extract(rows, {}))
        for prefix in ("", "_Incoming/"):
            rows = snapshot(prefix + "bdmv/stream/00001.m2ts", prefix + "Other.mkv")["rows"]
            (disc,) = discover(rows)
            self.assertEqual(disc.root, prefix.rstrip("/"))
            self.assertNotIn(prefix + "Other.mkv", disc.members)
            self.assertIsNone(disc.work)

    def test_numbered_volume_does_not_claim_an_independent_movie_in_a_collector(self):
        for root in ("_Incoming", "Movies", "Shelf"):
            with self.subTest(root=root):
                paths = [f"{root}/Disc 1/{p}" for p in DVD]
                other = f"{root}/Aurora (2020)"
                rows = snapshot(*paths, *(f"{other}/{p}" for p in (*BD, "movie.nfo")))["rows"]
                rows[f"{other}/movie.nfo"]["nfo"] = META
                groups = {disc.root: disc for disc in discover(rows)}
                self.assertEqual(set(groups), {root, other})
                self.assertEqual(groups[other].work["id"], 71)
                self.assertEqual(set(groups[root].members), set(paths))

    def test_distinct_movie_with_its_own_label_and_verified_nfo_is_not_another_volume(self):
        files = [f"Disc {n}/{p}" for n in (1, 2) for p in DVD]
        other = "Beacon (2019)"
        rows = disc_rows(*files, "movie.nfo", *(other + "/" + p for p in (*BD, "movie.nfo")))
        rows[f"{ROOT}/{other}/movie.nfo"]["nfo"] = dict(META, title="Beacon", year=2019, tmdb=81)
        groups = discover(rows)
        self.assertEqual([g.root for g in groups], [ROOT, ROOT + "/" + other])
        self.assertEqual([g.work["id"] for g in groups], [71, 81])
        self.assertFalse(set(groups[0].members) & set(groups[1].members))
