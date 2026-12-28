"""Exercise the publication boundary using only isolated local fixtures."""

import io
import stat
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tools import build_release as release


class ReleaseTests(unittest.TestCase):
    metadata = (
        b"Metadata-Version: 2.4\nName: reelnester\nVersion: 0.1.0\nRequires-Python: >=3.11\n"
        b"License-Expression: MIT\nLicense-File: LICENSE\n"
    )
    wheel_name = "reelnester-0.1.0-py3-none-any.whl"
    info = "reelnester-0.1.0.dist-info/"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        expected = (
            release.FIXED
            | release.REQUIRED
            | {"docs/guide.md", "examples/demo.toml", "examples/local.toml"}
        )
        self.public = {name: b"public" for name in expected}
        self.public["pyproject.toml"] = b'[project]\nversion = "0.1.0"\nrequires-python = ">=3.11"\n'
        release.write_tree(self.root, self.public)

    def test_allowlist_ignores_local_files_without_reading_them(self):
        paths = [
            "old.py",
            "NOTES.md",
            ".env",
            ".github/workflows/deploy.yml",
            "work/manifest.json",
            "secrets.enc.yaml",
            "tests/fixtures/secrets.py",
            "tests/test_private.py",
            "docs/credentials.md",
            "docs/backup.env.md",
            "examples/secrets.toml",
            "examples/library" + ".local.toml",
            "examples/playback" + ".LoCaL.toml",
            "examples/.cache.toml",
            "reelnester/__pycache__/module.pyc",
            "reelnester/config.json",
            "reelnester/.local.py",
            "tools/dev.py",
        ]
        release.write_tree(self.root, {name: b"\xff" for name in paths})
        self.assertEqual(release.collect(self.root), self.public)

    def test_missing_demo_blocks_build(self):
        (self.root / "reelnester/demo.py").unlink()
        with self.assertRaisesRegex(ValueError, "missing required"):
            release.collect(self.root)

    def test_refuse_symlinks_and_parent_symlinks(self):
        link = self.root / "tests/test_link.py"
        link.symlink_to(self.root / "README.md")
        with self.assertRaisesRegex(ValueError, "symlink"):
            release.collect(self.root)
        link.unlink()
        docs = self.root / "docs"
        docs.rename(self.root / "backup")
        docs.symlink_to(self.root / "backup", target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            release.collect(self.root)

    def test_sensitive_data_in_public_file_blocks_build_without_echo(self):
        fixture = self.root / "tests/test_release.py"
        for text in [
            "/" + "Volumes/library",
            "/" + "Users/example",
            "storage." + "lan",
            "ssh backup-" + "nas",
            ".".join(["192", "168", "1", "20"]),
            "TMDB_ACCESS_TOKEN=" + "x" * 25,
            "Bearer " + "y" * 34,
            "eyJ" + "a" * 12 + ".b.c",
            "ENC[" + "AES256",
            "-----BEGIN " + "PRIVATE KEY-----",
        ]:
            with self.subTest(text=text):
                fixture.write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "possible private") as failure:
                    release.collect(self.root)
                self.assertNotIn(text, str(failure.exception))

    @patch("tools.build_release.subprocess.run")
    def test_failed_backend_leaves_no_release_and_preserves_existing_output(self, run):
        output = self.root / "dist"
        run.side_effect = OSError("missing builder")
        with self.assertRaisesRegex(OSError, "missing builder"):
            release.build(self.root, output, offline=True)
        self.assertIn("--offline", run.call_args.args[0])
        self.assertFalse(output.exists())
        output.mkdir()
        marker = output / "keep"
        marker.write_bytes(b"unchanged")
        with self.assertRaisesRegex(ValueError, "empty output"):
            release.build(self.root, output)
        self.assertEqual(marker.read_bytes(), b"unchanged")
        self.assertEqual(run.call_count, 1)

    def make_sdist(self, extra):
        archive = self.root / "reelnester-0.1.0.tar.gz"
        data = {**self.public, "PKG-INFO": self.metadata, **extra}
        with tarfile.open(archive, "w:gz") as tar:
            for name, content in data.items():
                entry = tarfile.TarInfo("reelnester-0.1.0/" + name)
                entry.uname = entry.gname = "local-user"
                entry.uid = entry.gid = 1000
                entry.size = len(content)
                tar.addfile(entry, io.BytesIO(content))
        return archive

    def test_sdist_retains_public_source_and_portable_metadata_only(self):
        src = self.make_sdist({"setup.cfg": b"auto", "reelnester.egg-info/SOURCES.txt": b"auto"})
        target = self.root / "public.tar.gz"
        release.normalize_sdist(src, target, self.public)
        with tarfile.open(target) as tar:
            paths = {member.name.split("/", 1)[1] for member in tar}
            self.assertEqual(paths, set(self.public) | {"PKG-INFO"})
            for member in tar:
                self.assertEqual((member.uname, member.gname, member.uid, member.gid), ("", "", 0, 0))
                self.assertEqual(member.mtime, release.EPOCH)

    def test_sdist_rejects_unexpected_files_and_source_changes(self):
        for name in ("work/data.csv", "../notes.md", "README.md"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                release.normalize_sdist(
                    self.make_sdist({name: b"changed"}), self.root / "public.tar.gz", self.public
                )

    def make_wheel(self, wheel, extra):
        expected = {k: v for k, v in self.public.items() if k.startswith("reelnester/")}
        expected[self.info + "licenses/LICENSE"] = self.public["LICENSE"]
        expected[self.info + "METADATA"] = self.metadata
        for item in ("WHEEL", "RECORD", "entry_points.txt", "top_level.txt"):
            expected[self.info + item] = b"public"
        with zipfile.ZipFile(wheel, "w") as archive:
            for path, payload in (expected | extra).items():
                archive.writestr(path, payload)

    def test_wheel_rejects_extra_files_modified_modules_and_private_metadata(self):
        wheel = self.root / self.wheel_name
        for name, data in [
            ("", b""),
            ("reelnester/cli.py", b"changed"),
            ("tests/data.txt", b"extra"),
            (self.info + "licenses/LICENSE", b"changed"),
            (self.info + "METADATA", self.metadata + b"\n/" + b"Users/example"),
        ]:
            self.make_wheel(wheel, {name: data} if name else {})
            if name:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    release.verify_wheel(wheel, self.public)
            else:
                release.verify_wheel(wheel, self.public)

    def test_both_archives_require_unambiguous_license_and_project_metadata(self):
        wheel = self.root / self.wheel_name
        for data in (
            self.metadata.replace(b"MIT", b"Other"),
            self.metadata.replace(b"License-File:", b"\nLicense-File:"),
            self.metadata + b"License-File: OTHER\n",
            self.metadata.replace(b"reelnester", b"other"),
            self.metadata.replace(b"0.1.0", b"0.0.1"),
            self.metadata.replace(b"3.11", b"3.12"),
        ):
            with (
                self.subTest(archive="sdist", metadata=data),
                self.assertRaisesRegex(ValueError, "PKG-INFO"),
            ):
                release.normalize_sdist(
                    self.make_sdist({"PKG-INFO": data}), self.root / "public.tar.gz", self.public
                )
            self.make_wheel(wheel, {self.info + "METADATA": data})
            with (
                self.subTest(archive="wheel", metadata=data),
                self.assertRaisesRegex(ValueError, "METADATA"),
            ):
                release.verify_wheel(wheel, self.public)

    @patch("tools.build_release.subprocess.run")
    def test_only_wheel_backend_uses_a_fixed_umask(self, run):
        def backend(command, *, cwd, **kwargs):
            if "--sdist" in command:
                self.assertNotIn("umask", kwargs)
                archive = self.make_sdist({})
                (cwd / "dist").mkdir()
                archive.rename(cwd / "dist" / archive.name)
            else:
                self.assertEqual(kwargs.get("umask"), 0o022)
                target = Path(command[command.index("--out-dir") + 1])
                target.mkdir(exist_ok=True)
                wheel = target / self.wheel_name
                self.make_wheel(wheel, {})
                wheel.chmod(0o644)

        run.side_effect = backend
        output = self.root / "out"
        output.mkdir(mode=0o700)
        release.build(self.root, output, offline=True)
        self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o700)
        self.assertEqual(
            (output / self.wheel_name).stat().st_mode, (output / "SHA256SUMS").stat().st_mode
        )
