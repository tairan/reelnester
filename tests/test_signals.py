import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import probe as technical
from reelnester import signals


class ProbeTests(unittest.TestCase):
    def test_native_probe_rejects_a_replacement_with_the_same_size_and_mtime(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "film.mp4"
            path.write_bytes(b"orig")
            st = path.stat()
            row = dict(inode=st.st_ino, size=st.st_size, mtime=st.st_mtime_ns)

            def replace_file(video):
                video.rename(root / "backup")
                video.write_bytes(b"swap")
                os.utime(video, ns=(st.st_atime_ns, st.st_mtime_ns))
                return {"seconds": 900}

            with patch.object(technical, "read_info", side_effect=replace_file) as read:
                self.assertEqual(technical.probe(path.name, row, root, root / "cache"), {})
                self.assertEqual(technical.probe(path.name, row, root, root / "cache"), {})
                self.assertEqual(read.call_count, 1)
            self.assertFalse(list((root / "cache").glob("*.json")))
            with patch.object(technical, "read_info", return_value={"seconds": 900}):
                # A separate mount cannot use the remote inode as a local identity.
                self.assertEqual(
                    technical.probe(path.name, row, root, root / "cache", native=False), {"seconds": 900}
                )

    def test_return_clean_technical_data(self):
        data = {
            "streams": [
                {"codec_type": "audio", "codec_name": "aac"},
                {"codec_type": "video", "codec_name": "hevc", "height": 1080, "width": 1920},
            ],
            "format": {"duration": "3597.33", "tags": {"title": "untrusted release title"}},
        }
        self.assertEqual(
            technical.clean_info(data), {"seconds": 3597, "codec": "hevc", "height": 1080, "width": 1920}
        )

    def test_cache_invalidated(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            video = folder / "film.mp4"
            video.write_bytes(b"test")
            row = {"size": 4, "mtime": video.stat().st_mtime_ns}
            with patch.object(technical, "read_info", return_value={"seconds": 42}) as probe:
                for _ in range(2):
                    self.assertEqual(
                        technical.probe("film.mp4", row, folder, folder / "cache")["seconds"], 42
                    )
                self.assertEqual(probe.call_count, 1)
                self.assertEqual(
                    technical.probe("film.mp4", dict(row, size=5), folder, folder / "cache"), {}
                )
                self.assertEqual(technical.probe("../film.mp4", row, folder, folder / "cache"), {})
                self.assertEqual(probe.call_count, 1)


class FileSignals(unittest.TestCase):
    def signal(self, path, other=None):
        rows = {path: {"kind": "file", "change": "new"}, **(other or {})}
        return signals.extract(rows, {})[path]

    def test_special_inherits_series_and_episode_number(self):
        s = self.signal("_Review/NeedsIdentification/Movies/晨港/特别篇/01.mp4")
        self.assertEqual((s.kind, s.season, s.episode), ("tv", 0, 1))
        self.assertIn("晨港", s.titles)
        self.assertNotIn("特别篇", s.titles)

    def test_mixed(self):
        s = self.signal("TV Shows/未分类/Season 01/星帆.Starsail.S01E03.中英字幕.720p.mp4")
        self.assertEqual(s.titles, ("星帆", "Starsail"))
        self.assertEqual((s.season, s.episode), (1, 3))

    def test_does_not_inherit_parent_nfo(self):
        s = self.signal(
            "Movies/合集/独立剧集（前传 2024）/01.mp4",
            {
                "Movies/合集/tvshow.nfo": {"kind": "file", "nfo": {"type": "tvshow", "tmdb": 543}},
                "Movies/合集/独立剧集（前传 2024）/02.mp4": {"kind": "file", "change": "new"},
            },
        )
        self.assertEqual(s.kind, "tv")
        self.assertIsNone(s.nfo_id)
        self.assertEqual(s.year, "2024")

    def test_no_release_or_site(self):
        s = self.signal("Movies/Films/[广告 www.mysite.com]Real.Movies.2020.1080p.WEB-DL.mp4")
        self.assertIn("Real Movies", s.titles)
        self.assertFalse(any("mysite" in x for x in s.titles))

    def test_chinese_and_alternative_episode_codes(self):
        for name in ("云灯第六季第01集", "Example.SE06.01", "Example.S06E01"):
            s = self.signal("TV Shows/云灯/Season 06/" + name + ".mkv")
            self.assertEqual((s.season, s.episode), (6, 1))

    def test_only_incremental(self):
        rows = {
            p: {"kind": "file", "change": state}
            for p, state in [
                ("TV Shows/Stable/S01E01.mkv", "unchanged"),
                ("X-Art/Secret.mkv", "new"),
                ("Books/Others.mkv", "new"),
                ("_Review/Duplicates/Box/S01E01.mkv", "unchanged"),
                ("_Incoming/资源/Example.S02E01.mkv", "new"),
            ]
        }
        self.assertEqual(list(signals.extract(rows, {})), ["_Incoming/资源/Example.S02E01.mkv"])

    def test_unchanged_neighbour_prevents_unrelated_nfo(self):
        s = self.signal(
            "Movies/Group/Beta.mp4",
            {
                "Movies/Group/Alpha.nfo": {"kind": "file", "nfo": {"type": "movie", "tmdb": 123}},
                "Movies/Group/Alpha.mp4": {"kind": "file", "change": "unchanged"},
            },
        )
        self.assertIsNone(s.nfo_id)

    def test_system_in_review(self):
        f = "_Review/NeedsIdentification/Movies/#recycle/secret.mp4"
        self.assertFalse(signals.eligible(f, {"kind": "file", "change": "system"}))

    def test_combined_episodes(self):
        for name in ("Series.S01E01.E02", "Series.第1季第1-2集", "Series.S01E01E02"):
            self.assertIn("合并集号", self.signal("TV Shows/Series/" + name + ".mkv").flags)

    def test_source_identity_conflicts(self):
        s = self.signal(
            "Movies/Example/a.mkv",
            {
                "Movies/Example/a.nfo": {
                    "kind": "file",
                    "nfo": {"type": "movie", "tmdb": 456, "imdb": "tt10101"},
                },
                "Movies/Example/movie.nfo": {
                    "kind": "file",
                    "nfo": {"type": "movie", "tmdb": 456, "imdb": "tt20202"},
                },
            },
        )
        self.assertIn("作品 NFO 标识冲突", s.flags)

    def test_ranges_and_nfo(self):
        for stem in (
            "第1季第1集至第2集",
            "第1季第1集-第2集",
            "S01E01.EP02",
            "第1季第1集第2集",
            "S01E01-02",
            "S01E02.S02E03",
        ):
            with self.subTest(stem=stem):
                self.assertIn("合并集号", self.signal("TV Shows/Example/" + stem + ".mkv").flags)
        s = self.signal(
            "Example.S01E01.mkv",
            {
                "Example.S01E01.nfo": {
                    "kind": "file",
                    "nfo": {"type": "episodedetails", "conflicts": {"episode": ["1", "2"]}},
                }
            },
        )
        self.assertIn("分集 NFO 编号冲突", s.flags)

    def test_no_collector_nfo(self):
        s = self.signal(
            "_Incoming/Beta.S01E01.mp4",
            {
                "_Incoming/tvshow.nfo": {
                    "kind": "file",
                    "nfo": {"type": "tvshow", "title": "Alpha", "tmdb": 43},
                }
            },
        )
        self.assertIsNone(s.nfo_id)
        self.assertEqual(s.titles, ("Beta",))

    def test_same_stem_nfo_at_root(self):
        s = self.signal(
            "Example.mp4", {"Example.nfo": {"kind": "file", "nfo": {"type": "movie", "tmdb": 42}}}
        )
        self.assertEqual(s.nfo_id, 42)

    def test_nfo_ownership_uses_case_and_unicode_normalized_stems(self):
        example = self.signal(
            "_Incoming/Café.mp4",
            {
                "_Incoming/CAFE\u0301.NFO": {"kind": "file", "nfo": {"type": "movie", "tmdb": 12}},
            },
        )
        self.assertEqual(example.nfo_id, 12)
        show = self.signal(
            "TV Shows/Forest/Season 01/Forest.S01E01.mkv",
            {
                "TV Shows/Forest/TVShow.NFO": {"kind": "file", "nfo": {"type": "tvshow", "tmdb": 13}},
                "TV Shows/Forest/Season 01/forest.S01E01.nfo": {
                    "kind": "file",
                    "nfo": {"type": "episodedetails", "season": 1, "episode": 2},
                },
            },
        )
        self.assertEqual(show.nfo_id, 13)
        self.assertIn("分集 NFO 编号冲突", show.flags)
        renamed = self.signal(
            "Movies/Film/Film.mp4",
            {
                "Movies/Film/FILM.nfo": {"kind": "file", "nfo": {"type": "movie", "title": "Other"}},
            },
        )
        self.assertEqual(renamed.required_titles, ("Other",))

    def test_mixed_codes_and_following_range(self):
        for stem in ("第1集.S02E02", "第1季第1集.S02E02", "第1-2集", "第1至2集", "S01E01.第2集"):
            with self.subTest(stem=stem):
                self.assertIn("合并集号", self.signal("_Incoming/Example." + stem + ".mkv").flags)
        self.assertEqual(self.signal("_Review/NeedsIdentification-2/Example.mp4").titles, ("Example",))

    def test_bad_technical_cache_not_reused(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            file = root / "film.mp4"
            file.touch()
            row = {"mtime": file.stat().st_mtime_ns, "size": 0}
            with patch.object(technical, "read_info", return_value={"seconds": 120}):
                technical.probe(file.name, row, root, root / "cache")
                item = next((root / "cache").iterdir())
                for wrong in ("{", "[]", '{"seconds":"120"}'):
                    item.write_text(wrong)
                    self.assertEqual(
                        technical.probe(file.name, row, root, root / "cache"), {"seconds": 120}
                    )

    def test_quality_suffix_and_nfo_scope_priority(self):
        self.assertFalse(signals.code("Example.S01E01-720p")[-1])
        names = [
            ("Example", {"type": "movie", "title": "Example"}),
            ("movie", {"type": "movie", "title": "Other"}),
        ]
        for items in (names, names[::-1]):
            self.assertEqual(signals._scoped_nfo(items, "Example", False, [])["title"], "Example")
