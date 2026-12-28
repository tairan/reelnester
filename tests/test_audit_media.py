"""Read-only audit checks use disposable files and never the user's library."""

import json
import os
import shutil
import subprocess
import sys
import tracemalloc
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import audit_media, probe

INFO = dict(width=1920, height=800, seconds=60, codec="h264")


def fake_decoder(program):
    """Run an actual child and pipes, substituting only the FFmpeg executable."""
    spawn = subprocess.Popen

    def start(args, **kwargs):
        return spawn([sys.executable, "-B", "-c", program], **kwargs)

    return patch.object(subprocess, "Popen", side_effect=start)


def record(path):
    st = path.stat()
    return dict(kind="file", size=st.st_size, inode=st.st_ino, mtime=st.st_mtime_ns)


class AuditMedia(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def inspect(self, name="Movie.mkv", *, requested=False, data=b"fixture", native=True, **options):
        path = self.root / name
        path.write_bytes(data)
        rows = {name: record(path)}
        if not native:
            rows[name].update(inode=-1, mtime=rows[name]["mtime"] // 100 * 100)
        issues, checks = audit_media.inspect(
            rows, [name], self.root, native=native, deep={name} if requested else set(), **options
        )
        self.assertTrue(checks[name]["reason"])
        self.assertNotIn(str(self.root), json.dumps([issues, checks]))
        return [item["code"] for item in issues], checks[name]

    def test_quick_check_uses_the_layout_crop_policy_and_distinguishes_labels_from_titles(self):
        for name, width, expected in (
            ("Movie [1080p HDR].mkv", 1920, []),
            ("Movie [1080p].mkv", 1904, []),
            ("Movie.2160P.mkv", 1920, ["wrong_resolution"]),
            ("Movie [720p].mkv", 1920, ["wrong_resolution"]),
            ("Movie [1080p].mkv", 160, ["wrong_resolution"]),
            ("Movie 2160.mkv", 1920, []),
            ("Movie [720p] [1080p].mkv", 1920, ["resolution_unknown"]),
        ):
            info = dict(INFO, width=width, height=90 if width == 160 else INFO["height"])
            with (
                self.subTest(name=name, width=width),
                patch.object(probe, "read_info", return_value=info),
            ):
                with patch.object(audit_media, "_run_decoder") as decode:
                    codes, check = self.inspect(name, native=False, expected={})
                self.assertEqual(codes, expected)
                self.assertEqual(check["headers"], info)
                self.assertEqual(check["deep"], "not_requested")
                decode.assert_not_called()

    def test_reference_is_not_a_claim_about_a_different_cut(self):
        for seconds, expected in ((47, ["suspected_truncation"]), (48, []), (60, []), (80, [])):
            with (
                self.subTest(seconds=seconds),
                patch.object(probe, "read_info", return_value=dict(INFO, seconds=seconds)),
            ):
                codes, _ = self.inspect(expected={"Movie.mkv": 60})
                self.assertEqual(codes, expected)

    def test_missing_mirror_and_zero_bytes_are_distinct(self):
        with (
            patch.object(probe, "read_info") as read,
            patch.object(audit_media, "_run_decoder") as decode,
        ):
            codes, _ = self.inspect(data=b"", expected={})
            self.assertEqual(codes, ["unreadable"])
            issues, checks = audit_media.inspect(
                {"a.mkv": dict(size=10)}, ["a.mkv"], None, native=False, deep={"a.mkv"}, expected={}
            )
            self.assertEqual(
                {item["code"] for item in issues}, {"probe_unavailable", "decode_unavailable"}
            )
            self.assertEqual(checks["a.mkv"]["deep"], "unavailable")
            read.assert_not_called()
            decode.assert_not_called()

    def test_missing_tools_and_timeouts_never_mean_corruption(self):
        for error in (FileNotFoundError("private path"), subprocess.TimeoutExpired("private path", 1)):
            with self.subTest(error=type(error)), patch.object(probe, "read_info", side_effect=error):
                codes, check = self.inspect(expected={})
                self.assertEqual(codes, ["probe_unavailable"])
                self.assertNotIn("private path", check["reason"])
            with (
                patch.object(probe, "read_info", return_value=INFO),
                patch.object(subprocess, "Popen", side_effect=error),
            ):
                codes, check = self.inspect(requested=True, expected={})
                self.assertEqual(codes, ["decode_unavailable"])
                self.assertEqual(check["deep"], "unavailable")
                self.assertNotIn("private path", check["reason"])

    def test_exit_one_without_media_diagnostics_is_not_evidence_of_damage(self):
        for error in (None, b"Unrecognized option: private path", b"Format not on whitelist"):
            exc = subprocess.CalledProcessError(1, ["ffprobe"], stderr=error)
            with self.subTest(error=error), patch.object(probe, "read_info", side_effect=exc):
                codes, check = self.inspect(expected={})
                self.assertEqual(codes, ["probe_unavailable"])
                self.assertNotIn("private path", check["reason"])

    def test_a_replaced_file_never_keeps_the_original_observations(self):
        def replace(path):
            before = path.stat()
            path.rename(self.root / "original")
            path.write_bytes(b"changed")
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            return INFO

        with (
            patch.object(probe, "read_info", side_effect=replace),
            patch.object(audit_media, "_run_decoder") as run,
        ):
            codes, check = self.inspect(requested=True, expected={})
            self.assertEqual(codes, ["changed"])
            self.assertEqual(check["headers"], {})
            run.assert_not_called()

    def test_replacement_during_decode_discards_both_measurements(self):
        path = self.root / "Movie.mkv"
        program = (
            f"from pathlib import Path\nPath({str(path)!r}).write_bytes(b'different fixture')\n"
            "print('frame=100\\nout_time_us=60000000\\nprogress=end')"
        )
        with patch.object(probe, "read_info", return_value=INFO), fake_decoder(program):
            codes, check = self.inspect(requested=True, expected={})
        self.assertEqual(codes, ["changed"])
        self.assertEqual(check["headers"], {})
        self.assertNotIn("frames", check)

    def test_missing_terminal_measurements_are_not_filled_from_stale_progress(self):
        stdout = b"frame=82\nout_time_us=60000000\nprogress=continue\nprogress=end\n"
        with (
            patch.object(probe, "read_info", return_value=INFO),
            fake_decoder(f"import os; os.write(1, {stdout!r})"),
        ):
            codes, check = self.inspect(requested=True, expected={})
        self.assertEqual(codes, ["decode_unavailable"])
        self.assertEqual(check["deep"], "unavailable")

    def test_exit_zero_requires_frames_time_and_a_clean_decoder_log(self):
        for frames, seconds, stderr, expected in (
            (90, 60, b"", []),
            (0, 60, b"", ["decode_error"]),
            (52, 33, b"", ["suspected_truncation"]),
            (90, 60, b"private path: slice CRC mismatch", ["decode_error"]),
            (90, 60, b"private path: File ended prematurely", ["suspected_truncation"]),
        ):
            progress = f"frame={frames}\nout_time_us={seconds * 1_000_000}\nprogress=end\n"
            program = f"import os; os.write(1, {progress.encode()!r}); os.write(2, {stderr!r})"
            with (
                self.subTest(frames=frames, stderr=stderr),
                patch.object(probe, "read_info", return_value=INFO),
                fake_decoder(program) as launch,
                patch.object(audit_media, "_run_decoder", wraps=audit_media._run_decoder) as run,
            ):
                codes, check = self.inspect(requested=True, expected={})
                self.assertEqual(codes, expected)
                self.assertEqual(check["deep"], "failed" if expected else "decoded")
                self.assertNotIn("private path", json.dumps(check))
                cmd = run.call_args.args[0]
                self.assertGreater(run.call_args.kwargs["timeout"], 0)
                self.assertEqual(launch.call_args.args[0], cmd)
                self.assertEqual(launch.call_args.kwargs["stdin"], subprocess.DEVNULL)
                self.assertEqual(launch.call_args.kwargs["stdout"], subprocess.PIPE)
                self.assertEqual(launch.call_args.kwargs["stderr"], subprocess.PIPE)
                self.assertIn("-nostdin", cmd)
                self.assertIn("-xerror", cmd)
                self.assertEqual(cmd[cmd.index("-protocol_whitelist") + 1], "file")
                self.assertEqual(cmd[-7:], ["-map", "0:V:0", "-map", "0:a?", "-f", "null", "-"])

    def test_large_decoder_output_keeps_the_terminal_error_and_progress_in_bounded_memory(self):
        program = r"""
import os
for _ in range(128):
    os.write(1, b"x" * 65536)
    os.write(2, b"y" * 65536)
os.write(1, b"\nprogress=continue\nframe=47\nout_time_us=3916667\nprogress=end\n")
os.write(2, b"File ended prematurely\n")
"""
        with patch.object(probe, "read_info", return_value=INFO), fake_decoder(program):
            started = not tracemalloc.is_tracing()
            if started:
                tracemalloc.start()
            try:
                baseline = tracemalloc.get_traced_memory()[0]
                tracemalloc.reset_peak()
                codes, check = self.inspect(requested=True, expected={})
                peak = tracemalloc.get_traced_memory()[1] - baseline
            finally:
                if started:
                    tracemalloc.stop()
        self.assertEqual(codes, ["suspected_truncation"])
        self.assertEqual((check["frames"], check["decoded_seconds"]), (47, 3.917))
        self.assertLess(peak, 4 * 1024 * 1024)
        self.assertEqual(list(self.root.iterdir()), [self.root / "Movie.mkv"])

    def test_a_diagnostic_in_the_middle_outranks_noise_and_a_later_short_read(self):
        program = r"""
import os
os.write(2, b"x" * 1048576)
os.write(2, b"no decoder found")
os.write(2, b"y" * 1048576 + b"File ended prematurely")
"""
        with patch.object(probe, "read_info", return_value=INFO), fake_decoder(program):
            codes, check = self.inspect(requested=True, expected={})
        self.assertEqual(codes, ["decode_unavailable"])
        self.assertEqual(check["deep"], "unavailable")

    def test_split_error_phrases_and_file_names_are_distinguished(self):
        video = Path("folder/File ended prematurely.mkv")
        for text, expected in (
            (os.fsencode(video) + b": slice CRC mismatch", "decode_error"),
            (b"File ended prematurely", "suspected_truncation"),
            (b"Unknown decoder", "decode_unavailable"),
        ):
            args = [sys.executable, "-B", "-c", f"import os; os.write(2, {text!r})"]
            with self.subTest(text=text), patch.object(audit_media, "_BUFFER", 5):
                code, _, errors = audit_media._run_decoder(args, video, timeout=5)
                self.assertEqual(code, 0)
                self.assertIn(expected, errors)
                if expected == "decode_error":
                    self.assertNotIn("suspected_truncation", errors)

    def test_timeout_kills_and_reaps_the_process_even_after_both_pipes_close(self):
        spawn = subprocess.Popen
        children = []

        def start(*args, **kwargs):
            proc = spawn(*args, **kwargs)
            children.append(proc)
            return proc

        for body in ("time.sleep(10)", "os.close(1); os.close(2); time.sleep(10)"):
            args = [sys.executable, "-B", "-c", "import os,time\n" + body]
            with self.subTest(body=body), patch.object(subprocess, "Popen", side_effect=start):
                with self.assertRaises(subprocess.TimeoutExpired):
                    audit_media._run_decoder(args, Path("video.mkv"), timeout=0.15)
                proc = children[-1]
                self.assertLess(proc.returncode, 0)
                self.assertTrue(proc.stdout.closed and proc.stderr.closed)
                with self.assertRaises(ChildProcessError):
                    os.waitpid(proc.pid, os.WNOHANG)

    @unittest.skipUnless(shutil.which("ffprobe"), "requires local ffprobe")
    def test_denied_access_is_a_read_failure(self):
        path = self.root / "locked.mkv"
        path.write_bytes(b"fixture")
        path.chmod(0)
        self.addCleanup(path.chmod, 0o600)
        if os.access(path, os.R_OK):
            self.skipTest("current account bypasses file permissions")
        issues, checks = audit_media.inspect(
            {path.name: record(path)}, [path.name], self.root, native=True, deep=set(), expected={}
        )
        self.assertEqual([i["code"] for i in issues], ["unreadable"])
        self.assertNotIn(str(self.root), json.dumps([issues, checks]))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires local FFmpeg")
    def test_unsupported_container_and_missing_decoder_are_unavailable(self):
        nut = self.root / "unsupported.mkv"
        unknown = self.root / "missing-codec.mkv"
        for path, fmt in ((nut, "nut"), (unknown, "matroska")):
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=s=128x96:r=12:d=1",
                    "-c:v",
                    "mpeg4",
                    "-threads",
                    "1",
                    "-f",
                    fmt,
                    str(path),
                ],
                check=True,
                timeout=30,
            )
        raw = unknown.read_bytes()
        self.assertIn(b"V_MPEG4", raw)
        unknown.write_bytes(raw.replace(b"V_MPEG4", b"V_WHAT0"))
        rows = {p.name: record(p) for p in (nut, unknown)}
        issues, checks = audit_media.inspect(
            rows, list(rows), self.root, native=True, deep=set(rows), expected={}
        )
        self.assertEqual(
            {(e["path"], e["code"]) for e in issues},
            {
                (nut.name, "probe_unavailable"),
                (nut.name, "decode_unavailable"),
                (unknown.name, "decode_unavailable"),
            },
        )
        self.assertTrue(all(c["deep"] == "unavailable" for c in checks.values()))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires local FFmpeg")
    def test_real_mkv_truncation_can_keep_its_header_and_exit_zero(self):
        good, short, bad = (self.root / name for name in ("full.mkv", "short.mkv", "bad.mkv"))
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=s=128x96:r=12:d=6",
                "-c:v",
                "mpeg4",
                "-q:v",
                "3",
                "-threads",
                "1",
                str(good),
            ],
            check=True,
            timeout=30,
        )
        short.write_bytes(good.read_bytes()[: good.stat().st_size * 64 // 100])
        bad.write_bytes(b"not a video file")
        before = {p.name: record(p) for p in self.root.iterdir()}
        issues, checks = audit_media.inspect(
            before, list(before), self.root, native=True, deep={good.name, short.name}, expected={}
        )
        self.assertEqual(
            {e["path"]: e["code"] for e in issues},
            {short.name: "suspected_truncation", bad.name: "unreadable"},
        )
        self.assertEqual(checks[good.name]["headers"]["seconds"], 6)
        self.assertEqual(checks[good.name]["deep"], "decoded")
        self.assertEqual(checks[short.name]["headers"]["seconds"], 6)
        self.assertEqual(checks[short.name]["deep"], "failed")
        self.assertLess(checks[short.name]["frames"], checks[good.name]["frames"])
        self.assertEqual({p.name: record(p) for p in self.root.iterdir()}, before)
