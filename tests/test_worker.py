"""Exercise the standalone worker with disposable files and fault injection."""

import ast
import errno
import hashlib
import inspect
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from reelnester import worker


def fingerprint(manifest):
    return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()


def snapshot(root):
    rows = {}
    for path in root.rglob("*"):
        st = path.lstat()
        rows[str(path.relative_to(root))] = (
            ["dir", st.st_ino] if path.is_dir() else ["file", st.st_ino, st.st_size, st.st_mtime_ns]
        )
    return rows


class WorkerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "media"
        self.state = self.base / "journal"
        self.src = "_Review/NeedsIdentification/星空.mkv"
        self.dst = "Movies/星空 (2020)/星空 (2020).mkv"
        self.old = "Movies/星空 (2020)/星空 (2020) [720p].mp4"
        self.dup = "_Review/Duplicates/version/old.mp4"
        for p in (self.src, self.old, "@eaDir/stream", ".hidden", "Books/index.txt"):
            path = self.root / p
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(p.encode())
        self.rows = snapshot(self.root)
        st = self.root.stat()
        self.manifest = dict(
            schema=1,
            root=str(self.root),
            root_inode=st.st_ino,
            device=st.st_dev,
            plan_id="c" * 64,
            scan_id="d" * 64,
            rows=self.rows,
            dirs=["_Review/Duplicates", "_Review/Duplicates/version"],
            moves={self.src: self.dst, self.old: self.dup},
        )

    def call(self, action, **kw):
        if action in {"preflight", "apply"}:
            kw.setdefault("manifest", self.manifest)
        if action == "apply":
            kw.setdefault("fingerprint", fingerprint(kw["manifest"]))
        return worker.execute(self.root, self.state, action, **kw)

    def test_self_contained_and_read_only(self):
        source = inspect.getsource(worker)
        ast.parse(source, feature_version=(3, 8))
        namespace = {}
        exec(compile(source, "worker.py", "exec"), namespace)
        result = namespace["execute"](self.root, self.state, "preflight", manifest=self.manifest)
        self.assertEqual(result["fingerprint"], fingerprint(self.manifest))
        self.assertEqual((result["files"], result["directories"]), (2, 2))
        self.assertEqual(self.call("status")["state"], "empty")
        self.assertFalse(self.state.exists())
        self.assertEqual(snapshot(self.root), self.rows)

    def test_stage_inventory_uses_a_fresh_view_of_the_pinned_directory(self):
        # On Btrfs the first read after adding links can reuse the previous empty view.
        stage = self.base / "stage"
        stage.mkdir()
        fd = os.open(stage, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        self.assertEqual(worker._contents(fd, self.manifest), {})
        (stage / "p0").hardlink_to(self.root / self.src)
        stage.rename(self.base / "pinned")
        stage.mkdir()
        listdir = os.listdir

        def stale_view(handle):
            return [] if handle == fd else listdir(handle)

        with patch.object(worker.os, "listdir", side_effect=stale_view):
            self.assertEqual(worker._contents(fd, self.manifest), {"p0": self.rows[self.src]})

    def test_apply_and_reverse(self):
        result = self.call("apply")
        self.assertEqual(result["state"], "applied")
        self.assertEqual((result["position"], result["operations"]), (4, 4))
        self.assertEqual(result["fingerprint"], fingerprint(self.manifest))
        self.assertEqual(result["plan_id"], self.manifest["plan_id"])
        self.assertEqual(result, self.call("status"))
        self.assertEqual(json.loads(json.dumps(result)), result)
        after = snapshot(self.root)
        for src, dst in self.manifest["moves"].items():
            self.assertNotIn(src, after)
            self.assertEqual(after[dst], self.rows[src])
            self.assertEqual((self.root / dst).read_bytes(), src.encode())
        self.assertEqual(result["created"], {p: after[p][1] for p in self.manifest["dirs"]})
        self.assertEqual(self.call("resume", run_id=result["run_id"]), result)
        back = self.call("rollback", run_id=result["run_id"])
        self.assertEqual((back["state"], back["position"]), ("rolled_back", 0))
        self.assertEqual(snapshot(self.root), self.rows)

    def test_wrong_identity_and_pin(self):
        with self.assertRaises(ValueError):
            self.call("apply", fingerprint="f" * 64)
        for key in ("device", "root_inode"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.call("preflight", manifest=dict(self.manifest, **{key: 0}))
        old = self.root / self.src
        st = old.stat()
        old.rename(self.base / "backup")
        old.write_bytes(self.src.encode())
        os.utime(old, ns=(st.st_atime_ns, st.st_mtime_ns))
        with self.assertRaises(ValueError):
            self.call("apply")
        self.assertFalse((self.root / self.dst).exists())

    def test_unsafe_and_protected_paths(self):
        for dst in (
            "../outside.mkv",
            "/absolute.mkv",
            "Movies//name.mkv",
            "Movies/.hidden.mkv",
            "Movies/./name.mkv",
            "Movies/name.mp4",
            "Movies/" + "字" * 90 + ".mkv",
            self.src,
        ):
            with self.subTest(dst=dst), self.assertRaises(ValueError):
                self.call("preflight", manifest=dict(self.manifest, dirs=[], moves={self.src: dst}))
        for src in ("@eaDir/stream", ".hidden", "Books/index.txt"):
            with self.subTest(src=src), self.assertRaises(ValueError):
                self.call(
                    "preflight",
                    manifest=dict(self.manifest, dirs=[], moves={src: "Movies/" + Path(src).name}),
                )
        for dirs in ([], self.manifest["dirs"][::-1], [*self.manifest["dirs"], "unused"]):
            with self.subTest(dirs=dirs), self.assertRaises(ValueError):
                self.call("preflight", manifest=dict(self.manifest, dirs=dirs))
        self.assertFalse(self.state.exists())

    def test_no_alias_or_outgoing_target(self):
        p = self.root / "Movies" / "Café.mkv"
        p.write_bytes(b"old")
        self.manifest["rows"] = snapshot(self.root)
        for dst in ("Movies/CAFE\u0301.mkv", "Movies/Café.mkv"):
            ops = {self.src: dst, "Movies/Café.mkv": "Movies/other.mkv"}
            with self.subTest(dst=dst), self.assertRaises(ValueError):
                self.call("preflight", manifest=dict(self.manifest, dirs=[], moves=ops))
        self.assertEqual(p.read_bytes(), b"old")

    def test_unrelated_drift_blocks_apply_and_rollback(self):
        self.call("preflight")
        extra = self.root / "new.txt"
        extra.touch()
        with self.assertRaises(ValueError):
            self.call("apply")
        extra.unlink()
        result = self.call("apply")
        (self.root / self.dst).write_bytes(b"changed after apply")
        with self.assertRaises(ValueError):
            self.call("rollback", run_id=result["run_id"])
        self.assertEqual((self.root / self.dst).read_bytes(), b"changed after apply")

    def test_wrong_journal_and_overlap(self):
        self.state = self.root / "scratch"
        with self.assertRaises(ValueError):
            self.call("apply")
        self.assertFalse(self.state.exists())
        self.state = self.base / "legacy"
        self.state.mkdir()
        db = self.state / "runs.sqlite"
        c = sqlite3.connect(db)
        c.execute("CREATE TABLE runs(run TEXT PRIMARY KEY, fingerprint TEXT, data TEXT)")
        c.close()
        before = db.read_bytes()
        with self.assertRaises(ValueError):
            self.call("apply")
        self.assertEqual(db.read_bytes(), before)
        self.assertEqual(snapshot(self.root), self.rows)

    def test_manifest_mutation_not_authorized_by_previous_pin(self):
        candidate = deepcopy(self.manifest)
        candidate["moves"][self.src] = "Movies/different.mkv"
        with self.assertRaises(ValueError):
            self.call("apply", manifest=candidate, fingerprint=fingerprint(self.manifest))
        self.assertEqual(snapshot(self.root), self.rows)

    def interrupt(self, action, state, *, run_id=None, pos=None):
        original = worker._event

        def fail(db, run, n, stage, *args):
            if stage == state and (pos is None or n == pos):
                raise KeyboardInterrupt
            original(db, run, n, stage, *args)

        with patch.object(worker, "_event", fail), self.assertRaises(KeyboardInterrupt):
            self.call(action, run_id=run_id)
        return self.call("status")

    def test_status_uses_one_snapshot_while_directories_are_created(self):
        before = self.interrupt("apply", "forward", pos=0)
        self.assertEqual(before["created"], {})
        run = before["run_id"]
        writer = sqlite3.connect(self.state / "runs.sqlite")
        self.addCleanup(writer.close)
        writer.execute("PRAGMA journal_mode=WAL")

        # A writer can advance between the status header and directory SELECTs.
        def advance(manifest):
            with writer:
                for pos, path in enumerate(self.manifest["dirs"], 1):
                    writer.execute("INSERT INTO created VALUES(?,?,?)", (run, path, pos))
                    writer.execute("INSERT INTO events(run,pos,state) VALUES(?,?,'running')", (run, pos))
            return fingerprint(manifest)

        with patch.object(worker, "_fingerprint", advance):
            self.assertEqual(self.call("status"), before)
        current = self.call("status")
        self.assertEqual((current["position"], len(current["created"])), (2, 2))

    def test_resume_after_file_commit_and_before_cursor(self):
        status = self.interrupt("apply", "running", pos=3)
        self.assertEqual((status["position"], status["state"]), (2, "forward"))
        done = self.call("resume", run_id=status["run_id"])
        self.assertEqual(done["state"], "applied")
        back = self.interrupt("rollback", "undoing", run_id=status["run_id"])
        self.assertEqual(back["state"], "reverse")
        with self.assertRaises(ValueError):
            self.call("resume", run_id=status["run_id"])
        self.call("rollback", run_id=status["run_id"])
        self.assertEqual(snapshot(self.root), self.rows)

    def test_resume_with_durable_new_directory_before_cursor(self):
        status = self.interrupt("apply", "running", pos=1)
        self.assertEqual(status["state"], "forward")
        self.assertIn(self.manifest["dirs"][0], status["created"])
        self.call("resume", run_id=status["run_id"])
        self.interrupt("rollback", "undoing", run_id=status["run_id"], pos=1)
        self.call("rollback", run_id=status["run_id"])
        self.assertEqual(snapshot(self.root), self.rows)

    def test_created_directory_removed_before_cursor(self):
        status = self.interrupt("apply", "running", pos=1)
        missing = self.root / self.manifest["dirs"][0]
        missing.rmdir()
        with self.assertRaisesRegex(ValueError, "recorded directory"):
            self.call("resume", run_id=status["run_id"])
        self.assertFalse(missing.exists())
        self.call("rollback", run_id=status["run_id"])
        self.assertEqual(snapshot(self.root), self.rows)

    def test_unverified_directory_is_never_removed(self):
        mkdir = os.mkdir

        def fail(name, *args, **kwargs):
            mkdir(name, *args, **kwargs)
            if name == "Duplicates":
                raise KeyboardInterrupt

        with patch.object(os, "mkdir", fail), self.assertRaises(KeyboardInterrupt):
            self.call("apply")
        run = self.call("status")["run_id"]
        for action in ("resume", "rollback"):
            with self.assertRaisesRegex(ValueError, "unverified directory"):
                self.call(action, run_id=run)
        self.assertTrue((self.root / self.manifest["dirs"][0]).is_dir())

    def test_resume_and_undo_after_atomic_isolation(self):
        with (
            patch.object(worker, "_publish", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.call("apply")
        status = self.call("status")
        stage = Path(status["staging"])
        self.assertEqual(stage.lstat().st_ino, status["stage_inode"])
        self.assertEqual(stage.lstat().st_mode & 0o777, 0o700)
        self.assertFalse((self.root / self.old).exists())
        self.assertFalse((self.root / self.dup).exists())
        self.assertEqual(next(stage.glob("f*")).read_bytes(), self.old.encode())
        self.assertEqual(status["state"], "forward")
        with self.assertRaises(ValueError):
            self.call("preflight")
        result = self.call("resume", run_id=status["run_id"])
        self.assertEqual(result["state"], "applied")
        self.assertFalse(stage.exists())
        with (
            patch.object(worker, "_publish", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.call("rollback", run_id=status["run_id"])
        self.assertFalse((self.root / self.src).exists())
        self.assertFalse((self.root / self.dst).exists())
        self.assertEqual(next(stage.glob("r*")).read_bytes(), self.src.encode())
        self.call("rollback", run_id=status["run_id"])
        self.assertEqual(snapshot(self.root), self.rows)
        self.assertFalse(stage.exists())

    def test_rollback_isolated_file_without_publishing_destination(self):
        with (
            patch.object(worker, "_publish", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.call("apply")
        run = self.call("status")["run_id"]
        self.interrupt("rollback", "undoing", run_id=run)
        self.assertFalse((self.root / self.dup).exists())
        with self.assertRaises(ValueError):
            self.call("resume", run_id=run)
        self.call("rollback", run_id=run)
        self.assertEqual(snapshot(self.root), self.rows)

    def test_target_created_after_preflight_is_never_overwritten(self):
        link = os.link

        def intruder(*args, **kwargs):
            if args[1].startswith("p"):
                return link(*args, **kwargs)
            (self.root / self.dup).write_bytes(b"incoming")
            return link(*args, **kwargs)

        with patch.object(os, "link", intruder), self.assertRaises(FileExistsError):
            self.call("apply")
        run = self.call("status")["run_id"]
        for action in ("resume", "rollback"):
            with self.assertRaises(ValueError):
                self.call(action, run_id=run)
        self.assertEqual((self.root / self.dup).read_bytes(), b"incoming")
        stage = Path(self.call("status")["staging"])
        self.assertEqual(next(stage.glob("f*")).read_bytes(), self.old.encode())
        (self.root / self.dup).rename(self.base / "intruder")
        self.call("rollback", run_id=run)
        self.assertEqual((self.root / self.old).read_bytes(), self.old.encode())
        self.assertEqual(snapshot(self.root), self.rows)

    def test_source_recreated_while_publishing_is_never_unlinked(self):
        link = os.link

        def replace_source(*args, **kwargs):
            if args[1].startswith("p"):
                return link(*args, **kwargs)
            link(*args, **kwargs)
            old = self.root / self.old
            old.write_bytes(b"incoming")

        with patch.object(os, "link", replace_source), self.assertRaises(ValueError):
            self.call("apply")
        self.assertEqual((self.root / self.dup).read_bytes(), self.old.encode())
        self.assertEqual((self.root / self.old).read_bytes(), b"incoming")

    def test_swap_just_before_rename_is_detected_in_private_directory(self):
        rename = os.rename

        def swap(*args, **kwargs):
            old = self.root / self.old
            rename(old, self.base / "original")
            old.write_bytes(b"unexpected replacement")
            rename(*args, **kwargs)

        with patch.object(os, "rename", swap), self.assertRaisesRegex(ValueError, "staged file"):
            self.call("apply")
        self.assertFalse((self.root / self.dup).exists())
        self.assertEqual((self.base / "original").read_bytes(), self.old.encode())
        status = self.call("status")
        for action in ("resume", "rollback"):
            with self.assertRaises(ValueError):
                self.call(action, run_id=status["run_id"])
        stage = Path(status["staging"])
        self.assertEqual(next(stage.glob("f*")).read_bytes(), b"unexpected replacement")

    def test_destination_disappears_before_verification(self):
        link = os.link

        def remove(*args, **kwargs):
            if args[1].startswith("p"):
                return link(*args, **kwargs)
            link(*args, **kwargs)
            (self.root / self.dup).unlink()

        with patch.object(os, "link", remove), self.assertRaises(FileNotFoundError):
            self.call("apply")
        status = self.call("status")
        self.assertEqual(next(Path(status["staging"]).glob("f*")).read_bytes(), self.old.encode())
        self.call("resume", run_id=status["run_id"])
        self.assertEqual((self.root / self.dup).read_bytes(), self.old.encode())

    def test_cleanup_is_restartable_and_only_runs_after_commit(self):
        unlink = os.unlink

        def stop_after_one(name, *, dir_fd):
            status = self.call("status")
            self.assertIn(status["state"], ("applied", "rolled_back"))
            self.assertTrue(status["cleanup_pending"])
            self.assertEqual(os.fstat(dir_fd).st_ino, status["stage_inode"])
            unlink(name, dir_fd=dir_fd)
            raise KeyboardInterrupt

        with patch.object(os, "unlink", stop_after_one), self.assertRaises(KeyboardInterrupt):
            self.call("apply")
        status = self.call("status")
        run = status["run_id"]
        with self.assertRaises(ValueError):
            self.call("preflight")
        self.assertFalse(self.call("resume", run_id=run)["cleanup_pending"])
        with patch.object(os, "unlink", stop_after_one), self.assertRaises(KeyboardInterrupt):
            self.call("rollback", run_id=run)
        self.assertFalse(self.call("rollback", run_id=run)["cleanup_pending"])
        self.assertEqual(snapshot(self.root), self.rows)
        self.assertFalse(Path(status["staging"]).exists())

    def test_unrelated_staging_files_never_removed(self):
        with (
            patch.object(os, "unlink", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.call("apply")
        status = self.call("status")
        stage = Path(status["staging"])
        stranger = stage / "someone-else"
        stranger.write_bytes(b"foreign")
        before = snapshot(stage)
        with self.assertRaises(ValueError):
            self.call("resume", run_id=status["run_id"])
        self.assertEqual(snapshot(stage), before)
        self.assertEqual(stranger.read_bytes(), b"foreign")

    def test_old_run_cannot_undo_new_one(self):
        first = self.call("apply")["run_id"]
        self.call("rollback", run_id=first)
        second = self.call("apply")["run_id"]
        self.assertNotEqual(first, second)
        self.assertEqual(self.call("status", run_id=first)["state"], "rolled_back")
        with self.assertRaises(ValueError):
            self.call("rollback", run_id=first)
        self.assertEqual(self.call("status")["run_id"], second)

    def test_legacy_journal_alias_or_lock_collision(self):
        import fcntl

        self.state.mkdir()
        lock = self.state / "lock"
        lock.symlink_to(self.root / self.src)
        with self.assertRaises(ValueError):
            self.call("apply")
        lock.unlink()
        with lock.open("wb") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.call("apply")
            self.assertFalse((self.state / "runs.sqlite").exists())
        db = self.state / "runs.sqlite"
        os.link(self.root / self.src, db)
        with self.assertRaises(ValueError):
            self.call("apply")
        self.assertEqual(snapshot(self.root), self.rows)

    def test_symlink_and_nested_device(self):
        (self.root / "link").symlink_to(self.base)
        with self.assertRaises(ValueError):
            self.call("preflight")
        with self.assertRaisesRegex(ValueError, "filesystem"):
            worker._identity(self.root.stat(), self.manifest["device"] + 1)

    def test_orphaned_database_files_are_never_claimed(self):
        self.state.mkdir()
        for suffix in ("-journal", "-wal", "-shm"):
            marker = self.state / ("runs.sqlite" + suffix)
            marker.write_bytes(b"belongs to another database")
            with self.subTest(suffix=suffix), self.assertRaisesRegex(ValueError, "orphan"):
                self.call("apply")
            self.assertEqual(marker.read_bytes(), b"belongs to another database")
            marker.unlink()
        self.assertEqual(snapshot(self.root), self.rows)

    def test_filesystem_without_links_does_not_change_public_tree(self):
        for error in (errno.EPERM, errno.EOPNOTSUPP):
            with self.subTest(error=error), patch.object(os, "link", side_effect=OSError(error, "link")):
                with self.assertRaises(OSError):
                    self.call("apply")
                self.assertEqual(snapshot(self.root), self.rows)
                status = self.call("status")
                self.assertEqual(status["state"], "ready")
                with self.assertRaises(OSError):
                    self.call("resume", run_id=status["run_id"])
                self.call("rollback", run_id=status["run_id"])
                self.assertFalse(Path(status["staging"]).exists())
                self.assertEqual(snapshot(self.root), self.rows)

    def test_partial_permission_probe_cancels_without_moving_any_sources(self):
        link = os.link

        def only_first(name, target, **kwargs):
            if name == Path(self.src).name:
                raise PermissionError("one inaccessible file")
            link(name, target, **kwargs)

        with patch.object(os, "link", only_first), self.assertRaises(PermissionError):
            self.call("apply")
        status = self.call("status")
        self.assertEqual(len(list(Path(status["staging"]).iterdir())), 1)
        self.assertEqual(snapshot(self.root), self.rows)
        self.call("rollback", run_id=status["run_id"])
        self.assertEqual(snapshot(self.root), self.rows)
        self.assertTrue(all((self.root / p).stat().st_nlink == 1 for p in (self.src, self.old)))

    def test_interrupted_permission_probe_is_restartable(self):
        link = os.link

        def interrupted(*args, **kwargs):
            link(*args, **kwargs)
            raise KeyboardInterrupt

        with patch.object(os, "link", interrupted), self.assertRaises(KeyboardInterrupt):
            self.call("apply")
        status = self.call("status")
        self.assertEqual(status["state"], "ready")
        self.assertEqual(snapshot(self.root), self.rows)
        self.call("resume", run_id=status["run_id"])
        with patch.object(os, "link", interrupted), self.assertRaises(KeyboardInterrupt):
            self.call("rollback", run_id=status["run_id"])
        self.assertEqual(self.call("status")["state"], "checking_reverse")
        with self.assertRaises(ValueError):
            self.call("resume", run_id=status["run_id"])
        self.call("rollback", run_id=status["run_id"])
        self.assertEqual(snapshot(self.root), self.rows)

    def test_staging_missing_before_cleanup_is_not_a_success(self):
        with (
            patch.object(worker, "_cleanup", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.call("apply")
        status = self.call("status")
        stage = Path(status["staging"])
        moved = self.base / "moved"
        stage.rename(moved)
        with self.assertRaisesRegex(ValueError, "missing private"):
            self.call("resume", run_id=status["run_id"])
        moved.rename(stage)
        self.call("resume", run_id=status["run_id"])
        self.assertFalse(self.call("status")["cleanup_pending"])

    def test_status_and_preflight_require_the_configured_root(self):
        self.call("apply")
        other = self.base / "other"
        other.mkdir()
        st = other.stat()
        m = dict(self.manifest, root=str(other), root_inode=st.st_ino, dirs=[], rows={}, moves={})
        for action in ("preflight", "status"):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "wrong journal root"):
                worker.execute(other, self.state, action, manifest=m)

    def test_hard_exit_in_an_interpreter_without_the_package(self):
        script = (
            inspect.getsource(worker)
            + """
import sys
m, state, key = json.load(sys.stdin)
_publish = lambda *args, **kwargs: os._exit(81)
execute(Path(m['root']), Path(state), 'apply', manifest=m, fingerprint=key)
"""
        )
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", script],
            cwd=self.base,
            input=json.dumps((self.manifest, str(self.state), fingerprint(self.manifest))),
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 81, result.stderr)
        status = self.call("status")
        self.assertEqual(status["state"], "forward")
        run = status["run_id"]
        self.assertEqual(self.call("resume", run_id=run)["state"], "applied")
        self.call("rollback", run_id=run)
        self.assertEqual(snapshot(self.root), self.rows)
