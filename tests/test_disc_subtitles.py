"""Synthetic inventories for subtitle directories at the base of an optical volume."""

import unittest
from copy import deepcopy

from reelnester.disc_subtitles import subtitles
from reelnester.tree import path_key
from tests.test_planner import snapshot

TITLE = "Aurora (2020)"
OWNER = path_key(TITLE)


class DiscSubtitles(unittest.TestCase):
    def match(self, root, *paths, owners=(OWNER,), videos=()):
        rows = snapshot(*paths)["rows"]
        before = deepcopy(rows)
        result = subtitles(rows, root, list(rows), set(owners), set(videos))
        self.assertEqual(result, subtitles(rows, root, list(reversed(rows)), set(owners), set(videos)))
        self.assertEqual(rows, before)
        return result

    def test_only_an_exclusive_directory_follows_the_image_at_any_depth(self):
        for root in ("", "_Incoming", "Shelf/Unsorted"):
            for name in ("Sub", "suBS", "Subtitles"):
                with self.subTest(root=root, name=name):
                    folder = f"{root}/{name}".lstrip("/")
                    files = {f"{folder}/AURORA (2020).zh-Hans.SRT", f"{folder}/{TITLE}.en.forced.ass"}
                    unrelated = f"{root}/Neighbor/Subs/{TITLE}.en.srt".lstrip("/")
                    self.assertEqual(
                        self.match(root, *files, unrelated, owners=(OWNER, "other"), videos=("movie",)),
                        ({OWNER: files | {folder}, "other": set()}, set(), set()),
                    )

    def test_a_dedicated_movie_may_use_short_title_and_language_only(self):
        root = "_Incoming/" + TITLE
        folder = root + "/Subs"
        paths = {folder + "/Aurora.en.srt", folder + "/zh.srt", folder + "/繁中.ass"}
        self.assertEqual(self.match(root, *paths), ({OWNER: paths | {folder}}, set(), set()))
        shared = folder + "/zh.srt"
        self.assertEqual(
            self.match(root, shared, owners=(OWNER, "beacon")),
            ({OWNER: {shared}, "beacon": set()}, {OWNER}, set()),
        )

    def test_a_numbered_volume_and_the_movie_are_one_owner(self):
        root = "_Incoming/" + TITLE + "/Disc 2"
        folder = root + "/Sub"
        paths = {folder + "/Disc 2.en.srt", folder + "/Aurora.zh.srt", folder + "/zh.srt"}
        self.assertEqual(
            self.match(root, *paths, owners=(OWNER, "disc 2")),
            ({OWNER: paths | {folder}, "disc 2": set()}, set(), set()),
        )

    def test_foreign_and_unidentified_captions_cannot_be_swept_into_a_movie(self):
        for root, other in (("_Incoming/" + TITLE, "Other (2020).en.srt"), ("_Incoming", "zh.srt")):
            with self.subTest(root=root):
                subtitle = f"{root}/Subs/{TITLE}.en.srt"
                unknown = f"{root}/Subs/{other}"
                self.assertEqual(
                    self.match(root, subtitle, unknown), ({OWNER: {subtitle}}, {OWNER}, {unknown})
                )

    def test_unassigned_public_captions_hold_the_possible_images_on_every_run(self):
        # Otherwise the image moves alone, leaving a guarded subtitle that moves on the next run.
        for path in ("Subs/zh.srt", "Subtitles/Other.en.srt"):
            with self.subTest(path=path):
                self.assertEqual(self.match("", path), ({OWNER: set()}, {OWNER}, {path}))
                self.assertEqual(
                    self.match("", path, owners=(OWNER, "other image")),
                    ({OWNER: set(), "other image": set()}, {OWNER, "other image"}, {path}),
                )

    def test_a_partial_subtitle_alone_holds_only_the_associated_disc(self):
        own = f"Subs/{TITLE}.en.srt"
        for marker in (".aria2", ".PART", ".!qB"):
            for paths in ({own + marker}, {own, own + marker}):
                with self.subTest(paths=paths):
                    self.assertEqual(
                        self.match("", *paths, owners=(OWNER, "beacon")),
                        ({OWNER: paths, "beacon": set()}, {OWNER}, set()),
                    )

    def test_two_images_can_never_split_or_duplicate_a_shared_directory(self):
        for other in ("Beacon (2019)", TITLE + ".en"):
            with self.subTest(other=other):
                key = path_key(other)
                a = f"Subs/{TITLE}.zh.srt"
                b = f"Subs/{other}.srt"
                contested = other.endswith(".en")
                self.assertEqual(
                    self.match("", a, b, owners=(OWNER, key)),
                    (
                        {OWNER: {a}, key: set() if contested else {b}},
                        {OWNER, key},
                        {b} if contested else set(),
                    ),
                )

    def test_ordinary_video_keeps_its_own_caption_without_changing_disc_file_members(self):
        root = "_Review/NeedsIdentification"
        own = f"{root}/Subs/{TITLE}.en.srt"
        other = f"{root}/Subs/Other.en.srt"
        self.assertEqual(
            self.match(root, own, other, videos=("other",)), ({OWNER: {own}}, {OWNER}, set())
        )
        self.assertEqual(
            self.match(root, own, videos=(OWNER + ".en",)), ({OWNER: {own}}, {OWNER}, set())
        )
        self.assertEqual(self.match(root, own)[0][OWNER], {own, root + "/Subs"})
        self.assertEqual(self.match(root, other, videos=("other",)), ({OWNER: set()}, set(), set()))

    def test_other_files_and_special_nodes_block_the_directory(self):
        own = f"Subs/{TITLE}.en.srt"
        for other in ("Subs/movie.mkv", "Subs/readme", "Subs/extra/notes"):
            with self.subTest(other=other):
                self.assertEqual(self.match("", own, other), ({OWNER: {own}}, {OWNER}, set()))
        rows = snapshot(own)["rows"]
        rows[own]["kind"] = "link"
        self.assertEqual(
            subtitles(rows, "", list(rows), {OWNER}, set()), ({OWNER: {own}}, {OWNER}, set())
        )
