"""Exercise the producer boundary and the unmodified planner using disposable files."""

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from reelnester import demo, index_walk, inventory, pipeline
from reelnester.arrival_groups import observe, observe_group, plan
from reelnester.catalog import fingerprint
from reelnester.io import write
from tests.test_selection import probe


class ArrivalGroupsTest(unittest.TestCase):
    movie = "Blue.Observatory.2020.mp4"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.root = base / "intake"
        self.root.mkdir()
        self.settings = replace(demo.prepare(base / "state"), root=str(self.root))
        offline = patch("reelnester.providers.Store._json", side_effect=AssertionError("offline"))
        offline.start()
        self.addCleanup(offline.stop)

    def deliver(self, group, files):
        folder = self.root / group
        for name, data in files.items():
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        write(folder / ".ready.json", {"files": {p: len(data) for p, data in files.items()}})
        return folder

    def test_partition_and_reobserve_only_the_selected_group(self):
        self.deliver(".", {"root.mkv": b"root"})
        (self.root / ".DS_Store").touch()
        folder = self.deliver("one", {"deep/video.mkv": b"video"})
        (folder / ".DS_Store").touch()
        self.deliver("two", {"a.srt": b"x"})
        first = observe(self.root)
        self.assertEqual(set(first), {".", "one", "two"})
        self.assertEqual(set(first["."].files), {"root.mkv"})
        self.assertEqual(set(first["one"].files), {"one/deep/video.mkv"})
        self.assertEqual(first["one"].state, "")
        path = folder / "deep/video.mkv"
        info = path.stat()
        self.assertEqual(
            first["one"].files["one/deep/video.mkv"],
            dict(inode=info.st_ino, size=5, mtime=info.st_mtime_ns, ctime=info.st_ctime_ns),
        )
        with patch.object(index_walk, "walk", wraps=index_walk.walk) as scan:
            self.assertEqual(observe_group(self.root, "one"), first["one"])
            self.assertEqual(scan.call_args.args[0], folder)
        self.assertIsNone(observe_group(self.root, "absent"))
        for unsafe in ("..", "one/deep", "/"):
            with self.assertRaises(ValueError):
                observe_group(self.root, unsafe)

        self.deliver("three", {"x.mkv": b"new"})
        (self.root / "two/a.srt").write_bytes(b"more")
        updated = observe(self.root)
        for group in (".", "one"):
            self.assertEqual(updated[group], first[group])
        self.assertEqual(first["."], observe_group(self.root, "."))
        (folder / "deep/empty").mkdir()
        changed = observe(self.root)["one"]
        self.assertNotEqual(changed.observation, first["one"].observation)
        path.unlink()
        moved = observe(self.root)["one"]
        self.assertEqual(moved.ticket, first["one"].ticket)
        self.assertEqual(moved.state, "waiting")
        self.assertEqual(moved.files, {})

    def test_only_expected_absences_allow_recovery_after_a_partial_move(self):
        folder = self.deliver("one", {"film.mkv": b"video", "film.srt": b"caption"})
        (folder / "film.srt").unlink()
        missing = observe_group(self.root, "one")
        self.assertTrue(missing.missing_only)
        self.assertEqual(missing.state, "waiting")
        for name in (".ready.json.tmp", "deep/.ready.json", "temp.part"):
            with self.subTest(name=name):
                temporary = folder / name
                temporary.mkdir(parents=True)
                changed = observe_group(self.root, "one")
                self.assertEqual(changed.ticket, missing.ticket)
                self.assertEqual(changed.files, missing.files)
                self.assertFalse(changed.missing_only)
                temporary.rmdir()
        (folder / "film.mkv").write_bytes(b"changed")
        self.assertFalse(observe_group(self.root, "one").missing_only)
        (folder / "film.mkv").unlink()
        self.assertTrue(observe_group(self.root, "one").missing_only)

    def test_same_size_rewrite_and_republication_are_distinct(self):
        folder = self.deliver("one", {"film.mkv": b"one"})
        # A coarse filesystem may reuse the same ctime for two immediate writes.
        walk = index_walk.walk

        def earlier(*args, **kwargs):
            for node in walk(*args, **kwargs):
                yield node._replace(ctime=node.ctime - 1) if node.path.endswith("film.mkv") else node

        with patch.object(index_walk, "walk", earlier):
            before = observe(self.root)["one"]
        video = folder / "film.mkv"
        old = video.stat()
        video.write_bytes(b"two")
        os.utime(video, ns=(old.st_atime_ns, old.st_mtime_ns))
        after = observe(self.root)["one"]
        self.assertEqual(before.ticket, after.ticket)
        self.assertNotEqual(before.observation, after.observation)
        write(folder / ".ready.json", {"files": {"film.mkv": 3}})
        self.assertNotEqual(after.ticket, observe(self.root)["one"].ticket)

    def test_whole_delivery_waits_for_manifest_and_complete_payload(self):
        folder = self.deliver("one", {"video.mkv": b"video"})
        marker = folder / ".ready.json"
        marker.unlink()
        pending = observe(self.root)["one"]
        self.assertEqual((pending.state, pending.ticket), ("waiting", ""))
        for files in ({"video.mkv": 3}, {"other.mkv": 5}, {"video.mkv": 5, "missing.srt": 1}):
            write(marker, {"files": files})
            self.assertEqual(observe(self.root)["one"].state, "waiting")
        for i, name in enumerate(
            (
                "a.part",
                "A.MKV.!QB",
                "b.crdownload",
                "c.aria2",
                "d.xltd",
                "in.partial.mkv",
                ".temp",
                "deep/.busy/film.mkv",
                "movie.mkv.tmp",
                "a.idx",
                "a.sub",
                "empty.mkv",
            )
        ):
            self.deliver(str(i), {"video.mkv": b"ready", name: b"" if name == "empty.mkv" else b"x"})
        self.deliver("ok", {"video.mkv": b"ready", "a.idx": b"index", "a.sub": b"subtitle"})
        for name, group in observe(self.root).items():
            with self.subTest(name=name):
                self.assertEqual(group.state, "" if name == "ok" else "waiting")
                if group.state:
                    self.assertTrue(group.reason)

    def test_embedded_download_markers_and_literal_titles_are_distinct(self):
        held = (
            "partial.HR-HDTV",
            "part.NC-17",
            "download.AC3",
            "temp.EAC3",
            "partial.FLAC",
            "part.DDP",
            "incomplete.TrueHD7.1",
            "partial.Opus",
            "partial.MPEG2",
            "partial.XviD",
            "partial.DVD-Rip",
            "partial.Dolby.Digital",
            "partial.E-AC-3",
            "temp.AC-3",
            "download.ALAC",
            "temp.PCM",
            "partial.MLP",
            "part.WavPack",
            "download.HDR10",
            "temp.DV",
            "download.DolbyVision",
            "partial.1080p-WEB-DL",
            "download.WEB-DL-Group",
            "temp.1080p_x265",
            "temp.1080p-H264",
            "download.DTS",
            "download.Atmos",
            "temp.HDR10Plus",
            "download.BDRemux",
            "partial.720p60",
            "download.HDR10+",
            "temp.DOVI",
            "download.FHD",
            "partial.12bit",
            "download.8K",
            "temp.Dolby.Vision",
            "temp.DTS-HD.MA",
            "download.H.265",
            "tmp.other",
            "TeMp.1080p.H.264",
            "download.720p",
            "InComplete.BluRay",
            "partial.WEB-DL.HDR",
            "truncated.x265",
            "part.2160p",
            "downloading.H.264",
            "下载中.1080p",
            "未完成.HDR",
            "xltd.unknown",
            "CRDOWNLOAD.data",
            "!qB.foo",
            "aria2.hello",
            "temporary.download",
            "partial.zh-Hans",
        )
        titles = (
            "Part.2",
            "Part.I",
            "Part.Two",
            "Incomplete.Story",
            "Part2",
            "CD1",
            "The.Download.2020",
            "Temp.HDTVGuide",
            "The.Parts",
            "Partial.Moon",
            "Part.2.1080p.WEB-DL",
            "Part.I.DV",
            "Incomplete.Story.720p",
            "Temp.HDR10Preview",
            "Partial.NC-17Preview",
            "Partial.OpusGuide",
            "Incomplete.Flack",
            "Partial.Digital",
            "Temp.MPEG2Story",
            "Part.2.0",
        )
        for i, label in enumerate(held + titles):
            file = f"Test.S01E02.{label}.mkv"
            self.deliver(str(i), {file: b"test"})
        groups = observe(self.root)
        for i, label in enumerate(held + titles):
            with self.subTest(label=label):
                self.assertEqual(groups[str(i)].state, "waiting" if label in held else "")

    def test_strict_utf8_schema_relative_names_and_aliases(self):
        self.deliver("valid", {"safe.mkv": b"data"})
        marker = self.root / "bad/.ready.json"
        marker.parent.mkdir()
        for raw in (
            b"\xff",
            b"[]",
            b"{}",
            b'{"files":{}}',
            b'{"files":{"film":true}}',
            b'{"files":{"film":-1}}',
            b'{"files":{"film":1.0}}',
            b'{"files":{"x":1,"x":2}}',
            b'{"files":{"x":1},"files":{"y":2}}',
            b'{"files":{"x":1},"target":"outside"}',
            b'{"files":{"A":1,"a":1}}',
            b'{"files":{"x":1},"id":99}',
            b'{"files":{"x":1},"strategy":"move"}',
        ):
            with self.subTest(raw=raw):
                marker.write_bytes(raw)
                groups = observe(self.root)
                self.assertEqual(groups["bad"].state, "review")
                self.assertEqual(groups["valid"].state, "")
        for name in ("", "a//b", "./a", "../a", "/a", "a/../b", "a\\b", ".ready.json", "a/.ready.json"):
            with self.subTest(name=name):
                write(marker, {"files": {name: 1}})
                self.assertEqual(observe(self.root)["bad"].state, "review")
        write(self.root / ".ready.json", {"files": {"valid/safe.mkv": 4}})
        self.assertEqual(observe(self.root)["."].state, "review")

    def test_links_and_special_nodes_never_supply_files_or_markers(self):
        source = self.deliver("one", {"file.mkv": b"data"}) / "file.mkv"
        other = self.deliver("two", {})
        (other / "file.mkv").hardlink_to(source)
        self.deliver("sym", {"file.mkv": b"x"}).joinpath("link").symlink_to(source)
        os.mkfifo(self.deliver("fifo", {"video.mkv": b"q"}) / "pipe")
        (self.root / "alias").mkdir()
        (self.root / "alias/.ready.json").symlink_to(self.root / "one/.ready.json")
        groups = observe(self.root)
        self.assertEqual(set(groups), {"one", "two", "sym", "fifo", "alias"})
        self.assertTrue(all(group.state == "review" for group in groups.values()))
        self.assertFalse(groups["alias"].ticket)

    def test_unreadable_delivery_is_isolated_but_full_index_still_fails(self):
        self.deliver("101", {self.movie: b"first"})
        bad = self.deliver("102", {self.movie: b"second"})
        ready = observe(self.root)
        self.assertTrue(all(not group.state for group in ready.values()))
        denied = bad.stat().st_ino
        scan = os.scandir

        def inaccessible(fd):
            if os.fstat(fd).st_ino == denied:
                raise PermissionError("unreadable")
            return scan(fd)

        with patch("os.scandir", side_effect=inaccessible):
            with self.assertRaises(PermissionError):
                list(index_walk.walk(self.root, index_walk.stamp(self.root)))
            groups = observe(self.root)
            self.assertEqual(groups["101"], ready["101"])
            self.assertEqual(groups["102"].state, "review")
            self.assertTrue(groups["102"].reason)
            self.assertFalse(groups["102"].files)
            self.assertFalse(groups["102"].missing_only)
            self.assertEqual(observe_group(self.root, "102").state, "review")
            self.assertEqual(
                plan(self.settings, groups["101"])["entries"]["101/" + self.movie]["media"]["id"], 902
            )
        self.assertEqual(observe(self.root), ready)

    def test_mutating_subtree_does_not_leak_partial_results(self):
        self.deliver("good", {"video.mkv": b"first"})
        folder = self.deliver("bad", {"deep/movie.mkv": b"second"})
        before = observe(self.root)
        scan = os.scandir
        unstable = folder / "deep"

        def changed(fd):
            if os.fstat(fd).st_ino == unstable.stat().st_ino:
                os.utime(unstable, (1, 1))
            return scan(fd)

        with patch("os.scandir", side_effect=changed):
            groups = observe(self.root)
            self.assertEqual(groups["good"], before["good"])
            self.assertEqual(groups["bad"].state, "review")
            self.assertFalse(groups["bad"].ticket)
            self.assertFalse(groups["bad"].files)
            unstable = self.root
            with self.assertRaisesRegex(ValueError, "directory changed"):
                observe(self.root)
        with patch("os.scandir", side_effect=PermissionError), self.assertRaises(PermissionError):
            observe(self.root)

    def test_rechecking_root_files_never_descends_into_siblings(self):
        self.deliver(".", {self.movie: b"root"})
        self.deliver("child", {"video.mkv": b"child"})
        direct = observe(self.root)["."]
        with patch("os.scandir", wraps=os.scandir) as scan:
            self.assertEqual(observe_group(self.root, "."), direct)
            self.assertEqual(scan.call_count, 1)

    def test_marker_directory_is_never_a_delivery(self):
        (self.root / ".ready.json").mkdir()
        (self.root / ".ready.json/inside.mkv").write_bytes(b"x")
        groups = observe(self.root)
        self.assertEqual(set(groups), {"."})
        self.assertEqual((groups["."].state, groups["."].files), ("review", {}))

    def test_failed_reads_do_not_block_other_deliveries(self):
        self.deliver("valid", {"video.mkv": b"feature"})
        folder = self.deliver("bad", {"movie.nfo": b"<movie/>"})
        with patch.object(index_walk, "read_nfo", side_effect=PermissionError):
            groups = observe(self.root)
        self.assertEqual(groups["bad"].state, "review")
        self.assertTrue(groups["bad"].ticket)
        self.assertFalse(groups["valid"].state)
        (folder / ".ready.json").write_bytes(b" " * ((1 << 20) + 1))
        groups = observe(self.root)
        self.assertEqual((groups["bad"].state, groups["bad"].ticket), ("review", ""))
        self.assertFalse(groups["valid"].state)

    def test_canonical_snapshot_replays_without_marker_or_other_group(self):
        files = {
            self.movie: b"video",
            "Blue.Observatory.2020.en.srt": b"caption",
            "Blue.Observatory.2020.nfo": b"<movie><title>Blue Observatory</title></movie>",
        }
        self.deliver("Leaf", files)
        self.deliver("unknown", {"unknown.mkv": b"?"})
        native = inventory._native(self.root)
        group = observe(self.root)["Leaf"]
        with patch.object(pipeline, "_replay", wraps=pipeline._replay) as replay:
            result = plan(self.settings, group)
            index = replay.call_args.args[0]
        rows = {p: row for p, row in native["rows"].items() if p in group.files or p == "Leaf"}
        self.assertEqual(index["rows"], inventory._classify(rows, {})[0])
        for field in ("scan_id", "evidence_id", "plan_id"):
            self.assertRegex(result[field], "^[0-9a-f]{64}$")
        entries = result["entries"]
        self.assertEqual(entries.keys(), group.files.keys())
        video = "Leaf/" + self.movie
        self.assertEqual(entries[video]["media"]["id"], 902)
        self.assertEqual(
            entries[video]["target"], "Movies/Blue Observatory (2020)/Blue Observatory (2020).mp4"
        )
        for path in entries.keys() - {video}:
            self.assertEqual(entries[path]["related"], video)
        self.assertEqual(result, plan(self.settings, observe(self.root)["Leaf"]))
        self.assertEqual(native, inventory._native(self.root))
        self.assertFalse((self.settings.state / "catalog.sqlite").exists())
        with (
            patch.object(pipeline, "_replay", return_value=None),
            self.assertRaisesRegex(ValueError, "重放"),
        ):
            plan(self.settings, group)

    def test_any_unresolved_member_prevents_the_whole_plan(self):
        for name, files in (
            ("unknown", {"Unknown.mkv": b"?"}),
            ("side", {self.movie: b"x", "unrelated.srt": b"?"}),
            ("other", {self.movie: b"x", "payload.txt": b"text"}),
            ("books", {self.movie: b"x"}),
            ("disc", {"BDMV/STREAM/00001.m2ts": b"disc"}),
            ("iso", {"Blue.Observatory.2020.iso": b"disc"}),
        ):
            self.deliver(name, files)
            with self.subTest(name=name), self.assertRaises(ValueError):
                plan(self.settings, observe_group(self.root, name))

    def test_only_corrections_for_this_group_are_considered_and_must_match(self):
        self.deliver("Leaf", {self.movie: b"feature"})
        group = observe(self.root)["Leaf"]
        video = "Leaf/" + self.movie
        corrections = self.root.parent / "corrections.json"
        settings = replace(self.settings, corrections=corrections)
        write(corrections, {"another/unknown.mp4": {"hold": True}})
        self.assertEqual(plan(settings, group), plan(self.settings, group))
        write(corrections, {video: dict(source="test", fingerprint="stale", hold=True)})
        with self.assertRaisesRegex(ValueError, "stale review"):
            plan(settings, group)
        value = fingerprint({"kind": "file", **group.files[video]})
        write(corrections, {video: dict(source="test", fingerprint=value, hold=True)})
        with self.assertRaises(ValueError):
            plan(settings, group)

    def test_quality_review_and_duplicate_companion_are_scoped_to_one_group(self):
        self.deliver("another", {self.movie: b"x"})
        other = self.movie.removesuffix(".mp4")
        self.deliver("Leaf", {self.movie: b"video", other + ".mkv": b"2", other + ".en.srt": b"sub"})
        group = observe(self.root)["Leaf"]
        with self.assertRaises(ValueError):
            plan(self.settings, group)
        # Give each version an unambiguous companion binding.
        (self.root / "Leaf" / (other + ".mkv")).unlink()
        second = "Leaf/" + other + ".mkv"
        self.deliver("Leaf", {self.movie: b"video", second: b"2", other + ".en.srt": b"sub"})
        group = observe(self.root)["Leaf"]
        a, b = "Leaf/" + self.movie, "Leaf/" + second
        streams = {a: probe(seconds=5700), b: probe(3840, seconds=5700)}
        with (
            patch("reelnester.probe.measure", return_value=streams),
            patch("reelnester.probe.measure_quality", return_value=streams) as measure,
        ):
            entries = plan(replace(self.settings, best_version=True), group)["entries"]
            self.assertEqual(set(measure.call_args.args[1]), {a, b})
        self.assertEqual(entries[b]["status"], "move")
        for path in (a, "Leaf/" + other + ".en.srt"):
            self.assertEqual(entries[path]["status"], "duplicate")
            self.assertEqual(entries[path]["winner"], b)
            self.assertTrue(entries[path]["target"].startswith("_Review/Duplicates/"))
