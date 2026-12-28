"""Publication, collision and recovery checks independent of any decoder."""

import errno
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from reelnester import remux_store as store
from reelnester.io import read, write


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.job = store.register(self.root, dict(tracks=[2, 3]))
        self.output = self.job / "output.mkv"
        self.build = Mock(side_effect=lambda fd: os.write(fd, b"original export"))
        self.current = Mock()
        self.verify = Mock(return_value=dict(decoded=True))
        self.originals = Mock()

    def locked(self):
        return store.locked(self.root, self.job.name)

    def publish(self):
        with self.locked() as (job, _, record):
            return store.publish(job, record, 64, self.build, self.verify, self.current)

    def withdraw(self):
        with self.locked() as (job, _, record):
            return store.withdraw(job, record, self.originals)

    def test_private_output_repeat_and_tombstone(self):
        published = self.publish()
        self.assertEqual(published["phase"], "published")
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.output.stat().st_nlink, 1)
        self.assertEqual(self.publish(), published)
        self.build.assert_called_once()
        self.assertFalse(list(self.job.glob("*.partial")))
        receipt = self.withdraw()
        self.assertEqual(receipt["phase"], "rolled_back")
        self.assertFalse(self.output.exists())
        self.assertEqual(self.withdraw(), receipt)
        self.originals.assert_called_once()
        with self.assertRaises(ValueError):
            self.publish()

    def test_lock_and_corruption(self):
        with self.locked(), self.assertRaisesRegex(ValueError, "busy"):
            self.publish()
        for name in ("proposal.json", "receipt.json"):
            path = self.job / name
            value = read(path)
            bad = read(path)
            if name == "receipt.json":
                bad["record"]["phase"] = "linked"
            else:
                bad["tracks"].reverse()
            write(path, bad)
            with self.assertRaisesRegex(ValueError, "changed"):
                self.publish()
            write(path, value)
        self.build.assert_not_called()

    def test_wrong_json_shapes_are_controlled_refusals(self):
        self.publish()
        for value in (None, [], "wrong", {}, {"record": []}):
            with self.subTest(value=value):
                write(self.job / "receipt.json", value)
                with self.assertRaisesRegex(ValueError, "remux receipt changed"):
                    self.withdraw()
                self.assertTrue(self.output.exists())

    def test_no_adoption_or_overwrite_of_equal_bytes_links_or_directories(self):
        other = self.root / "another"
        other.write_bytes(b"original export")
        for create in (
            lambda: self.output.symlink_to(other),
            lambda: self.output.symlink_to("missing"),
            lambda: self.output.hardlink_to(other),
            lambda: self.output.write_bytes(other.read_bytes()),
            self.output.mkdir,
        ):
            create()
            before = self.output.lstat()
            with self.assertRaisesRegex(ValueError, "occupied"):
                self.publish()
            self.assertEqual(before, self.output.lstat())
            self.output.rmdir() if self.output.is_dir() else self.output.unlink()
        self.build.assert_not_called()

    def test_no_partial_published_on_low_space_or_enospc_and_retry(self):
        with patch.object(store.shutil, "disk_usage", return_value=SimpleNamespace(free=63)):
            with self.assertRaisesRegex(ValueError, "insufficient"):
                self.publish()
        self.build.assert_not_called()

        def partial(fd):
            os.write(fd, b"part")
            raise OSError(errno.ENOSPC, "media write failed")

        with patch.object(self, "build", partial), self.assertRaises(OSError):
            self.publish()
        self.assertFalse(self.output.exists())
        self.publish()
        self.assertFalse(list(self.job.glob("*.partial")))
        self.assertEqual(self.output.read_bytes(), b"original export")

    def test_exhausted_volume_after_preflight_has_a_recovery_message(self):
        self.build.side_effect = ValueError("media tool reported errors")
        with (
            patch.object(
                store.shutil,
                "disk_usage",
                side_effect=[SimpleNamespace(free=64), SimpleNamespace(free=0)],
            ),
            self.assertRaisesRegex(ValueError, "insufficient space during remux"),
        ):
            self.publish()
        self.assertFalse(self.output.exists())

    def test_verify_failure_and_replaced_partial_never_touched(self):
        self.verify.side_effect = ValueError("bad payload")
        with self.assertRaisesRegex(ValueError, "bad payload"):
            self.publish()
        self.assertFalse(self.output.exists())
        (partial,) = self.job.glob("*.partial")
        partial.rename(self.root / "old")
        partial.write_bytes(b"unknown")
        with self.assertRaisesRegex(ValueError, "replaced"):
            self.publish()
        self.assertEqual(partial.read_bytes(), b"unknown")

    def test_changed_plan_and_late_output_collision(self):
        self.current.side_effect = ValueError("stale")
        with self.assertRaisesRegex(ValueError, "stale"):
            self.publish()
        self.assertFalse(self.output.exists())
        self.current.side_effect = lambda: self.output.write_bytes(b"competing")
        with self.assertRaises(FileExistsError):
            self.publish()
        self.assertEqual(self.output.read_bytes(), b"competing")
        with self.assertRaises(ValueError):
            self.publish()
        self.build.assert_called_once()

    def test_rollback_refuses_lost_inputs_extra_links_and_identical_replacement(self):
        self.publish()
        self.originals.side_effect = ValueError("source missing")
        with self.assertRaisesRegex(ValueError, "source missing"):
            self.withdraw()
        self.originals.side_effect = None
        other = self.root / "other"
        other.hardlink_to(self.output)
        with self.assertRaisesRegex(ValueError, "link"):
            self.withdraw()
        other.unlink()
        self.output.rename(other)
        self.output.write_bytes(other.read_bytes())
        with self.assertRaisesRegex(ValueError, "replaced"):
            self.withdraw()
        self.assertTrue(self.output.is_file())

    def test_resuming_after_link_never_accepts_an_unrelated_file(self):
        link = os.link

        def stop(*args, **kwargs):
            link(*args, **kwargs)
            raise InterruptedError

        with patch.object(store.os, "link", stop), self.assertRaises(InterruptedError):
            self.publish()
        self.output.rename(self.root / "away")
        self.output.write_bytes(b"original export")
        with self.assertRaises(ValueError):
            self.publish()
        self.assertEqual(self.output.read_bytes(), b"original export")
        self.assertTrue(list(self.job.glob("*.partial")))
