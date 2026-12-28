"""Storage policy and recovery on disposable local arrival groups."""

import errno
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reelnester import arrival_transfer as transfer
from reelnester.index_walk import stamp


class Interrupted(Exception):
    pass


class Transfer(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(temp).resolve()
        self.root = self.base / "intake"
        self.target = self.base / "library"
        self.root.mkdir()
        self.target.mkdir()
        self.sources = [self.root / "Film.mkv", self.root / "Film.en.srt"]
        self.outputs = [self.target / "Movies/Café" / source.name for source in self.sources]
        self.data = [b"synthetic video", b"synthetic captions"]
        items = []
        for src, dst, data in zip(self.sources, self.outputs, self.data):
            src.write_bytes(data)
            st = src.stat()
            items.append(
                dict(
                    src=src.name,
                    dst=str(dst.relative_to(self.target)),
                    inode=st.st_ino,
                    size=st.st_size,
                    mtime=st.st_mtime_ns,
                    ctime=st.st_ctime_ns,
                )
            )
        self.job = dict(
            id="a" * 64,
            root=str(self.root),
            target=str(self.target),
            origin=list(stamp(self.root)),
            destination=list(stamp(self.target)),
            group=".",
            ticket="b" * 64,
            strategy="copy",
            seeding=True,
            phase="ready",
            items=items,
        )

    def save(self, job):
        self.latest = json.loads(json.dumps(job))

    def run_job(self, save=None, check_ready=lambda: None):
        transfer.advance(self.job, save or self.save, check_ready)

    def interrupt(self, when):
        def save(job):
            self.save(job)
            if when(job):
                raise Interrupted

        with self.assertRaises(Interrupted):
            self.run_job(save)
        self.job = self.latest

    def assert_success(self, method):
        self.assertEqual(self.latest["phase"], "done")
        transfer.verify(self.latest)
        for item, src, dst, data in zip(self.latest["items"], self.sources, self.outputs, self.data):
            self.assertEqual(item["method"], method)
            self.assertEqual(item["output"], [dst.stat().st_dev, dst.stat().st_ino])
            self.assertEqual(item["sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual(dst.read_bytes(), data)
            if self.job["strategy"] == "move":
                self.assertFalse(src.exists())
            else:
                self.assertEqual(src.read_bytes(), data)
                self.assertEqual(src.samefile(dst), method == "hardlink")

    def test_preflight_is_read_only_and_copy_needs_no_link_support(self):
        original = json.dumps(self.job)
        transfer.preflight(self.job)
        self.assertEqual(original, json.dumps(self.job))
        self.assertEqual(list(self.target.iterdir()), [])
        with patch("os.link", side_effect=AssertionError):
            self.run_job()
            self.assert_success("copy")
        self.run_job(save=lambda _: self.fail("completed transfer replayed"))

    def test_auto_links_and_explicit_link_does_not_downgrade(self):
        self.job.update(strategy="hardlink")
        with patch("os.link", side_effect=OSError(errno.ENOTSUP, "unsupported")):
            with self.assertRaises(OSError):
                self.run_job()
        self.assertFalse(self.outputs[0].exists())
        self.run_job()
        self.assert_success("hardlink")

    def test_shared_copy_resumes_privately_then_grants_only_the_library_group(self):
        self.target.chmod(0o2750)
        self.job["copy_read_gid"] = self.target.stat().st_gid
        origins = [p.stat().st_ctime_ns for p in self.sources]
        mask = os.umask(0o077)
        try:
            transfer.preflight(self.job)
            self.assertEqual(list(self.target.iterdir()), [])
            self.interrupt(lambda j: "output" in j["items"][0])
            self.assertEqual(self.outputs[0].stat().st_mode & 0o777, 0o600)
            self.run_job()
        finally:
            os.umask(mask)
        self.assert_success("copy")
        for p in self.outputs:
            self.assertEqual(p.stat().st_mode & 0o777, 0o640)
            for parent in (p.parent, p.parent.parent):
                self.assertEqual(parent.stat().st_mode & 0o777, 0o750)
                self.assertEqual(parent.stat().st_gid, self.job["copy_read_gid"])
        self.assertEqual(origins, [p.stat().st_ctime_ns for p in self.sources])
        self.outputs[0].chmod(0o600)
        with self.assertRaises(ValueError):
            transfer.verify(self.job)

    def test_shared_copy_does_not_repair_or_broaden_existing_directories(self):
        self.target.chmod(0o750)
        gid = self.target.stat().st_gid
        self.job["copy_read_gid"] = gid + 1
        with self.assertRaises(ValueError):
            transfer.preflight(self.job)
        self.job["copy_read_gid"] = gid
        folder = self.target / "Movies"
        folder.mkdir(mode=0o700)
        with self.assertRaises(ValueError):
            self.run_job()
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        self.assertEqual(list(folder.iterdir()), [])

    def test_shared_directory_creation_can_resume_before_parent_sync(self):
        self.target.chmod(0o2750)
        self.job["copy_read_gid"] = self.target.stat().st_gid
        parent = self.target / "Movies"
        mask = os.umask(0o077)
        try:
            # Terminate the attempt between mkdir and the next durability checkpoint.
            with patch("os.fsync", side_effect=Interrupted), self.assertRaises(Interrupted):
                self.run_job()
            self.assertEqual(list(parent.iterdir()), [])
            identity = parent.stat().st_ino
            self.job = self.latest
            self.run_job()
            self.assertEqual(os.umask(0o077), 0o077)
        finally:
            os.umask(mask)
        self.assertEqual(parent.stat().st_ino, identity)
        self.assertEqual(parent.stat().st_mode & 0o777, 0o750)
        self.assert_success("copy")
        self.run_job(save=lambda _: self.fail("repeated transfer"))

    def test_linux_checks_inheritance_even_when_the_last_directory_already_exists(self):
        # BSD can silently clear setgid if we do not belong to the inherited group.
        # Use our real group before simulating a different primary group.
        if self.target.stat().st_gid != os.getegid():
            os.chown(self.target, -1, os.getegid())
        self.target.chmod(0o2750)
        gid = self.target.stat().st_gid
        self.job["copy_read_gid"] = gid
        parent = self.outputs[0].parent
        parent.mkdir(parents=True)
        parent.parent.chmod(0o2750)
        parent.chmod(0o750)
        with patch.object(transfer, "sys", platform="linux"), patch("os.getegid", return_value=gid + 1):
            with self.assertRaisesRegex(ValueError, "setgid"):
                transfer.preflight(self.job)
            self.assertEqual(list(parent.iterdir()), [])
            parent.chmod(0o2750)
            self.assertEqual(transfer.preflight(self.job), "copy")
            self.interrupt(lambda job: job["phase"] == "transferring")
            parent.chmod(0o750)
            with self.assertRaisesRegex(ValueError, "setgid"):
                self.run_job()
            self.assertEqual(list(parent.iterdir()), [])
        self.run_job()
        self.assert_success("copy")

    def test_shared_copy_excludes_duplicates(self):
        self.target.chmod(0o750)
        self.job["copy_read_gid"] = self.target.stat().st_gid
        for item in self.job["items"]:
            item["dst"] = "_Review/Duplicates/" + item["dst"]
        mask = os.umask(0o002)
        try:
            self.run_job()
        finally:
            os.umask(mask)
        for item in self.job["items"]:
            path = self.target / item["dst"]
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            for parent in path.parents:
                if parent == self.target:
                    break
                self.assertEqual(parent.stat().st_mode & 0o777, 0o700)

    def test_auto_falls_back_only_for_unsupported_links(self):
        self.job.update(strategy="auto")
        with patch("os.link", side_effect=OSError(errno.EIO, "I/O")):
            with self.assertRaises(OSError):
                self.run_job()
        self.assertFalse(self.outputs[0].exists())
        with patch("os.link", side_effect=OSError(errno.EXDEV, "different volumes")):
            self.run_job()
        self.assert_success("copy")

    def test_wrong_policy_binding_and_source_identity_block_all_changes(self):
        for change in [
            dict(strategy="move"),
            dict(strategy="rename"),
            dict(seeding="false"),
            dict(origin=[0, 0]),
            dict(destination=[0, 0]),
            dict(target=str(self.root), destination=self.job["origin"]),
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                transfer.preflight({**self.job, **change})
        self.job["items"][1]["ctime"] -= 1
        with self.assertRaises(ValueError):
            self.run_job()
        self.assertEqual(list(self.target.iterdir()), [])

    def test_occupied_aliases_symlinks_and_collisions_block_the_group(self):
        for alias in [
            "movies",
            "Movies/Cafe\u0301",
            "Movies/Café/FILM.EN.SRT",
            "Movies/Café/Film.en.srt",
        ]:
            node = self.target / alias
            node.parent.mkdir(parents=True, exist_ok=True)
            node.write_bytes(b"occupied")
            with self.subTest(alias=alias), self.assertRaises(ValueError):
                self.run_job()
            self.assertFalse(self.outputs[0].exists())
            self.assertEqual(node.read_bytes(), b"occupied")
            node.unlink()
        self.outputs[1].symlink_to(self.base / "missing")
        with self.assertRaises(ValueError):
            transfer.preflight(self.job)
        self.outputs[1].unlink()
        self.outputs[0].parent.rmdir()
        self.outputs[0].parent.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            transfer.preflight(self.job)
        self.outputs[0].parent.unlink()
        for dst in [
            "../bin.srt",
            "/bin.srt",
            ".hidden/film.srt",
            "Movies/Café/Film.mkv",
            "Movies/Café/Film.mkv/other.srt",
            "MOVIES/Café/other.srt",
        ]:
            self.job["items"][1]["dst"] = dst
            with self.subTest(dst=dst), self.assertRaises(ValueError):
                transfer.preflight(self.job)

    def test_do_not_adopt_unrecorded_copy_even_if_contents_match(self):
        self.interrupt(lambda j: "sha256" in j["items"][0] and "output" not in j["items"][0])
        self.outputs[0].parent.mkdir(parents=True, exist_ok=True)
        self.outputs[0].write_bytes(self.data[0])
        with self.assertRaisesRegex(ValueError, "unrecorded|occupied"):
            self.run_job()
        self.assertFalse(self.outputs[1].exists())

    def test_resume_partial_copy_checks_ownership_and_prefix(self):
        self.interrupt(lambda j: "output" in j["items"][0] and not j["items"][0].get("published"))
        output = self.outputs[0]
        output.write_bytes(b"bad")
        with self.assertRaises(ValueError):
            self.run_job()
        self.assertEqual(output.read_bytes(), b"bad")
        output.rename(self.base / "mine")
        output.write_bytes(self.data[0][:4])
        with self.assertRaises(ValueError):
            self.run_job()
        self.assertEqual(output.read_bytes(), self.data[0][:4])
        output.unlink()
        (self.base / "mine").rename(output)
        output.write_bytes(self.data[0][:5])
        self.run_job()
        self.assert_success("copy")

    def test_resume_link_after_creation_before_identity_commit(self):
        self.job.update(strategy="auto")
        link = os.link

        def interrupted(*args, **kwargs):
            link(*args, **kwargs)
            raise Interrupted

        with patch("os.link", interrupted), self.assertRaises(Interrupted):
            self.run_job()
        self.assertTrue(self.sources[0].samefile(self.outputs[0]))
        self.job = self.latest
        self.run_job()
        self.assert_success("hardlink")

    def test_move_checks_every_source_and_copy_before_first_removal(self):
        self.job.update(strategy="move", seeding=False)
        with patch("os.link", side_effect=OSError(errno.ENOTSUP, "unsupported")):
            self.interrupt(lambda j: j["phase"] == "removing")
        for path in (self.outputs[1], self.sources[1]):
            before = path.stat()
            path.write_bytes(b"x" * before.st_size)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            with self.assertRaises(ValueError):
                self.run_job()
            self.assertTrue(all(src.exists() for src in self.sources))
            path.write_bytes(self.data[1])
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.run_job()
        self.assert_success("copy")

    def test_marker_change_before_transfer_or_removal_preserves_sources(self):
        def refuse():
            raise ValueError("changed group")

        self.job.update(strategy="move", seeding=False)
        with self.assertRaisesRegex(ValueError, "changed group"):
            self.run_job(check_ready=refuse)
        self.assertEqual(list(self.target.iterdir()), [])

        def late_member():
            if all(dst.exists() for dst in self.outputs):
                refuse()

        with self.assertRaisesRegex(ValueError, "changed group"):
            self.run_job(check_ready=late_member)
        self.assertTrue(all(src.exists() for src in self.sources))

    def test_resume_after_unlink_before_commit_does_not_require_original_group(self):
        self.job.update(strategy="move", seeding=False)
        self.interrupt(lambda j: j["items"][0].get("removing"))
        self.sources[0].unlink()
        self.run_job(check_ready=lambda: self.fail("group already partly removed"))
        self.assert_success("hardlink")

    def test_move_does_not_remove_a_replacement_after_interruption(self):
        self.job.update(strategy="move", seeding=False)
        self.interrupt(lambda j: j["items"][0].get("removed"))
        self.sources[1].rename(self.base / "original")
        self.sources[1].write_bytes(self.data[1])
        with self.assertRaises(ValueError):
            self.run_job()
        self.assertEqual(self.sources[1].read_bytes(), self.data[1])

    def test_live_verification_rejects_identical_replacements_and_corruption(self):
        self.run_job()
        transfer.verify(self.latest)
        for path in (self.sources[0], self.outputs[1]):
            saved = self.base / "saved"
            path.rename(saved)
            path.write_bytes(saved.read_bytes())
            with self.assertRaisesRegex(ValueError, "source changed|published file changed"):
                transfer.verify(self.latest)
            path.unlink()
            saved.rename(path)
            st = path.stat()
            data = path.read_bytes()
            path.write_bytes(b"x" * st.st_size)
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                transfer.verify(self.latest)
            path.write_bytes(data)
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))

    def test_fast_verify_reopens_seed_and_destination_without_reading_contents(self):
        self.job.update(strategy="auto")
        self.run_job()
        self.assert_success("hardlink")
        before = json.dumps(self.latest)
        with patch("hashlib.file_digest", side_effect=AssertionError):
            transfer.verify(self.latest, full=False)
        self.assertEqual(before, json.dumps(self.latest))
        for field in ("source_ctime", "output_ctime"):
            item = self.latest["items"][0]
            original = item[field]
            item[field] -= 1
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "changed since delivery"):
                transfer.verify(self.latest, full=False)
            item[field] = original
        transfer.verify(self.latest)

    def test_fast_verify_refuses_missing_copy_or_seed(self):
        self.run_job()
        transfer.verify(self.latest, full=False)
        original_open = os.open

        def deny_seed(name, flags, **kwargs):
            if (
                name == self.sources[1].name
                and os.fstat(kwargs["dir_fd"]).st_ino == self.job["origin"][1]
            ):
                raise PermissionError("seed no longer readable")
            return original_open(name, flags, **kwargs)

        with patch("os.open", deny_seed), self.assertRaises(PermissionError):
            transfer.verify(self.latest, full=False)
        self.sources[1].unlink()
        with self.assertRaises(ValueError):
            transfer.verify(self.latest, full=False)

    def test_cross_volume_fallback_resumes_after_first_unlink(self):
        self.job.update(strategy="move", seeding=False)
        with patch("os.link", side_effect=OSError(errno.EXDEV, "different volumes")):
            self.interrupt(lambda j: j["items"][0].get("removed"))
        self.assertFalse(self.sources[0].exists())
        self.assertTrue(self.sources[1].exists())
        self.run_job(check_ready=lambda: self.fail("already moving"))
        self.assert_success("copy")
        transfer.verify(self.latest, full=False)

    def test_link_permission_declined_falls_back_without_releasing_seed(self):
        self.job.update(strategy="auto")
        failures = [OSError(code, "denied") for code in (errno.EPERM, errno.EACCES)]
        with patch("os.link", side_effect=failures):
            self.run_job()
        self.assert_success("copy")

    def test_real_copy_failure_then_changed_source_does_not_extend_partial(self):
        def fail(source, target, length):
            target.write(source.read(4))
            raise Interrupted

        with patch("shutil.copyfileobj", fail), self.assertRaises(Interrupted):
            self.run_job()
        output = self.outputs[0]
        self.job = self.latest
        self.assertEqual(output.read_bytes(), self.data[0][:4])
        original = self.sources[0].stat()
        self.sources[0].write_bytes(self.data[0][:-1] + b"?")
        times = (original.st_atime_ns, original.st_mtime_ns)
        os.utime(self.sources[0], ns=times)
        with self.assertRaises(ValueError):
            self.run_job()
        self.assertEqual(output.read_bytes(), self.data[0][:4])
        self.sources[0].write_bytes(self.data[0])
        os.utime(self.sources[0], ns=times)
        self.run_job()
        self.assert_success("copy")

    def test_cross_volume_move_when_available(self):
        ram = Path("/dev/shm")
        if (
            not ram.is_dir()
            or not os.access(ram, os.W_OK)
            or ram.stat().st_dev == self.root.stat().st_dev
        ):
            self.skipTest("needs a writable second volume")
        other = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ram))).resolve()
        self.outputs = [other / dst.relative_to(self.target) for dst in self.outputs]
        self.job.update(strategy="hardlink", target=str(other), destination=list(stamp(other)))
        with self.assertRaises(ValueError):
            transfer.preflight(self.job)
        self.job.update(strategy="move", seeding=False)
        with patch("os.link", side_effect=AssertionError):
            self.interrupt(lambda j: j["items"][0].get("removed"))
            self.run_job()
        self.assert_success("copy")
