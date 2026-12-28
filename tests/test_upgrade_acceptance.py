"""Negative controls for the optional two-wheel upgrade rehearsal."""

import io
import os
import shutil
import subprocess
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tests import upgrade_acceptance as sample


class UpgradeAcceptance(unittest.TestCase):
    def test_subtitle_belongs_to_the_episode_and_review_is_an_object(self):
        rows = {
            src: dict(zip(sample.FIELDS, label, strict=True)) for src, label in sample.LABELS.items()
        }
        self.assertEqual(sample.score(rows), 3)
        rows[sample.SUB]["related"] = sample.MOVIE
        self.assertEqual(sample.score(rows), 2)
        rows[sample.TV]["episode"] = 2
        self.assertEqual(sample.score(rows), 2)
        rows[sample.UNKNOWN]["status"] = "move"
        self.assertEqual(sample.score(rows), 1)
        rows[sample.MOVIE]["work"] = "movie/901"
        self.assertEqual(sample.score(rows), 0)

    def test_backup_is_independent_and_only_working_copies_drop_authorization(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            source, backup, active = (base / name for name in ("source", "backup", "active"))
            (source / "state/cache").mkdir(parents=True)
            (source / "state/cache/item").write_bytes(b"cached")
            (source / "state/preflight.json").write_bytes(b"{}")
            (source / "library.toml").touch()
            original = sample.tree(source)
            sample.clone(source, backup)
            saved = sample.tree(backup)
            sample.clone(backup, active, working=True)
            self.assertFalse((active / "state/preflight.json").exists())
            self.assertTrue((backup / "state/preflight.json").is_file())
            (active / "state/cache/item").write_bytes(b"broken")
            self.assertEqual(sample.tree(source), original)
            self.assertEqual(sample.tree(backup), saved)
            self.assertEqual((active / "library.toml").read_bytes(), b"")

    def test_hash_and_inode_each_detect_same_size_same_time_changes(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            file = folder / "video"
            file.write_bytes(b"first")
            before = sample.tree(folder)
            stamp = file.stat().st_mtime_ns
            file.write_bytes(b"other")
            os.utime(file, ns=(stamp, stamp))
            self.assertNotEqual(sample.tree(folder), before)
            file.write_bytes(b"first")
            os.utime(file, ns=(stamp, stamp))
            self.assertEqual(sample.tree(folder), before)
            shutil.copy2(file, folder / "replacement").replace(file)
            self.assertNotEqual(sample.tree(folder), before)

    def test_refuses_existing_output_before_running_either_interpreter(self):
        with TemporaryDirectory() as tmp, patch("subprocess.run") as process:
            folder = Path(tmp)
            with self.assertRaisesRegex(ValueError, "new output"):
                sample.run(folder / "old", folder / "new", folder)
            process.assert_not_called()
            self.assertEqual(list(folder.iterdir()), [])

    @patch.dict(os.environ, {"TMDB_ACCESS_TOKEN": "example", "PYTHONPATH": "example"})
    def test_failure_reports_no_paths_or_subprocess_diagnostics(self):
        with TemporaryDirectory() as tmp, redirect_stderr(io.StringIO()) as errors:
            output = Path(tmp) / "output"
            failure = subprocess.CompletedProcess([], 2, b"", b"sample diagnostic")
            with patch("subprocess.run", return_value=failure) as process:
                args = ["--old-python", "old", "--python", "new", "--out", str(output)]
                self.assertNotEqual(sample.main(args), 0)
                command = process.call_args.args[0]
                options = process.call_args.kwargs
                self.assertTrue(Path(command[0]).is_absolute())
                self.assertEqual(command[1:3], ["-I", "-B"])
                self.assertNotIn("TMDB_ACCESS_TOKEN", options["env"])
                self.assertNotIn("PYTHONPATH", options["env"])
                self.assertNotEqual(options["env"]["HOME"], str(Path.home()))
                self.assertFalse(Path(options["cwd"]).exists())
            self.assertNotIn(tmp, errors.getvalue())
            self.assertNotIn("sample diagnostic", errors.getvalue())
            self.assertFalse(output.exists())
