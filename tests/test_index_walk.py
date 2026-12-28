import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from reelnester import index_walk, inventory


class IndexWalkTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "library"
        self.root.mkdir()
        self.origin = index_walk.stamp(self.root)

    def scan(self):
        return index_walk.walk(self.root, self.origin)

    def test_all_levels_match_native_inventory(self):
        folder = self.root / ".hidden"
        (folder / "empty").mkdir(parents=True)
        (folder / "@EaDir").mkdir()
        (folder / "@EaDir" / "skip.nfo").write_bytes(b"<movie/>")
        (folder / "episode.NFO").write_bytes(b"<episodedetails><episode>E03</episode></episodedetails>")
        (folder / "link.nfo").symlink_to("episode.NFO")
        (folder / "loop").symlink_to(self.root)
        (folder / "broken").symlink_to("absent")
        os.mkfifo(folder / "pipe.nfo")
        (self.root / ".DS_Store").touch()
        direct = self.root / "影片 'x'.mkv"
        direct.write_bytes(b"synthetic")
        (folder / "copy.mkv").hardlink_to(direct)

        legacy = inventory._native(self.root)["rows"]
        nodes = {node.path: node for node in self.scan()}
        self.assertEqual(nodes.keys(), legacy.keys())
        for path, row in legacy.items():
            node = nodes[path]
            with self.subTest(path=path):
                self.assertEqual(node.ctime, (self.root / path).lstat().st_ctime_ns)
                self.assertEqual(node.system, inventory.system(path))
                for field in ("kind", "inode", "size", "mtime"):
                    self.assertEqual(getattr(node, field), row[field])
                self.assertEqual(index_walk.cacheable(node), "nfo" in row)
                if "nfo" in row:
                    self.assertEqual(index_walk.read_nfo(self.root, node), row["nfo"])

    def test_unavailable_or_noncanonical_root(self):
        link = self.root.with_name("link")
        link.symlink_to(self.root)
        child = self.root / "child"
        child.mkdir()
        file = self.root / "file"
        file.touch()
        for path in (link, link / "child", child / "..", file, self.root / "absent", Path(".")):
            with self.subTest(path=path), self.assertRaises((ValueError, OSError)):
                index_walk.stamp(path)
        self.root.rename(self.root.with_name("previous"))
        self.root.mkdir()
        with self.assertRaises(ValueError):
            list(self.scan())

    def test_stream_detects_directory_change_while_open(self):
        folder = self.root / "folder"
        folder.mkdir()
        (folder / "first").touch()
        iterator = self.scan()
        self.assertEqual(next(iterator).path, "folder")
        self.assertEqual(next(iterator).path, "folder/first")
        (folder / "second").touch()
        os.utime(folder, (1, 1))
        with self.assertRaises(ValueError):
            list(iterator)

    def test_root_replaced_during_walk(self):
        (self.root / "file").touch()
        iterator = self.scan()
        next(iterator)
        self.root.rename(self.root.with_name("offline"))
        self.root.mkdir()
        with self.assertRaises((ValueError, OSError)):
            list(iterator)

    def test_nested_mount_rejected_before_yield(self):
        with patch.object(os, "scandir") as scan:
            entry = Mock()
            entry.name = "mount"
            entry.stat.return_value = SimpleNamespace(st_dev=self.origin[0] + 1)
            scan.return_value.__enter__.return_value = [entry]
            with self.assertRaises(ValueError):
                next(self.scan())

    def test_unreadable_directory_aborts_walk(self):
        (self.root / "child").mkdir()
        iterator = self.scan()
        self.assertEqual(next(iterator).path, "child")
        with (
            patch.object(os, "scandir", side_effect=PermissionError),
            self.assertRaises(PermissionError),
        ):
            list(iterator)

    def test_nfo_limit_and_errors(self):
        nfo = self.root / "info.nfo"
        limit = 1 << 20
        for data, expected in (
            (b"<movie/>".ljust(limit), {"type": "movie"}),
            (b"x" * (limit + 1), {"error": "too_large"}),
            (b"broken", {"error": "invalid_xml"}),
        ):
            nfo.write_bytes(data)
            (node,) = self.scan()
            self.assertEqual(index_walk.read_nfo(self.root, node), expected)

    def test_nfo_changed_before_and_during_read(self):
        nfo = self.root / "info.nfo"
        nfo.write_bytes(b"<movie/>")
        (node,) = self.scan()
        nfo.write_bytes(b"<tvshow/>")
        with self.assertRaises(ValueError):
            index_walk.read_nfo(self.root, node)
        (node,) = self.scan()
        with patch.object(inventory, "_metadata", side_effect=lambda data: nfo.write_bytes(b"changed")):
            with self.assertRaises(ValueError):
                index_walk.read_nfo(self.root, node)

    def test_nfo_parent_link_to_same_file_is_rejected(self):
        folder = self.root / "folder"
        folder.mkdir()
        (folder / "info.nfo").write_bytes(b"<movie/>")
        (node,) = (n for n in self.scan() if index_walk.cacheable(n))
        moved = folder.rename(self.root.with_name("moved"))
        folder.symlink_to(moved)
        with self.assertRaises((ValueError, OSError)):
            index_walk.read_nfo(self.root, node)
