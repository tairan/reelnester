"""Local, synthetic examples for physical storage and optional exact-copy evidence."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reelnester import filematch, health_space

QUARANTINE = "_Review/Duplicates/"
PENDING = "_Review/NeedsIdentification-2/"


class HealthSpace(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.files = {}
        self.videos = set()

    def add(self, path, data=b"abc", *, link=None):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        if link:
            file.hardlink_to(self.root / link)
        else:
            file.write_bytes(data)
        self.files[path] = file
        if path.startswith("Movies/") and path.endswith(".mkv"):
            self.videos.add(path)

    def rows(self):
        rows = {}
        for path, file in self.files.items():
            st = file.stat()
            rows[path] = dict(
                kind="file",
                inode=st.st_ino,
                mtime=st.st_mtime_ns,
                ctime=st.st_ctime_ns,
                nlink=st.st_nlink,
                blocks=st.st_blocks,
                size=st.st_size,
            )
        return rows

    def measure(self, *, rows=None, hashing=True):
        return health_space.measure(
            self.root, self.rows() if rows is None else rows, self.videos, hash_duplicates=hashing
        )

    def test_storage_counts_all_regular_files_once_and_splits_review_zones(self):
        self.add("Movies/A.mkv")
        self.add(QUARANTINE + "A.mkv", link="Movies/A.mkv")
        self.add(QUARANTINE + "B.mp4", b"12345")
        self.add(QUARANTINE + "C.mp4", link=QUARANTINE + "B.mp4")
        self.add(PENDING + "D.mkv", b"xy")
        self.add("Movies/A.srt", b"s")
        rows = self.rows()
        rows["Movies"] = dict(kind="dir")
        rows["Movies/link"] = dict(kind="symlink")
        report = self.measure(rows=rows)
        summary = report["summary"]
        self.assertEqual((summary["paths"], summary["files"], summary["bytes"]), (6, 4, 11))
        unique = {row["inode"]: row["blocks"] for row in self.rows().values()}
        self.assertEqual(summary["allocated"], sum(unique.values()) * 512)
        self.assertEqual(summary["shared_bytes"], 3)
        self.assertEqual(summary["quarantine_bytes"], 5)
        self.assertEqual(summary["pending_bytes"], 2)
        self.assertEqual(summary["released_bytes"], 0)
        self.assertIsNone(summary["period_released_bytes"])
        self.assertEqual(summary["theoretical_bytes"], 0)
        self.assertEqual(report["duplicates"], [])
        self.assertEqual(report["files"][0]["zones"], ["library", "quarantine"])
        self.assertEqual(report["files"][0]["paths"], ["Movies/A.mkv", QUARANTINE + "A.mkv"])

    def test_missing_allocation_and_disabled_hash_are_unknown(self):
        self.add("Movies/A.mkv")
        self.add("Movies/B.mkv")
        rows = self.rows()
        rows["Movies/A.mkv"]["blocks"] = None
        with patch.object(filematch, "measure", side_effect=AssertionError):
            result = self.measure(rows=rows, hashing=False)
        summary = result["summary"]
        self.assertIsNone(summary["allocated"])
        self.assertIsNone(result["files"][0]["allocated"])
        self.assertEqual(summary["hash_status"], "skipped")
        self.assertEqual(summary["hash_candidates"], 2)
        self.assertEqual(summary["hashed_files"], 0)
        self.assertIsNone(summary["duplicate_groups"])
        self.assertIsNone(summary["theoretical_bytes"])
        self.assertEqual([f["hash_status"] for f in result["files"]], ["skipped", "skipped"])

    def test_compare_each_eligible_identity_once_finds_equal_nonfirst_files(self):
        self.add("Movies/A.mkv", b"xyz")
        self.add("Movies/B.mkv")
        self.add("Movies/B2.mkv", link="Movies/B.mkv")
        self.add(QUARANTINE + "C.MP4")
        self.add("Movies/empty.mkv", b"")
        self.add("Movies/unique.mkv", b"z")
        self.add(PENDING + "D.mkv")
        for name in ("BDMV/STREAM/00001.m2ts", "menu.iso", "clip.partial.mkv", "clip.srt", "sample.mkv"):
            self.add(QUARANTINE + name)
        before = self.rows()
        with (
            patch.object(filematch, "measure", wraps=filematch.measure) as compare,
            patch.object(filematch, "_digest", wraps=filematch._digest) as digest,
        ):
            report = self.measure()
        self.assertEqual(self.rows(), before)
        self.assertEqual(len(compare.call_args.args[1]), 2)
        self.assertEqual(digest.call_count, 3)
        summary = report["summary"]
        self.assertEqual(summary["hash_status"], "complete")
        self.assertEqual(summary["hash_candidates"], 3)
        self.assertEqual(summary["hashed_files"], 3)
        self.assertEqual(summary["duplicate_groups"], 1)
        self.assertEqual(summary["theoretical_bytes"], 3)
        (group,) = report["duplicates"]
        self.assertEqual(group["paths"], ["Movies/B.mkv", "Movies/B2.mkv", QUARANTINE + "C.MP4"])
        self.assertEqual(group["sha256"], hashlib.sha256(b"abc").hexdigest())
        self.assertEqual((group["files"], group["size"], group["bytes"]), (2, 3, 3))
        self.assertEqual(self.measure(rows=dict(reversed(list(before.items())))), report)

    def test_protected_library_copy_can_retain_the_content_but_cannot_be_freed(self):
        self.add("Movies/A.mkv")
        self.add(QUARANTINE + "A.mkv", link="Movies/A.mkv")
        self.add(QUARANTINE + "B.mp4")
        self.add("Movies/C.mkv")
        (self.root / "out-of-scope").hardlink_to(self.files["Movies/C.mkv"])
        report = self.measure()
        self.assertEqual(report["summary"]["theoretical_bytes"], 3)
        self.assertEqual(report["summary"]["external_bytes"], 3)
        (group,) = report["duplicates"]
        self.assertEqual(group["protected_files"], 2)
        self.assertTrue(group["protected_library"])
        self.assertEqual(report["files"][1]["external_links"], 1)

    def test_external_review_copy_cannot_replace_the_last_library_file(self):
        self.add("Movies/A.mkv")
        self.add(QUARANTINE + "B.mp4")
        (self.root / "out-of-scope").hardlink_to(self.files[QUARANTINE + "B.mp4"])
        report = self.measure()
        self.assertEqual(report["summary"]["quarantine_bytes"], 0)
        self.assertEqual(report["summary"]["shared_bytes"], 3)
        self.assertEqual(report["summary"]["theoretical_bytes"], 0)
        self.assertFalse(report["duplicates"][0]["protected_library"])

    def test_unreadable_copy_prevents_reporting_a_complete_total(self):
        for name in "ABC":
            self.add(f"Movies/{name}.mkv")
        original = filematch._digest

        def fail_one(path, key):
            return {"state": "unreadable"} if path.name == "A.mkv" else original(path, key)

        with patch.object(filematch, "_digest", side_effect=fail_one):
            report = self.measure()
        summary = report["summary"]
        self.assertEqual(summary["hash_status"], "incomplete")
        self.assertEqual(summary["hashed_files"], 2)
        self.assertIsNone(summary["theoretical_bytes"])
        self.assertIsNone(summary["duplicate_groups"])
        self.assertEqual(report["files"][0]["hash_status"], "unverified")
        self.assertEqual(report["duplicates"][0]["paths"], ["Movies/B.mkv", "Movies/C.mkv"])

    def test_hash_identity_must_match_the_inventory_ctime(self):
        self.add("Movies/A.mkv")
        self.add("Movies/B.mkv")
        rows = self.rows()
        rows["Movies/B.mkv"]["ctime"] -= 1
        result = self.measure(rows=rows)
        self.assertEqual(result["summary"]["hash_status"], "incomplete")
        self.assertIsNone(result["summary"]["theoretical_bytes"])
        self.assertEqual(result["duplicates"], [])

    def test_zero_allocated_blocks_are_known_and_empty_files_are_never_hashed(self):
        self.add("Movies/A.mkv", b"")
        self.add("Movies/B.mkv", b"")
        self.add("Movies/C.mkv")
        rows = self.rows()
        for row in rows.values():
            row["blocks"] = 0
        with patch.object(filematch, "measure", side_effect=AssertionError):
            report = self.measure(rows=rows)
        self.assertEqual([f["hash_status"] for f in report["files"]], ["empty", "empty", "unique_size"])
        summary = report["summary"]
        self.assertEqual(summary["hash_status"], "complete")
        self.assertEqual((summary["bytes"], summary["allocated"], summary["hash_candidates"]), (3, 0, 0))

    def test_only_video_aliases_appear_in_duplicate_evidence(self):
        self.add("Movies/A.srt")
        self.add("Movies/B.mkv", link="Movies/A.srt")
        self.add(PENDING + "D.mkv", link="Movies/A.srt")
        self.add(QUARANTINE + "C.mp4")
        report = self.measure()
        self.assertEqual(report["summary"]["shared_bytes"], 3)
        self.assertEqual(report["summary"]["pending_bytes"], 0)
        self.assertEqual(report["files"][0]["nlink"], 3)
        self.assertTrue(report["files"][0]["protected"])
        self.assertEqual(report["duplicates"][0]["paths"], ["Movies/B.mkv", QUARANTINE + "C.mp4"])
        self.assertEqual(report["duplicates"][0]["bytes"], 3)

    def test_impossible_link_count_cannot_claim_exclusive_space(self):
        self.add("Movies/A.mkv")
        self.add("Movies/B.mkv", link="Movies/A.mkv")
        rows = self.rows()
        for row in rows.values():
            row["nlink"] = 1
        with self.assertRaisesRegex(ValueError, "link count"):
            self.measure(rows=rows)
