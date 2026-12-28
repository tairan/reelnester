"""File-level comparisons on synthetic snapshots and disposable media."""

import hashlib
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import filematch


class FileMatchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.rows = {}

    def sample(self, name, data=b"content", *, link=None):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if link:
            path.hardlink_to(self.root / link)
        else:
            path.write_bytes(data)
        st = path.stat()
        self.rows[name] = dict(kind="file", inode=st.st_ino, size=st.st_size, mtime=st.st_mtime_ns)
        return name

    def test_only_nonempty_independent_equal_sizes_need_a_digest(self):
        a = self.sample("feature")
        b = self.sample("linked", link=a)
        small = self.sample("short", b"x")
        empty = self.sample("empty", b"")
        blank = self.sample("blank", b"")
        self.sample("unrelated")
        pairs = [(a, b), (a, small), (blank, empty)]
        with patch("hashlib.file_digest", side_effect=AssertionError("unnecessary read")):
            obs = filematch.measure(self.rows, pairs, self.root, native=True)
        self.assertEqual(set(obs), {a, b, small, empty, blank})
        self.assertFalse(any("sha256" in record for record in obs.values()))
        self.assertEqual(obs[empty]["state"], "empty")
        for pair, expected in zip(pairs, ("hardlink", "different", "unknown"), strict=True):
            self.assertEqual(filematch.relation(self.rows, *pair, obs, native=True), expected)

    def test_full_digest_reads_each_inode_once_and_survives_offline_replay(self):
        body = b"x" * (2**20 + 1)
        a = self.sample("feature.mkv", body)
        linked = self.sample("linked.mkv", link=a)
        b = self.sample("renamed.mp4", body)
        c = self.sample("last-byte.mkv", body[:-1] + b"y")
        pairs = [(a, b), (a, c), (a, linked), (b, c), (linked, b)]
        with patch("hashlib.file_digest", wraps=hashlib.file_digest) as read:
            obs = filematch.measure(self.rows, pairs, self.root, native=True)
        self.assertEqual(read.call_count, 3)
        self.assertEqual(obs[a]["sha256"], hashlib.sha256(body).hexdigest())
        self.assertEqual(obs[a]["sha256"], obs[linked]["sha256"])
        self.assertEqual(obs, json.loads(json.dumps(obs)))
        for p in self.root.iterdir():
            p.unlink()
        for pair, expected in zip(
            pairs, ("identical", "different", "hardlink", "different", "identical"), strict=True
        ):
            self.assertEqual(filematch.relation(self.rows, *pair, obs, native=True), expected)

    def test_mounted_reads_cannot_establish_remote_link_or_copy_identity(self):
        a, b = self.sample("a"), self.sample("b")
        linked = self.sample("alias", link=a)
        for row in self.rows.values():
            row.update(inode=1, mtime=row["mtime"] // 100 * 100)
        obs = filematch.measure(self.rows, [(a, b)], self.root, native=False)
        self.assertEqual(filematch.relation(self.rows, a, b, obs, native=False), "same_digest")
        self.assertEqual(filematch.relation(self.rows, a, b, obs, native=True), "unknown")
        with patch("hashlib.file_digest", side_effect=AssertionError("unnecessary read")):
            aliases = filematch.measure(self.rows, [(a, linked)], self.root, native=False)
        self.assertEqual(filematch.relation(self.rows, a, linked, aliases, native=False), "unknown")
        self.rows[b]["mtime"] += 100
        failed = filematch.measure(self.rows, [(a, b)], self.root, native=False)
        self.assertEqual(filematch.relation(self.rows, a, b, failed, native=False), "unknown")

    def test_reject_symlinks_unsafe_names_and_invalid_snapshots_before_hashing(self):
        a, b = self.sample("dir/a"), self.sample("b")
        (self.root / "alias").symlink_to(self.root / "dir")
        (self.root / "link").symlink_to(self.root / a)
        row = self.rows[a]
        for name, source in (
            ("link", row),
            ("alias/a", row),
            (str(self.root / a), row),
            ("dir/../dir/a", row),
            (a, dict(row, inode=row["inode"] + 1)),
            (a, dict(row, mtime=row["mtime"] + 1)),
            (a, dict(row, size=0)),
            (a, dict(row, kind="special")),
            (a, {}),
        ):
            with self.subTest(name=name, row=source):
                with self.assertRaises((OSError, ValueError)):
                    filematch.identity(self.root, name, source, native=True)
                rows = {name: source, b: self.rows[b]}
                with patch("hashlib.file_digest", side_effect=AssertionError("unnecessary read")):
                    obs = filematch.measure(rows, [(name, b)], self.root, native=True)
                self.assertEqual(filematch.relation(rows, name, b, obs, native=True), "unknown")

    def test_replacement_while_reading_the_other_file_invalidates_a_prior_digest(self):
        a, b = self.sample("a"), self.sample("b")
        replacement = self.root / self.sample("new")
        digest = hashlib.file_digest

        def replace(stream, algorithm):
            if os.fstat(stream.fileno()).st_ino == self.rows[b]["inode"]:
                stamp = self.rows[a]["mtime"]
                os.utime(replacement, ns=(stamp, stamp))
                replacement.replace(self.root / a)
            return digest(stream, algorithm)

        with patch("hashlib.file_digest", side_effect=replace):
            obs = filematch.measure(self.rows, [(a, b)], self.root, native=False)
        self.assertEqual(obs[a], {"state": "mismatch"})
        self.assertEqual(filematch.relation(self.rows, a, b, obs, native=False), "unknown")

    def test_replacement_before_open_never_reads_the_substitute(self):
        a, b = self.sample("a"), self.sample("b")
        replacement = self.root / self.sample("new")
        stamp = self.rows[a]["mtime"]
        os.utime(replacement, ns=(stamp, stamp))
        original = os.open

        def replace(path, flags):
            if path == self.root / a:
                replacement.replace(path)
            return original(path, flags)

        with (
            patch("os.open", side_effect=replace),
            patch("hashlib.file_digest", wraps=hashlib.file_digest) as read,
        ):
            obs = filematch.measure(self.rows, [(a, b)], self.root, native=False)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(obs[a], {"state": "mismatch"})
        self.assertIn("sha256", obs[b])

    def test_mixed_native_devices_cannot_prove_libraries_share_an_identity(self):
        a, b = self.sample("a"), self.sample("b")
        obs = filematch.measure(self.rows, [(a, b)], self.root, native=True)
        obs[a]["identity"][0] += 1
        self.assertEqual(filematch.relation(self.rows, a, b, obs, native=True), "unknown")

    def test_unreadable_or_incomplete_evidence_is_never_an_identity_match(self):
        a, b = self.sample("a"), self.sample("b")
        with patch("hashlib.file_digest", side_effect=OSError("private path")):
            obs = filematch.measure(self.rows, [(a, b)], self.root, native=True)
        self.assertEqual(obs[a], {"state": "unreadable"})
        self.assertEqual(filematch.relation(self.rows, a, b, obs, native=True), "unknown")
        good = filematch.measure(self.rows, [(a, b)], self.root, native=True)
        for value in ("", "z" * 64, None, []):
            bad = {p: dict(record, sha256=value) for p, record in good.items()}
            self.assertEqual(filematch.relation(self.rows, a, b, bad, native=True), "unknown")
