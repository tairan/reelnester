"""Exercise local recognizers with disposable inputs and bounded subprocess pipes."""

import hashlib
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from reelnester import clue_engines as engines
from reelnester import clue_speech, probe
from reelnester.media_process import capture


class MediaInput(unittest.TestCase):
    def test_large_input_and_simultaneous_output(self):
        payload = bytes(range(256)) * 8192
        result = capture(
            [
                sys.executable,
                "-I",
                "-B",
                "-c",
                "import sys; out=sys.stdout.buffer; out.write(b'x'*99999); out.write(sys.stdin.buffer.read())",
            ],
            input_bytes=payload,
            limit=len(payload) + 99999,
            timeout=5,
        )
        self.assertEqual(result, b"x" * 99999 + payload)

    def test_timeout_early_close_and_oversized_output_reap_child(self):
        spawn = subprocess.Popen
        processes = []

        def launch(*args, **kwargs):
            proc = spawn(*args, **kwargs)
            processes.append(proc)
            return proc

        for script, failure in (
            ("import time; time.sleep(10)", subprocess.TimeoutExpired),
            ("import os; os.close(0)", BrokenPipeError),
            ("import os; os.write(1, b'x'*70000)", ValueError),
        ):
            with self.subTest(script=script), patch.object(subprocess, "Popen", launch):
                with self.assertRaises(failure):
                    capture(
                        [sys.executable, "-I", "-B", "-c", script],
                        input_bytes=b"x" * 2000000,
                        limit=64,
                        timeout=0.5,
                    )
                proc = processes[-1]
                self.assertIsNotNone(proc.returncode)
                self.assertTrue(all(stream.closed for stream in (proc.stdin, proc.stdout, proc.stderr)))


class LocalEngines(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.video = self.root / "private-title.mkv"
        self.video.write_bytes(b"synthetic media")
        self.model = self.root / "eng.traineddata"
        self.model.write_bytes(b"model")
        (self.root / "chi_sim.traineddata").write_bytes(b"other model")
        self.streams = [
            dict(index=0, codec_type="video", disposition={"attached_pic": 1}),
            dict(index=1, codec_type="video"),
            dict(index=2, codec_type="audio"),
            dict(index=3, codec_type="audio", disposition={"default": 1}),
        ]
        self.sphinx = dict(version="5.1.1", sha256="a" * 64, decoder_sha256="b" * 64)
        self.tool = self.enterContext(
            patch.object(engines, "_tool", return_value=dict(version="5", sha256="c" * 64))
        )
        self.run = self.enterContext(patch.object(engines, "capture", side_effect=self.respond))

    def respond(self, args, *, timeout, limit, input_bytes=None):
        self.assertGreater(timeout, 0)
        self.assertGreater(limit, 0)
        if args[0] in ("ffprobe", "ffmpeg"):
            self.assertEqual(args[args.index("-protocol_whitelist") + 1], "file")
            self.assertEqual(args[args.index("-format_whitelist") + 1], probe.FORMATS)
            if args[0] == "ffprobe":
                return json.dumps(dict(streams=self.streams)).encode()
            self.assertEqual(args[-1], "pipe:1")
            return b"image" if "-an" in args else b"pcm!"
        self.assertNotIn(str(self.video), args)
        if args[0] == "tesseract":
            self.assertEqual(args[1:3], ["stdin", "stdout"])
            self.assertEqual(args[args.index("--tessdata-dir") + 1], str(self.root))
            self.assertEqual(input_bytes, b"image")
            return b" Synthetic Title\n"
        self.assertEqual(args[:3], [sys.executable, "-I", "-B"])
        self.assertEqual(Path(args[3]), Path(clue_speech.__file__))
        if args[-1] == "--describe":
            return json.dumps(self.sphinx).encode()
        self.assertEqual(input_bytes, b"pcm!")
        return json.dumps(dict(self.sphinx, text="spoken words")).encode()

    def commands(self, program):
        return [c.args[0] for c in self.run.call_args_list if c.args[0][0] == program]

    def test_ocr_unique_frames_explicit_languages_and_model_hashes(self):
        result = engines.ocr(self.video, 20000, self.root, "eng+chi_sim")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["sample_bytes"], 20)
        self.assertEqual([o["at_ms"] for o in result["observations"]], [750, 4000, 16000, 19250])
        self.assertEqual({o["stream"] for o in result["observations"]}, {1})
        for args in self.commands("ffmpeg"):
            self.assertEqual(args[args.index("-map") + 1], "0:1")
            self.assertEqual(args[args.index("-frames:v") + 1], "1")
            self.assertIn("-an", args)
        for args in self.commands("tesseract"):
            self.assertEqual(args[args.index("-l") + 1], "eng+chi_sim")
        self.assertNotIn(str(self.root), json.dumps(result))
        self.assertEqual(engines._windows("ocr", 3000), [(750, 0), (2250, 0)])
        engine = result["engine"]
        self.assertEqual(engine["traineddata"]["eng"], hashlib.sha256(b"model").hexdigest())
        self.assertTrue(engines.revalidate(engine, self.root))
        self.model.write_bytes(b"other")
        self.assertFalse(engines.revalidate(engine, self.root))
        self.model.write_bytes(b"model")
        self.tool.return_value = dict(version="5", sha256="d" * 64)
        self.assertFalse(engines.revalidate(engine, self.root))

    def test_reject_unsafe_or_ambiguous_language_requests_before_tools(self):
        for code in ("", "eng+", "eng+eng", "../eng", "eng\n", "--psm", "eng -c config", "osd", "equ"):
            with self.subTest(code=code):
                self.assertEqual(engines.ocr(self.video, 1000, self.root, code)["status"], "unsupported")
        self.tool.assert_not_called()
        self.model.unlink()
        for symlink in (False, True):
            if symlink:
                self.model.symlink_to(self.video)
            self.assertEqual(engines.ocr(self.video, 1000, self.root, "eng")["status"], "unavailable")
        self.run.assert_not_called()

    def test_first_audio_independent_of_default_and_bounded_windows(self):
        for duration, offsets in ((24000, [0]), (24001, [0, 12001]), (60000, [0, 48000])):
            with self.subTest(duration=duration):
                self.run.reset_mock()
                result = engines.speech(self.video, duration)
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["sample_bytes"], 4 * len(offsets))
                self.assertEqual([o["at_ms"] for o in result["observations"]], offsets)
                self.assertEqual({o["stream"] for o in result["observations"]}, {2})
                for args in self.commands("ffmpeg"):
                    for flag, value in (
                        ("-map", "0:2"),
                        ("-ar", "16000"),
                        ("-ac", "1"),
                        ("-f", "s16le"),
                        ("-t", "24.000" if duration == 24000 else "12.000"),
                    ):
                        self.assertEqual(args[args.index(flag) + 1], value)
                    self.assertIn("-vn", args)
                self.assertTrue(engines.revalidate(result["engine"]))
                self.assertNotIn(str(self.root), json.dumps(result))

    def test_empty_sample_is_distinct_from_unsupported_and_missing_engine(self):
        with patch.object(engines, "_recognize", return_value=""):
            result = engines.speech(self.video, 28000)
        self.assertEqual(result["status"], "empty")
        self.assertIn("16.000–28.000 秒", result["scopes"])
        self.assertFalse(result["observations"])
        self.streams = self.streams[:2]
        self.assertEqual(engines.speech(self.video, 28000)["status"], "unsupported")
        self.streams.append(dict(index=5, codec_type="video"))
        self.assertEqual(engines.ocr(self.video, 28000, self.root, "eng")["status"], "unsupported")
        self.tool.side_effect = FileNotFoundError("private-path")
        result = engines.speech(self.video, 28000)
        self.assertEqual(result["status"], "unavailable")
        self.assertNotIn("private", json.dumps(result))

    def test_no_partial_text_after_timeout_or_model_change(self):
        def replace(*_):
            self.model.write_bytes(b"changed")
            return "private text"

        for effect in (["private text", subprocess.TimeoutExpired("private", 1)], replace):
            with self.subTest(effect=effect), patch.object(engines, "_recognize", side_effect=effect):
                result = engines.ocr(self.video, 8000, self.root, "eng")
                self.assertEqual(result["status"], "unavailable")
                self.assertFalse(result["observations"])
                self.assertNotIn("private", json.dumps(result))


class LocalSamples(unittest.TestCase):
    def test_lazy_shim_is_never_started_and_tool_change_is_detected(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        script = root / "mise"
        script.write_text("#!/bin/sh\necho 'ffmpeg version 9.1'\n")
        script.chmod(0o700)
        executable = root / "ffmpeg"
        executable.symlink_to(script)
        with patch.object(shutil, "which", return_value=str(executable)):
            with patch.object(engines, "capture") as launch:
                self.assertFalse(engines.available("ffmpeg"))
                with self.assertRaises(ValueError):
                    engines._tool("ffmpeg")
                launch.assert_not_called()
            executable.unlink()
            script.rename(executable)
            self.assertTrue(engines.available("ffmpeg"))
            first = engines._tool("ffmpeg")
            executable.write_text(executable.read_text() + "# rebuilt\n")
            second = engines._tool("ffmpeg")
            self.assertEqual(first["version"], second["version"])
            self.assertNotEqual(first["sha256"], second["sha256"])

    def test_voice_detector_rejects_silence_before_full_dictionary_search(self):
        ps = Mock()
        detector = ps.Vad.return_value
        detector.frame_bytes = 960
        detector.is_speech.return_value = False
        self.assertEqual(clue_speech._decode(ps, bytes(2880), "hmm", "lm", "dict"), "")
        self.assertEqual(detector.is_speech.call_count, 3)
        ps.Decoder.assert_not_called()
        detector.is_speech.return_value = True
        decoder = ps.Decoder.return_value
        decoder.hyp.return_value.hypstr = "a phrase"
        self.assertEqual(clue_speech._decode(ps, b"ab" * 1440, "hmm", "lm", "dict"), "a phrase")
        ps.Decoder.assert_called_once_with(
            hmm="hmm", lm="lm", dict="dict", samprate=16000, loglevel="ERROR"
        )
        decoder.process_raw.assert_called_once_with(b"ab" * 1440, full_utt=True)

    @unittest.skipUnless(engines.available("ffmpeg"), "requires a local FFmpeg")
    def test_one_fps_last_frame_is_sampled_while_still_on_screen(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "slow.mkv"
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=black:s=64x48:r=1:d=8,geq=lum=20+20*T:cb=128:cr=128",
                "-c:v",
                "ffv1",
                str(path),
            ],
            check=True,
            timeout=20,
        )
        first, last = (engines._sample(path, 0, t, 0) for t in (750, 7250))
        self.assertTrue(first.startswith(b"P5"))
        self.assertLess(first[-1], last[-1])
        self.assertEqual(list(root.iterdir()), [path])
