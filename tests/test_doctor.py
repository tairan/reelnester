"""Exercise the doctor with isolated POSIX commands and synthetic output."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import doctor

DOCTOR = Path(__file__).resolve().parents[1] / "tools" / "doctor.py"


class DoctorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bin = Path(tmp.name)
        self.command("uv", "--version", "uv 0.14.0 (build in /fixture/hidden)")
        self.command("ruff", "--version", "ruff 0.17.8")
        self.command("ffmpeg", "-version", "ffmpeg version 9.1 Copyright")
        self.command("ffprobe", "-version", "ffprobe version 7.1.1-ubuntu")
        self.command("sops", "--version --disable-version-check", "sops 3.13.3")

    def command(self, name, arguments, output, status=0):
        path = self.bin / name
        path.write_text(
            "#!/bin/sh\n"
            f'[ "$*" = "{arguments}" ] || exit 2\n'
            "echo 'hidden diagnostic' >&2\n"
            f"echo '{output}'\n"
            "echo 'hidden token'\n"
            f"exit {status}\n",
            encoding="utf-8",
        )
        path.chmod(0o700)

    def diagnose(self, status):
        result = subprocess.run(
            [sys.executable, str(DOCTOR)],
            cwd=self.bin,
            env={"PATH": str(self.bin)},
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.returncode, status)
        self.assertNotIn("hidden", result.stdout)
        self.assertNotIn(str(self.bin), result.stdout)
        return result.stdout

    def test_only_known_versions_are_reported(self):
        version = ".".join(map(str, sys.version_info[:3]))
        self.assertEqual(
            self.diagnose(0).splitlines(),
            [
                f"python {version}",
                "uv 0.14.0",
                "ruff 0.17.8",
                "ffmpeg 9.1",
                "ffprobe 7.1.1",
                "sops 3.13.3",
            ],
        )

    def test_missing_sops_is_optional(self):
        (self.bin / "sops").unlink()
        self.assertIn("sops unavailable (optional) - run mise install sops", self.diagnose(0))

    def test_lazy_sops_shim_is_never_executed(self):
        shim = self.bin / "sops"
        shim.rename(self.bin / "installed")
        mise = self.bin / "mise"
        mise.write_text(
            "#!/bin/sh\n"
            'if [ "${0##*/}" = sops ]; then echo attempted > download; exit 1; fi\n'
            '[ "$MISE_OFFLINE" = 1 ] && [ "$*" = "which sops" ] || exit 1\n'
            "[ -x installed ] || exit 1\n"
            'echo "$PWD/installed"\n',
            encoding="utf-8",
        )
        mise.chmod(0o700)
        shim.symlink_to(mise)
        self.assertIn("sops 3.13.3", self.diagnose(0))
        (self.bin / "installed").unlink()
        self.assertIn("mise install sops", self.diagnose(0))
        self.assertFalse((self.bin / "download").exists())

    @patch("tools.doctor.subprocess.run")
    def test_media_tools_have_a_bounded_cold_start_window(self, run):
        run.side_effect = subprocess.TimeoutExpired("hidden", 30)
        for name in ("ffmpeg", "ffprobe"):
            with self.subTest(name=name), patch.dict("os.environ", PATH=str(self.bin)):
                self.assertIsNone(doctor.version_for((name, "-version")))
                self.assertEqual(run.call_args.kwargs["timeout"], 30)

    def test_missing_ffprobe_requires_ffmpeg_package(self):
        (self.bin / "ffprobe").unlink()
        output = self.diagnose(1)
        self.assertIn("ffmpeg 9.1", output)
        self.assertIn("ffprobe unavailable - run mise install ffmpeg", output)
        self.assertIn("sops 3.13.3", output)

    def test_rejects_failed_command_and_unrecognized_prefix(self):
        self.command("uv", "--version", "uv 0.14.0 /fixture/hidden", status=1)
        self.command("ruff", "--version", "/fixture/hidden ruff 0.17.8")
        output = self.diagnose(1)
        self.assertIn("uv unavailable - run mise install uv", output)
        self.assertIn("ruff unavailable - run mise install ruff", output)
