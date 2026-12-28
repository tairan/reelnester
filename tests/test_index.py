"""Reconciliation is atomic, independent of events and separate from media execution."""

import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import index, index_walk, inventory
from reelnester.config import Settings


class IndexTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.media = self.base / "media"
        self.media.mkdir()
        self.state = self.base / "state"
        self.settings = Settings(state=self.state, root=str(self.media))
        self.path = self.state / "index" / "library.sqlite"
        self.config = self.base / "config.toml"
        self.config.write_text('root = "media"\nstate = "state"\n')

    def run_index(self, **kwargs):
        return index.command(self.settings, **kwargs)

    def dbrows(self, sql):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute(sql).fetchall()

    def compare_live(self):
        expected = inventory._native(self.media)["rows"]
        rows = self.dbrows("SELECT path,kind,inode,size,mtime,ctime,system,nfo FROM nodes")
        self.assertEqual(len(rows), len(expected))
        for path, kind, inode, size, mtime, ctime, system, nfo in rows:
            row = expected[path]
            self.assertEqual(
                (kind, int(inode), size, mtime), (row["kind"], row["inode"], row["size"], row["mtime"])
            )
            self.assertEqual(ctime, (self.media / path).lstat().st_ctime_ns)
            self.assertEqual(bool(system), inventory.system(path))
            self.assertEqual(json.loads(nfo) if nfo else None, row.get("nfo"))

    def events(self):
        return {
            (row["path"], row["change"], row["old_path"])
            for row in self.run_index(changes=True)["items"]
        }

    def test_lost_events_and_tree_rebuild_match_all_levels(self):
        (self.media / "A" / "B" / "Empty").mkdir(parents=True)
        for path in (
            "root.mp4",
            "A/direct.mkv",
            "A/B/episode.mkv",
            "A/B/side.srt",
            "A/.hidden",
            "A/._other",
        ):
            (self.media / path).write_bytes(b"test")
        (self.media / "A/link").symlink_to(self.base)
        first = self.run_index()
        self.assertEqual(first["nodes"], 10)
        self.compare_live()
        # No event source. Restoring a directory timestamp cannot hide child changes.
        old = (self.media / "A").stat()
        (self.media / "A/direct.mkv").write_bytes(b"larger test")
        (self.media / "A/B/side.srt").unlink()
        (self.media / "A/B/episode.mkv").rename(self.media / "A/renamed.mkv")
        (self.media / "A/B/new.mkv").write_bytes(b"added")
        os.utime(self.media / "A", ns=(old.st_atime_ns, old.st_mtime_ns))
        delta = self.run_index()
        self.assertEqual(delta["changes"], dict(new=1, modified=1, moved=1, missing=1))
        self.assertEqual(
            self.events(),
            {
                ("A/direct.mkv", "modified", None),
                ("A/B/side.srt", "missing", None),
                ("A/renamed.mkv", "moved", "A/B/episode.mkv"),
                ("A/B/new.mkv", "new", None),
            },
        )
        self.compare_live()
        self.assertEqual(self.run_index(rebuild=True)["tree_id"], delta["tree_id"])
        self.assertEqual(
            index.command(replace(self.settings, state=self.base / "fresh"))["tree_id"], delta["tree_id"]
        )

    def test_hard_links_do_not_claim_ambiguous_renames(self):
        (self.media / "old").mkdir()
        film = self.media / "old/movie.mkv"
        film.touch()
        twin = self.media / "twin.mkv"
        twin.hardlink_to(film)
        (self.media / "old/file.srt").write_text("one")
        self.run_index()
        (self.media / "old").rename(self.media / "new")
        self.run_index()
        self.assertEqual(
            self.events(),
            {
                ("new", "moved", "old"),
                ("new/file.srt", "moved", "old/file.srt"),
                ("old/movie.mkv", "missing", None),
                ("new/movie.mkv", "new", None),
            },
        )
        self.compare_live()
        twin.unlink()
        self.run_index()
        (self.media / "new/movie.mkv").rename(film := self.media / "back.mkv")
        twin.hardlink_to(film)
        self.assertEqual(self.run_index()["changes"], dict(new=2, modified=0, moved=0, missing=1))

    def test_same_path_replacement_precedes_move(self):
        path = self.media / "video.mkv"
        path.write_bytes(b"abc")
        self.run_index()
        other = self.media / "new.mkv"
        path.rename(other)
        path.write_bytes(b"abc")
        self.run_index()
        self.assertEqual(self.events(), {("new.mkv", "new", None), ("video.mkv", "modified", None)})

    def test_restore_mtime_does_not_reuse_edited_nfo(self):
        path = self.media / "film.nfo"
        path.write_text("<movie><title>A</title></movie>")
        old = path.stat()
        first = self.run_index()
        with patch.object(index_walk, "read_nfo", side_effect=AssertionError):
            self.assertEqual(self.run_index()["cache"], {"eligible": 1, "hits": 1})
        path.write_text("<movie><title>B</title></movie>")
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        current = self.run_index()
        self.assertEqual(current["cache"], {"eligible": 1, "hits": 0})
        self.assertEqual(self.events(), {("film.nfo", "modified", None)})
        self.assertNotEqual(first["tree_id"], current["tree_id"])
        self.compare_live()
        self.assertEqual(self.run_index(rebuild=True)["cache"]["hits"], 0)
        with patch("reelnester.index._CACHE_VERSION", 2):
            self.assertEqual(self.run_index()["cache"]["hits"], 0)

    def test_quiet_scan_reuses_index_without_rewriting_main_database(self):
        (self.media / "Film.mkv").write_bytes(b"one")
        self.run_index()
        before = self.path.stat(), self.path.read_bytes()
        result = self.run_index()
        self.assertFalse(any(result["changes"].values()))
        self.assertEqual(before[0].st_mtime_ns, self.path.stat().st_mtime_ns)
        self.assertEqual(before[1], self.path.read_bytes())

    def test_current_batch_is_pageable_after_noop_or_offline(self):
        for i in range(6):
            (self.media / f"{i}.mkv").touch()
        first = self.run_index()
        self.assertEqual(self.run_index()["changes"], dict(new=0, modified=0, moved=0, missing=0))
        self.media.rename(self.base / "gone")
        page = self.run_index(changes=True, limit=2)
        self.assertEqual(page["source"], first["source"])
        self.assertEqual(page["next_after"], 2)
        next_page = self.run_index(changes=True, batch=page["batch"], after=2, limit=4)
        self.assertEqual([r["path"] for r in next_page["items"]], [f"{i}.mkv" for i in range(2, 6)])
        self.assertIsNone(next_page["next_after"])
        with self.assertRaises(ValueError):
            self.run_index(changes=True, after=2)
        (self.base / "gone").rename(self.media)
        (self.media / "new").touch()
        self.run_index()
        with self.assertRaisesRegex(ValueError, "batch replaced"):
            self.run_index(changes=True, batch=first["batch"], after=2)

    def test_unavailable_or_replaced_mount_never_commits_even_on_rebuild(self):
        (self.media / "a.mkv").touch()
        first = self.run_index()
        last = self.run_index(changes=True)
        gone = self.base / "unmounted"
        self.media.rename(gone)
        with self.assertRaises(ValueError):
            self.run_index()
        self.media.mkdir()
        (self.media / "unrelated.mkv").touch()
        for args in ({}, {"rebuild": True}, {"confirm_empty": first["tree_id"]}):
            with self.assertRaisesRegex(ValueError, "source changed"):
                self.run_index(**args)
            self.assertEqual(last, self.run_index(changes=True))
        (self.media / "unrelated.mkv").unlink()
        self.media.rmdir()
        gone.rename(self.media)
        self.assertEqual(self.run_index()["tree_id"], first["tree_id"])

    def test_total_media_drop_is_held_even_with_system_files_and_remaining_sidecars(self):
        film = self.media / "film.mkv"
        film.touch()
        (self.media / "empty").mkdir()
        (self.media / "movie.nfo").write_text("<movie/>")
        (self.media / "#recycle").mkdir()
        (self.media / "#recycle/old.mkv").touch()
        first = self.run_index()
        film.unlink()
        for args in ({}, {"rebuild": True}, {"confirm_empty": "old"}):
            with self.assertRaisesRegex(ValueError, first["tree_id"]):
                self.run_index(**args)
            self.assertEqual(self.run_index(changes=True)["tree_id"], first["tree_id"])
        self.assertEqual(self.run_index(confirm_empty=first["tree_id"])["changes"]["missing"], 1)
        self.compare_live()

    def test_empty_dvd_mount_is_held_with_surviving_control_and_hidden_files(self):
        video = self.media / "Movies" / "Navy" / "VIDEO_TS"
        video.mkdir(parents=True)
        (video.parent / "movie.nfo").write_text("<movie/>")
        (video / "VIDEO_TS.IFO").touch()
        (video / "VTS_01_0.IFO").touch()
        body = video / "VTS_01_1.VOB"
        body.touch()
        for name in ("#recycle", ".hidden", "@eaDir"):
            backup = self.media / name
            backup.mkdir()
            (backup / "old.vob").touch()
        first = self.run_index()
        body.unlink()
        with self.assertRaisesRegex(ValueError, first["tree_id"]):
            self.run_index(rebuild=True)
        self.assertEqual(first["media"], 1)
        self.assertEqual(self.run_index(changes=True)["tree_id"], first["tree_id"])

    def test_empty_and_non_video_sources(self):
        self.assertIn("warning", self.run_index())
        item = self.media / "note.txt"
        item.touch()
        previous = self.run_index()
        item.unlink()
        with self.assertRaises(ValueError):
            self.run_index()
        self.assertEqual(self.run_index(confirm_empty=previous["tree_id"])["nodes"], 0)
        self.assertEqual(self.events(), {("note.txt", "missing", None)})

    def test_enumeration_failure_does_not_report_missing(self):
        (self.media / "clip.mkv").touch()
        (self.media / "second.mkv").touch()
        self.run_index()
        previous = self.run_index(changes=True)
        original = index_walk.walk

        def interrupted(root, origin):
            with closing(original(root, origin)) as walker:
                yield next(walker)
            raise OSError("sensitive filename")

        with patch.object(index_walk, "walk", interrupted):
            with self.assertRaisesRegex(ValueError, "index unavailable") as exc:
                self.run_index()
            self.assertNotIn("sensitive filename", str(exc.exception))
        self.assertEqual(self.run_index(changes=True), previous)

    def test_root_swapped_after_walk_blocks_existing_and_new_edits(self):
        film = self.media / "video.mkv"
        film.touch()
        self.run_index()
        previous = self.run_index(changes=True)
        (self.media / "new.mkv").touch()
        original = index._replace

        def swap(db):
            changes = original(db)
            self.media.rename(self.base / "old")
            self.media.mkdir()
            return changes

        with patch.object(index, "_replace", swap):
            with self.assertRaisesRegex(ValueError, "mount changed"):
                self.run_index()
        self.assertEqual(self.run_index(changes=True), previous)

    def test_real_exit_before_commit_and_retry(self):
        (self.media / "clip.mkv").touch()
        self.run_index()
        last = self.run_index(changes=True)
        (self.media / "clip.mkv").rename(self.media / "again.mkv")
        script = """
import os,sys
from reelnester import index
from reelnester.config import configure
replace=index._replace
def terminate(db):
    replace(db)
    os._exit(83)
index._replace=terminate
index.command(configure(sys.argv[1]))
"""
        self.assertEqual(
            subprocess.run([sys.executable, "-B", "-c", script, str(self.config)]).returncode, 83
        )
        self.assertEqual(self.run_index(changes=True), last)
        self.assertEqual(self.run_index()["changes"]["moved"], 1)
        self.compare_live()

    def test_does_not_authorize_or_replace_media_execution(self):
        self.state.mkdir()
        for name in ("index.json", "catalog.sqlite", "plan.json", "execution.json"):
            (self.state / name).write_bytes(b"preserve")
        (self.media / "clip.mkv").touch()
        self.run_index()
        for name in ("index.json", "catalog.sqlite", "plan.json", "execution.json"):
            self.assertEqual((self.state / name).read_bytes(), b"preserve")
        with patch("subprocess.run", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "mounted volume"):
                index.command(replace(self.settings, host="invalid"))
        with self.assertRaises(ValueError):
            index.command(replace(self.settings, state=self.media / "output"))

    def test_linked_database_or_sqlite_sidecar_must_not_write_a_media_inode(self):
        self.path.parent.mkdir(parents=True)
        movie = self.media / "holding.mkv"
        movie.touch()
        self.path.hardlink_to(movie)
        with self.assertRaisesRegex(ValueError, "unsafe index"):
            self.run_index()
        self.assertEqual(movie.read_bytes(), b"")
        self.path.unlink()
        self.run_index()
        before = self.path.read_bytes()
        for suffix in ("-journal", "-wal", "-shm"):
            with self.subTest(suffix=suffix):
                sidecar = self.path.with_name(self.path.name + suffix)
                sidecar.hardlink_to(movie)
                with self.assertRaisesRegex(ValueError, "unsafe index"):
                    self.run_index()
                self.assertTrue(sidecar.samefile(movie))
                self.assertEqual(movie.read_bytes(), b"")
                self.assertEqual(before, self.path.read_bytes())
                sidecar.unlink()

    def test_foreign_database_and_linked_outputs_are_refused(self):
        self.path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE preserve(data)")
        with self.assertRaisesRegex(ValueError, "unexpected index"):
            self.run_index()
        self.assertEqual(self.dbrows("SELECT * FROM preserve"), [])
        self.path.unlink()
        other = self.base / "other"
        other.write_bytes(b"preserve")
        for suffix in ("", "-wal", "-shm", "-journal"):
            name = self.path.with_name(self.path.name + suffix)
            name.symlink_to(other)
            with self.assertRaisesRegex(ValueError, "unsafe index"):
                self.run_index()
            name.unlink()
        self.assertEqual(other.read_bytes(), b"preserve")
