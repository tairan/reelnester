"""Local fixtures for an applied archive, a read-only NAS journal, and file drift."""

import ast
import hashlib
import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reelnester import inventory as inv


def file(inode, size=4, mtime=1):
    return {"kind": "file", "inode": inode, "size": size, "mtime": mtime}


class InventoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "movies"
        self.root.mkdir()
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.row_factory = sqlite3.Row
        self.journal = self.base / "journal.sqlite"
        self.source = inv.Source(str(self.root), journal=str(self.journal))
        self._fixture()

    def _fixture(self):
        target = self.root / "done"
        target.mkdir()
        clip = target / "é.mp4"
        clip.write_bytes(b"clip")
        s = clip.stat()
        (self.root / "created").mkdir()
        (self.base / "index.json").write_bytes(b"{}")
        plan = {
            "entries": {"old": {"target": "done"}, "old/e\u0301.mp4": {"target": "done/e\u0301.mp4"}},
            "create_dirs": ["created"],
            "snapshot_sha256": hashlib.sha256(b"{}").hexdigest(),
        }
        raw = json.dumps(plan).encode()
        (self.base / "plan.json").write_bytes(raw)
        manifest = {
            "root": str(self.root),
            "root_inode": self.root.stat().st_ino,
            "plan": hashlib.sha256(raw).hexdigest(),
            "ops": [["", "created", "mkdir"], ["old", "done", "dir"]],
            "rows": {
                "old": ["dir", target.stat().st_ino],
                "old/é.mp4": ["file", s.st_ino, s.st_size, s.st_mtime_ns],
            },
        }
        key = inv.digest(manifest)
        (self.base / "verify.log").write_text(
            f"RUN aa status (2, 'applied') fingerprint {key}\nPASS all original inodes, file sizes, mtimes and final paths\n"
        )
        db = sqlite3.connect(self.journal)
        with db:
            db.executescript("""
                CREATE TABLE events(run,pos,state);
                CREATE TABLE runs(run,fingerprint,data);
                CREATE TABLE reservations(run,path,inode);
                INSERT INTO events VALUES ('aa',2,'applied');
            """)
            db.execute("INSERT INTO runs VALUES (?,?,?)", ("aa", key, json.dumps(manifest)))
            db.execute(
                "INSERT INTO reservations VALUES ('aa','created',?)",
                ((self.root / "created").stat().st_ino,),
            )
        db.close()

    def capture(self):
        return inv.capture(self.db, self.source, self.base)

    def test_archived_plan_changed_after_verified_capture(self):
        original = self.capture()
        snap = inv.load(self.db, original["scan_id"])
        self.assertEqual(inv.verified_archive(snap, self.base)["create_dirs"], ["created"])
        (self.base / "plan.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "archive changed"):
            inv.verified_archive(snap, self.base)

    def test_baseline_preserves_native_and_created(self):
        snap = self.capture()
        r = snap["rows"]["done/é.mp4"]
        self.assertEqual(
            (r["previous"], r["baseline_path"], r["change"]), ("old/é.mp4", "done/é.mp4", "unchanged")
        )
        self.assertEqual(snap["rows"]["created"]["change"], "unchanged")
        self.assertEqual(snap["missing"], [])
        self.assertIsNone(snap["rows"]["created"]["previous"])

    def test_scan_does_not_change_journal_or_tree(self):
        def identity():
            return {p: (p.lstat().st_mtime_ns, p.lstat().st_size) for p in self.base.rglob("*")}

        before = identity()
        self.assertEqual(self.capture(), self.capture())
        self.assertEqual(before, identity())
        self.assertEqual(self.db.execute("SELECT count(*) FROM scan_runs").fetchone()[0], 1)

    def test_file_changes_history_immutable(self):
        first = self.capture()
        (self.root / "done/é.mp4").rename(self.root / "next.mp4")
        (self.root / "new").touch()
        second = self.capture()
        self.assertEqual(second["rows"]["next.mp4"]["change"], "moved")
        self.assertEqual(second["rows"]["next.mp4"]["previous"], "old/é.mp4")
        self.assertEqual(second["missing"], [])
        self.assertEqual(second["rows"]["new"]["change"], "new")
        self.assertEqual(first, inv.load(self.db, first["scan_id"]))
        self.assertEqual(second, inv.load(self.db))
        self.assertEqual(self.capture()["rows"]["new"]["change"], "new")

    def test_modified_and_missing(self):
        p = self.root / "done/é.mp4"
        p.write_bytes(b"changed")
        self.assertEqual(self.capture()["rows"]["done/é.mp4"]["change"], "modified")
        p.unlink()
        self.assertEqual(self.capture()["missing"], ["done/é.mp4"])
        self.assertEqual(inv.load(self.db)["missing"], ["done/é.mp4"])

    def test_ambiguous_moves_not_inferred(self):
        baseline = {"a": ("original", ["file", 1, 4, 1]), "b": ("b", ["file", 1, 4, 1])}
        for before, now in [
            (baseline, {"moved": file(1)}),
            ({"a": baseline["a"]}, {"moved": file(1), "c": file(1)}),
        ]:
            changes, missing = inv._classify(now, before)
            self.assertEqual(changes["moved"]["change"], "new")
            self.assertEqual(missing, sorted(before))

    def test_verification_splits_system_noise(self):
        snap = self.capture()
        (self.root / "done/é.mp4").unlink()
        (self.root / "added").touch()
        (self.root / "done/.DS_Store").touch()
        (self.root / "@eaDir").mkdir()
        (self.root / "@eaDir/test").touch()
        report = inv.verify(snap, self.source)
        self.assertFalse(report["ok"])
        self.assertEqual(report["system"]["added"], ["@eaDir", "@eaDir/test", "done/.DS_Store"])
        self.assertEqual(report["added"], ["added"])
        self.assertEqual(report["missing"], ["done/é.mp4"])

    def test_links_not_followed_and_empty_dirs_retained(self):
        (self.root / "loop").symlink_to(self.root)
        (self.root / "empty").mkdir()
        snap = self.capture()
        self.assertEqual(snap["rows"]["loop"]["kind"], "special")
        self.assertEqual(snap["rows"]["empty"]["kind"], "dir")
        self.assertEqual(len(snap["rows"]), 5)

    def test_metadata_scope(self):
        movie = b"<movie><actor><tmdbid>2</tmdbid></actor><title>1923</title><tmdbid>9</tmdbid></movie>"
        (self.root / "movie.nfo").write_bytes(movie)
        episode = b'<episodedetails><episode>07</episode><uniqueid type="tmdb">12</uniqueid><fileinfo><streamdetails><video><codec>avc</codec></video></streamdetails></fileinfo></episodedetails>'
        (self.root / "S01E07.nfo").write_bytes(episode)
        (self.root / "bad.nfo").write_text("<invalid>")
        snap = self.capture()
        m = snap["rows"]["movie.nfo"]
        self.assertEqual(m["tmdb"], 9)
        self.assertEqual(m["nfo"]["title"], "1923")
        ep = snap["rows"]["S01E07.nfo"]
        self.assertNotIn("tmdb", ep)
        self.assertEqual(ep["nfo"]["episode"], 7)
        self.assertEqual(ep["nfo"]["tmdb"], 12)
        self.assertEqual(ep["nfo"]["stream"]["codec"], "avc")
        self.assertEqual(snap["rows"]["bad.nfo"]["nfo"]["error"], "invalid_xml")
        self.assertEqual(snap, inv.load(self.db))

    def test_conflicting_identifiers(self):
        data = b'<tvshow><tmdbid>1</tmdbid><uniqueid type="tmdb">2</uniqueid></tvshow>'
        meta = inv._metadata(data)
        self.assertNotIn("tmdb", meta)
        self.assertEqual(meta["conflicts"]["tmdb"], ["1", "2"])

    def test_failed_baseline_not_published(self):
        first = self.capture()
        for name in ("index.json", "plan.json", "verify.log"):
            p = self.base / name
            before = p.read_bytes()
            p.write_text("corrupt")
            with self.assertRaises(ValueError):
                self.capture()
            self.assertEqual(inv.load(self.db), first)
            p.write_bytes(before)

    def test_journal_state(self):
        db = sqlite3.connect(self.journal)
        with db:
            db.execute("INSERT INTO events VALUES ('aa',1,'running')")
        db.close()
        with self.assertRaisesRegex(ValueError, "not applied"):
            self.capture()
        self.journal.with_name(self.journal.name + "-wal").write_bytes(b"pending")
        with self.assertRaisesRegex(ValueError, "uncheckpointed"):
            self.capture()

    def test_ssh_reader_has_no_credentials_and_checks_digest(self):
        data = inv._native(self.root, self.journal)
        data["manifest"]["plan"] = "edited"

        def runner(cmd, **kwargs):
            self.assertIn("BatchMode=yes", cmd)
            program = kwargs["input"].decode()
            self.assertNotIn("secrets.enc", program)
            ast.parse(program, feature_version=(3, 8))
            return subprocess.CompletedProcess(cmd, 0, json.dumps(data).encode())

        with (
            patch.object(subprocess, "run", runner),
            self.assertRaisesRegex(ValueError, "unverified journal"),
        ):
            inv._scan(inv.Source(str(self.root), host="test-alias", journal=str(self.journal)))

    def test_invalid_local_entries_rejected(self):
        self.capture()
        self.db.execute("UPDATE scan_entries SET size=1")
        with self.assertRaisesRegex(ValueError, "damaged inventory"):
            inv.load(self.db)


class SourceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name).resolve()
        self.root = self.directory / "library"
        self.root.mkdir()
        self.source = inv.Source(str(self.root))
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def test_no_auto_promotion(self):
        (self.root / "example.mp4").write_bytes(b"sample")
        (self.root / ".DS_Store").touch()
        first = inv.capture(self.db, self.source)
        self.assertEqual(first["baseline_run"], "")
        self.assertEqual(first["rows"]["example.mp4"]["change"], "new")
        self.assertEqual(first["rows"][".DS_Store"]["change"], "system")
        self.assertEqual(first, inv.capture(self.db, self.source))
        approved = first["scan_id"]
        next_scan = inv.capture(self.db, self.source, baseline_scan=approved)
        self.assertEqual(next_scan["baseline_run"], approved)
        self.assertEqual(next_scan["rows"]["example.mp4"]["change"], "unchanged")
        self.assertEqual(first, inv.capture(self.db, self.source))
        self.assertEqual(next_scan, inv.load(self.db, next_scan["scan_id"]))

    def test_empty_then_added_then_removed(self):
        empty = inv.capture(self.db, self.source)
        self.assertEqual(empty["rows"], {})
        f = self.root / "entry"
        f.touch()
        later = inv.capture(self.db, self.source, baseline_scan=empty["scan_id"])
        self.assertEqual(later["rows"]["entry"]["change"], "new")
        f.unlink()
        report = inv.verify(later, self.source)
        self.assertEqual(report["missing"], ["entry"])
        self.assertFalse(report["ok"])
        self.assertEqual(
            inv.capture(self.db, self.source, baseline_scan=later["scan_id"])["missing"], ["entry"]
        )

    def test_no_mixed_modes(self):
        with self.assertRaisesRegex(ValueError, "together"):
            inv.capture(self.db, self.source, self.directory)
        legacy = inv.Source(self.source.root, journal=str(self.directory / "history.sqlite"))
        with self.assertRaisesRegex(ValueError, "together"):
            inv.capture(self.db, legacy)
        with self.assertRaisesRegex(ValueError, "select one"):
            inv.capture(self.db, legacy, self.directory, baseline_scan="baseline")

    def test_reject_other_root_and_unknown_id(self):
        with self.assertRaisesRegex(ValueError, "no saved scan"):
            inv.capture(self.db, self.source, baseline_scan="missing")
        first = inv.capture(self.db, self.source)
        other_root = self.directory / "other"
        other_root.mkdir()
        other = inv.Source(str(other_root))
        with self.assertRaisesRegex(ValueError, "source mismatch"):
            inv.capture(self.db, other, baseline_scan=first["scan_id"])
        with self.assertRaisesRegex(ValueError, "unknown scan"):
            inv.capture(self.db, self.source, baseline_scan="bad")
        with self.assertRaisesRegex(ValueError, "baseline changed"):
            inv.verify(first, other)

    def test_reject_catalog_inside_library(self):
        db = sqlite3.connect(self.root / "self.sqlite")
        self.addCleanup(db.close)
        with self.assertRaisesRegex(ValueError, "outside media root"):
            inv.capture(db, self.source)

    def test_sshd_stdin_and_binding(self):
        folder = self.root / "Été '钓鱼' \"电影\" $(do not run)"
        folder.mkdir()
        (folder / "a.mkv").touch()
        src = inv.Source(str(folder), "tester@archive")

        def emulate(cmd, **kwargs):
            self.assertEqual(cmd[-3:], ["--", "tester@archive", "python3 -B -"])
            self.assertNotIn(str(folder), " ".join(cmd))
            import sys

            return direct([sys.executable, "-B", "-"], **kwargs)

        direct = subprocess.run
        with patch.object(subprocess, "run", emulate):
            remote = inv.capture(self.db, src)
            self.assertTrue(inv.verify(remote, src)["ok"])
            observed = inv.verify(remote, src, ctimes={"a.mkv": None})
            current = (folder / "a.mkv").stat().st_ctime_ns
            self.assertEqual(observed["ctime"], {"a.mkv": current})
            self.assertTrue(inv.verify(remote, src, ctimes=observed["ctime"])["ok"])
            expired = inv.verify(remote, src, ctimes={"a.mkv": current - 1})
            self.assertFalse(expired["ok"])
            self.assertEqual(expired["changed"], ["a.mkv"])
        self.assertNotIn("ctime", remote["rows"]["a.mkv"])
        self.assertEqual(remote["rows"]["a.mkv"]["change"], "new")
        with self.assertRaisesRegex(ValueError, "source mismatch"):
            inv.capture(self.db, inv.Source(str(folder)), baseline_scan=remote["scan_id"])

    def test_reject_host_options(self):
        for host in ("-oProxyCommand=anything", "host name", "host;command", "\n"):
            with self.subTest(host=host), self.assertRaisesRegex(ValueError, "invalid SSH host"):
                inv.Source(self.source.root, host)
        with self.assertRaisesRegex(ValueError, "absolute path"):
            inv.Source("relative", "library")

    def test_sshd_errors_do_not_reveal_roots(self):
        source = inv.Source(self.source.root, "private-alias")
        with (
            patch.object(
                subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 1, b"", self.source.root.encode()),
            ),
            self.assertRaises(RuntimeError) as caught,
        ):
            inv.capture(self.db, source)
        self.assertNotIn(self.source.root, str(caught.exception))

    def test_inventory_transaction(self):
        self.db.execute("CREATE TABLE siblings(id INTEGER)")
        self.db.execute("INSERT INTO siblings VALUES (1)")
        inv.capture(self.db, self.source)
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual(self.db.execute("SELECT count(*) FROM siblings").fetchone()[0], 0)

    def test_episode_multivalue_conflicts(self):
        for source, expected in [
            (b"<episode>1</episode><episode>2</episode>", ["1", "2"]),
            (b"<episode>E01-02</episode>", ["E01-02"]),
            (b"<episode>-1</episode>", ["-1"]),
        ]:
            meta = inv._metadata(b"<episodedetails>" + source + b"</episodedetails>")
            self.assertNotIn("episode", meta)
            self.assertEqual(meta["conflicts"]["episode"], expected)

    def test_episode_numeric_normalization(self):
        meta = inv._metadata(
            b"<episodedetails><season>S00</season><episode>E03</episode><episode>3</episode></episodedetails>"
        )
        self.assertEqual(meta["season"], 0)
        self.assertEqual(meta["episode"], 3)
        self.assertNotIn("conflicts", meta)
