"""Optical media keep their relative paths and reserve a whole movie root."""

import unittest

from reelnester.catalog import Catalog
from reelnester.planner import plan_library
from reelnester.projection import project
from reelnester.resolve import Decision
from reelnester.signals import extract
from tests.test_planner import snapshot

ROOT = "_Incoming/Aurora (2020)"
DEST = "Movies/Aurora (2020)"
WORK = dict(kind="movie", id=111, name="Aurora", year="2020", season=None, episode=None)
NFO = dict(type="movie", tmdb=111, title="Aurora", year="2020")
FILES = ("BDMV/index.bdmv", "BDMV/PLAYLIST/00001.mpls", "BDMV/STREAM/00001.m2ts", "movie.nfo")


def disc(root=ROOT, *extra, **kwargs):
    ix = snapshot(*(f"{root}/{p}" for p in FILES), *extra, **kwargs)
    ix["rows"][root + "/movie.nfo"]["nfo"] = NFO.copy()
    return ix


def plan(ix, *, decisions=None, catalog=None, **kwargs):
    signals = extract(ix["rows"], {})
    return plan_library(ix, signals, decisions or {}, catalog or Catalog(), **kwargs)


class DiscPlanning(unittest.TestCase):
    def held(self, result, root=ROOT):
        output, review = result
        anchor = root + "/BDMV/index.bdmv"
        group = review["items"][anchor]["disc"]
        self.assertNotIn("target_root", group)
        self.assertNotIn("work", group)
        self.assertTrue(group["reason"])
        self.assertFalse(set(group["members"]) & (review["items"].keys() - {anchor}))
        for p in group["members"]:
            entry = output["entries"][p]
            self.assertEqual(entry["target"], p)
            self.assertNotIn("media", entry)
            if entry["status"] == "review":
                self.assertEqual(entry["disc_anchor"], anchor)
                self.assertEqual(entry["reason"], "原盘结构整体保留，等待整盘复核")
        self.assertFalse(any(p.startswith(root + "/") for p in output.get("disc_dirs", {})))

    def test_preserve_nested_empty_directories_and_only_annotate_the_anchor(self):
        empty = "/BDMV/BACKUP/CLIPINF"
        ix = disc(directories=[ROOT + empty])
        output, review = plan(ix)
        self.assertFalse(review["items"])
        anchor = ROOT + "/BDMV/index.bdmv"
        for name in FILES:
            entry = output["entries"][ROOT + "/" + name]
            self.assertEqual((entry["status"], entry["target"]), ("move", DEST + "/" + name))
            self.assertEqual(entry["disc_anchor"], anchor)
            self.assertEqual("media" in entry, name == FILES[0])
            self.assertEqual("disc" in entry, name == FILES[0])
        self.assertEqual(output["entries"][anchor]["disc"]["target_root"], DEST)
        self.assertEqual(output["disc_dirs"][ROOT + empty], DEST + empty)
        after = project(ix, output)
        self.assertIn(DEST + empty, after["rows"])
        repeated, review = plan(after)
        self.assertEqual(repeated["stats"]["proposed_moves"], 0)
        self.assertNotIn(DEST + empty, repeated["empty_dirs"])
        self.assertFalse(review["items"])

    def test_in_place_is_the_only_existing_root_allowed(self):
        output, review = plan(disc(DEST))
        self.assertFalse(review["items"])
        self.assertEqual(output["stats"]["files_by_status"], {"keep": len(FILES)})
        self.assertEqual(output["entries"][DEST + "/BDMV/index.bdmv"]["disc"]["target_root"], DEST)
        self.assertNotIn("disc_dirs", output)
        for occupied in (
            {"directories": [DEST]},
            {"directories": [DEST.upper()]},
            {"directories": ["Movies/AURORA (2020)"]},
            {"existing": ["Movies"]},
            {"existing": [DEST + "/Other.avi"]},
        ):
            with self.subTest(occupied=occupied):
                self.held(plan(disc(**occupied)))

    def test_two_discs_contending_for_the_same_movie_are_both_held(self):
        for title, ident in (("Aurora", 111), ("AURORA", 112), ("Unrelated", 111)):
            with self.subTest(title=title, ident=ident):
                other = f"_Incoming/B/{title} (2020)"
                ix = disc(ROOT, *(other + "/" + p for p in FILES))
                ix["rows"][other + "/movie.nfo"]["nfo"] = dict(NFO, title=title, tmdb=ident)
                result = plan(ix)
                self.held(result)
                self.held(result, other)
                self.assertFalse(result[0]["create_dirs"])

    def test_existing_ordinary_video_and_caption_proposals_win_their_root(self):
        video = "_Incoming/Other/Aurora.2020.mkv"
        caption = video[:-4] + ".en.srt"
        source = disc(ROOT, video, caption)
        decisions = {video: Decision("verified", WORK)}
        ordinary, _ = plan(snapshot(video, caption), decisions=decisions)
        result = plan(source, decisions=decisions)
        self.held(result)
        for p in (video, caption):
            self.assertEqual(result[0]["entries"][p], ordinary["entries"][p])

    def test_member_hold_or_conflicting_work_stops_the_whole_disc(self):
        member = ROOT + "/BDMV/STREAM/00001.m2ts"
        catalog = Catalog()
        catalog.add(dict(WORK, id=121), DEST.lower())
        for kwargs in (
            {"catalog": catalog},
            {"works": {"movie/111": dict(WORK, name="Unrelated")}},
            {"works": {"movie/111": dict(WORK, year="2021")}},
            {"works": {"movie/112": dict(WORK, id=112)}},
            {"corrections": {member: {"hold": True}}},
            {"corrections": {member: {"kind": "movie", "id": 12}}},
        ):
            with self.subTest(kwargs=kwargs):
                self.held(plan(disc(), **kwargs))
        output, _ = plan(
            disc(),
            works={"movie/111": dict(WORK, name="北极光", aliases=["Aurora"])},
            corrections={member: {"kind": "movie", "id": 111}},
        )
        self.assertEqual(output["entries"][member]["status"], "move")

    def test_partial_pending_or_special_members_cannot_auto_release_a_group(self):
        for change in ("pending", "unchanged", "special"):
            with self.subTest(change=change):
                ix = disc()
                row = ix["rows"][ROOT + "/BDMV/STREAM/00001.m2ts"]
                if change == "special":
                    row["kind"] = change
                else:
                    row["change"] = change
                self.held(plan(ix))

    def test_explicit_image_trailer_is_not_a_generic_extra_of_another_movie(self):
        for name in ("Anchor", "Beacon"):
            for marker in (None, "", ".partial"):
                with self.subTest(name=name, marker=marker):
                    main = ROOT + "/Aurora (2020)"
                    other = f"{ROOT}/{name} (2020)"
                    trailer = other + "-trailer"
                    extras = [trailer + ".mp4"]
                    if marker is not None:
                        extras.extend([trailer + ".nfo", trailer + ".en.srt"])
                    if marker:
                        extras.append(trailer + ".mp4" + marker)
                    ix = snapshot(main + ".iso", main + ".nfo", other + ".iso", other + ".nfo", *extras)
                    ix["rows"][main + ".nfo"]["nfo"] = NFO.copy()
                    for path in (other, trailer) if marker is not None else (other,):
                        ix["rows"][path + ".nfo"]["nfo"] = dict(NFO, title=name, tmdb=112)
                    output, review = plan(ix)
                    entries = output["entries"]
                    self.assertTrue(
                        set(entries[main + ".iso"]["disc"]["members"]).isdisjoint(
                            entries[other + ".iso"]["disc"]["members"]
                        )
                    )
                    self.assertEqual(entries[main + ".iso"]["status"], "move")
                    self.assertEqual(len(review["items"]), int(bool(marker)))
                    for src in extras:
                        self.assertEqual(entries[src]["disc_anchor"], other + ".iso")
                        self.assertEqual(
                            entries[src]["target"],
                            src if marker else f"Movies/{name} (2020)/{src.rsplit('/', 1)[-1]}",
                        )
                    again, after = plan(project(ix, output))
                    self.assertEqual(again["stats"]["proposed_moves"], 0)
                    self.assertEqual(set(after["items"]), set(review["items"]))

    def test_candidate_volume_with_a_loose_video_does_not_leave_its_set(self):
        other = ROOT + "/Disc 2/Aurora.2020.mkv"
        sub = ROOT + "/Disc 2/Aurora.2020.en.srt"
        paths = [ROOT + "/Disc 1/" + part for part in FILES[:-1]]
        for extra in ([], [ROOT + "/Disc 2/" + part for part in FILES[:-1]]):
            with self.subTest(extra=extra):
                ix = snapshot(ROOT + "/movie.nfo", *paths, other, sub, *extra)
                ix["rows"][ROOT + "/movie.nfo"]["nfo"] = NFO.copy()
                output, review = plan(ix, decisions={other: Decision("verified", WORK)})
                self.assertEqual(output["stats"]["proposed_moves"], 0)
                self.assertEqual(len(review["items"]), 1)
                members = next(iter(review["items"].values()))["disc"]["members"]
                self.assertIn(other, members)
                self.assertIn(sub, members)
                self.assertFalse(output["create_dirs"])

    def test_numbered_sets_require_one_format_in_both_orders(self):
        bd = FILES[:-1]
        dvd = ("VIDEO_TS/VIDEO_TS.IFO", "VIDEO_TS/VTS_01_0.IFO", "VIDEO_TS/VTS_01_1.VOB")
        for first, second in ((bd, bd), (dvd, dvd), (bd, dvd), (dvd, bd)):
            with self.subTest(first=first, second=second):
                paths = [
                    f"{ROOT}/Disc {i}/{part}"
                    for i, parts in enumerate((first, second), 1)
                    for part in parts
                ]
                ix = snapshot(ROOT + "/movie.nfo", *paths)
                ix["rows"][ROOT + "/movie.nfo"]["nfo"] = NFO.copy()
                result, review = plan(ix)
                self.assertEqual(result["stats"]["proposed_moves"], 7 if first == second else 0)
                self.assertEqual(len(review["items"]), int(first != second))
                if first != second:
                    self.assertFalse(result["create_dirs"])

    def test_incomplete_downloads_hold_every_member_even_without_version_ranking(self):
        for member in (
            "BDMV/STREAM/00002.m2ts.part",
            "BDMV/STREAM/00001.m2ts.aria2",
            "BDMV/PLAYLIST/2.mpls.partial",
            "Extras/Clip.incomplete.mp4",
        ):
            with self.subTest(member=member):
                ix = disc(ROOT, ROOT + "/" + member)
                self.held(plan(ix))
                self.held(plan(ix, quality={}))
        stem = ROOT + "/Aurora (2020)"
        for marker in (".aria2", ".!qB", ".part", ".partial"):
            with self.subTest(marker=marker):
                ix = snapshot(stem + ".iso", stem + ".nfo", stem + ".iso" + marker)
                ix["rows"][stem + ".nfo"]["nfo"] = NFO.copy()
                for quality in (None, {}):
                    result, review = plan(ix, quality=quality)
                    self.assertEqual(result["stats"]["proposed_moves"], 0)
                    self.assertFalse(result["create_dirs"])
                    self.assertEqual(list(review["items"]), [stem + ".iso"])
                    self.assertEqual(len(review["items"][stem + ".iso"]["disc"]["members"]), 3)

    def test_unknown_image_with_a_shared_identifier_cannot_split_the_set(self):
        for other in ("Aurora (2020) Disc 2", "Unknown edition"):
            with self.subTest(other=other):
                paths = [
                    f"_Incoming/{name}.{ext}"
                    for name in ("Aurora (2020)", other)
                    for ext in ("iso", "nfo")
                ]
                ix = snapshot(*paths)
                for path in paths:
                    if path.endswith(".nfo"):
                        ix["rows"][path]["nfo"] = NFO.copy()
                output, review = plan(ix)
                self.assertTrue(review["items"])
                self.assertEqual(output["stats"]["proposed_moves"], 0)
                self.assertFalse(output["create_dirs"])
                self.assertTrue(all(output["entries"][p]["status"] == "review" for p in paths))

    def test_empty_extra_cannot_be_accepted_as_complete_media(self):
        for relative in ("Extras/Clip.mkv", "Trailers/Preview.mp4", "Samples/Excerpt.ts"):
            with self.subTest(relative=relative):
                path = ROOT + "/" + relative
                ix = disc(ROOT, path)
                ix["rows"][path]["size"] = 0
                self.held(plan(ix))
                self.held(plan(ix, quality={}))

    def test_unrepresentable_relative_paths_hold_files_and_directories_together(self):
        for relative in ("BDMV/a\\b", "BDMV/CLIPINF/" + "空" * 86):
            with self.subTest(relative=relative):
                result = plan(disc(directories=[ROOT + "/" + relative]))
                self.held(result)
                self.assertFalse(result[0]["create_dirs"])

    def test_moving_a_neighbor_does_not_release_the_disc_on_projection(self):
        neighbor = ROOT + "/Other.2019.mkv"
        sub = neighbor[:-4] + ".en.srt"
        ix = disc(ROOT, neighbor, sub)
        other = dict(WORK, name="Other", year="2019", id=201)
        result = plan(ix, decisions={neighbor: Decision("verified", other)})
        self.held(result)
        self.assertEqual(result[0]["entries"][neighbor]["status"], "move")
        self.assertEqual(result[0]["entries"][sub]["related"], neighbor)
        repeated = plan(project(ix, result[0]))
        self.held(repeated)
        self.assertEqual(repeated[1]["items"].keys(), result[1]["items"].keys())
        self.assertEqual(repeated[0]["stats"]["proposed_moves"], 0)
