"""Synthetic timing evidence, including examples that must never authorize a correction."""

import codecs
import shutil
import subprocess
import unittest

from reelnester.subtitle_text import compare, parse, render_srt

SRT = "1\r\n00:00:05,120 --> 00:00:06,400\r\n<i>第一句对白</i>\r\nKeep this line!\r\n"
TIMES = [5, 18, 29, 41, 54, 68, 81, 94, 110]


def dialogue(offset=lambda t: 0):
    return [
        (t * 1000 + offset(t), t * 1000 + offset(t) + 1000, f"The observatory reported signal {i}.")
        for i, t in enumerate(TIMES)
    ]


class SubtitleTextTests(unittest.TestCase):
    def test_text_encodings_and_marked_lines(self):
        for encoding, prefix in (
            ("utf-8", b""),
            ("utf-8-sig", b""),
            ("utf-16-le", codecs.BOM_UTF16_LE),
            ("utf-16-be", codecs.BOM_UTF16_BE),
            ("gb18030", b""),
        ):
            with self.subTest(encoding=encoding):
                name, cues = parse(prefix + SRT.encode(encoding), ".SrT")
                self.assertEqual(name, encoding)
                self.assertEqual(cues, [(5120, 6400, "<i>第一句对白</i>\nKeep this line!")])

    def test_vtt_headers_identifier_and_settings(self):
        data = (
            b"WEBVTT Test\nLanguage: en\n\nNOTE ignore\noptional comment\n\n"
            b"alpha\n00:02.100 --> 00:03.750 align:start\nThe observatory\n\n"
            b"01:20:06.345 --> 01:20:07.123\nAnother line"
        )
        self.assertEqual(
            parse(data, ".VTT")[1],
            [(2100, 3750, "The observatory"), (4806345, 4807123, "Another line")],
        )

    def test_ass_ssa_format_controls_fields_and_commas(self):
        for suffix, first in [(".ASS", "Layer"), (".ssa", "Marked")]:
            data = (
                f"[Script Info]\nTitle: Test\n[Events]\nFormat: {first}, Start, End, Style, Text\n"
                "Comment: this row is disabled\n"
                r"Dialogue: 0,0:00:01.23,0:00:02.40,Default,{\i1}First, second\Nthird"
            )
            self.assertEqual(
                parse(data.encode(), suffix)[1], [(1230, 2400, r"{\i1}First, second\Nthird")]
            )

    def test_reject_corrupted_or_partial_documents_without_echoing_text(self):
        data = SRT.encode()
        for suffix, raw in (
            (".srt", b""),
            (".srt", data + b"\xff"),
            (".srt", codecs.BOM_UTF8 + SRT.encode("gb18030")),
            (".srt", SRT.encode("utf-16-le")),
            (".srt", SRT.encode("utf-16")[:-1]),
            (".srt", SRT.encode("utf-32")),
            (".srt", SRT.replace("第一句对白", "é").encode("latin1")),
            (".srt", SRT.replace("第一句对白", "繁體中文字幕").encode("big5")),
            (".srt", SRT.replace("第一句对白", "こんにちは、昨日の夜は誰でしたか").encode("shift_jis")),
            (".srt", data.replace(b"05,120", b"06,400")),
            (".srt", data.replace(b"00:05,120", b"60:05,120")),
            (".srt", data.replace(b"00:00:06", b"24:00:06")),
            (".srt", data + b"\n2\n00:00:07,120 --> 00:00:09,400"),
            (".srt", data + b"\n2\n00:00:02,120 --> 00:00:04,400\nEarlier"),
            (".srt", data + data),
            (".srt", data + b"x" * (8 * 1024 * 1024)),
            (".srt", b"1\n00:00:00,000 --> 00:00:01,000\nNo\n\n" * 20001),
            (".vtt", b"00:00.000 --> 00:01.000\nSomething"),
            (".vtt", b"WEBVTT\n\n00:00.000 --> 00:01.000\nSomething\n\nBroken"),
            (".vtt", b"WEBVTT\n\n00:00.000 --> 00:01.000 --> 00:02.000\nSomething"),
            (
                ".vtt",
                b"WEBVTT\nX-TIMESTAMP-MAP=LOCAL:00:00.000,MPEGTS:900000\n\n00:00.000 --> 00:01.000\nText",
            ),
            (".ass", b"[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,Secret"),
            (".ssa", b"[Events]\nFormat: Start, End, Text\nDialogue: 0:00:01.00,0:00:02.00,"),
            (".sub", data),
        ):
            with self.subTest(suffix=suffix, size=len(raw)):
                with self.assertRaises(ValueError) as error:
                    parse(raw, suffix)
                self.assertNotIn("Keep this line", str(error.exception))
                self.assertNotIn("Secret", str(error.exception))

    def test_large_but_supported_subtitle_is_complete(self):
        data = b"1\n00:00:00,000 --> 00:00:01,000\n" + b"Dialogue " * 500_000
        self.assertEqual(len(parse(data, ".srt")[1][0][2]), 4_500_000)

    def test_shift_only_changes_timestamps_and_serialization(self):
        _, cues = parse(SRT.encode("utf-16"), ".srt")
        rendered = render_srt(cues, -5120, 1280)
        self.assertEqual(parse(rendered, ".srt"), ("utf-8", [(0, 1280, cues[0][2])]))
        for offset, duration in ((-5121, 5000), (1, 6400), (0, 0), (True, 8000)):
            with self.assertRaises(ValueError):
                render_srt(cues, offset, duration)
        for invalid in ([], [(1, 1, "Line")], [(0, 1, " ")], [(2, 4, "Hello"), (1, 2, "World")]):
            with self.assertRaises(ValueError):
                render_srt(invalid, 0, 8000)


class SubtitleComparisonTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_real_ass_and_webvtt_round_trip_against_a_shifted_srt(self):
        source = dialogue(lambda t: 1250)
        for fmt, suffix in (("ass", ".ass"), ("webvtt", ".vtt")):
            output = subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-f",
                    "srt",
                    "-i",
                    "pipe:0",
                    "-c:s",
                    fmt,
                    "-f",
                    fmt,
                    "pipe:1",
                ],
                input=render_srt(dialogue(), 0, 120000),
                capture_output=True,
                check=True,
                timeout=10,
            )
            _, reference = parse(output.stdout, suffix)
            result = compare(source, reference)
            self.assertEqual((result["status"], result["offset_ms"]), ("fixed_offset", -1250))
            corrected = render_srt(source, result["offset_ms"], 120000)
            self.assertEqual(parse(corrected, ".srt")[1], reference)

    def test_offset_sign_normalization_and_private_summary(self):
        source = dialogue()
        for shift in (0, 200, -200, -1250, 1500):
            reference = [
                (start + shift, end + shift, "{\\i1}<b>" + text.upper().replace(" ", r"\N") + "</b>")
                for start, end, text in source
            ]
            result = compare(source, reference)
            status = "aligned" if abs(shift) <= 200 else "fixed_offset"
            self.assertEqual(result["status"], status)
            self.assertEqual((result["anchors"], result["offset_ms"]), (9, shift))
            self.assertEqual((result["first_ms"], result["last_ms"]), (5000, 110000))
            self.assertEqual(
                result["sample"],
                [dict(start_ms=t * 1000, offset_ms=shift) for t in (5, 54, 110)],
            )
            self.assertNotIn("observatory", str(result).casefold())
            self.assertEqual(
                parse(render_srt(source, shift, 120000), ".srt")[1], dialogue(lambda t: shift)
            )

    def test_signed_linear_drift_fixed_jitter_and_interior_edit(self):
        for rate in (-20, 20):
            result = compare(dialogue(), dialogue(lambda t: 1000 + rate * t))
            self.assertEqual(result["status"], "drift")
            self.assertEqual(result["drift_ms"], 105 * rate)
        noisy = dialogue(lambda t: 1000 + (t % 3) * 50)
        self.assertEqual(compare(dialogue(), noisy)["status"], "fixed_offset")
        for shifted in (lambda t: t > 54, lambda t: 40 < t < 80):
            discontinuity = dialogue(lambda t: 2000 * shifted(t))
            self.assertEqual(compare(dialogue(), discontinuity)["status"], "different_cut")

    def test_sampling_uses_elapsed_time_not_dialogue_density(self):
        times = [1, 3, 5, 7, 9, 11, 60, 108, 114]
        dense = [(t * 1000, t * 1000 + 1000, f"收到来自第{i}站的信号") for i, t in enumerate(times)]
        evidence = compare(dense, dense)
        self.assertEqual(evidence["status"], "aligned")
        self.assertEqual([s["start_ms"] for s in evidence["sample"]], [1000, 60000, 114000])

        # A dialogue-heavy middle segment can cover most cues but miss both ends.
        times = [0, 50, 55, 60, 80, 100, 110, 125, 130, 180]
        left = [(t * 1000, t * 1000 + 1000, f"Observatory station {t}") for t in times]
        right = [(a + 800, b + 800, line) for a, b, line in left[1:-1]]
        for x, y in ((left, right), (right, left)):
            self.assertEqual(compare(x, y)["status"], "insufficient")

    def test_poor_or_inconsistent_evidence_cannot_authorize_a_shift(self):
        source = dialogue()
        repeated = [(a, b, "The same repeated phrase.") for a, b, _ in source]
        short = [(a, b, f"OK {i}") for i, (a, b, _) in enumerate(source)]
        bunched = [(a // 2, b // 2, text) for a, b, text in source]
        swapped = source.copy()
        swapped[1], swapped[3] = swapped[3], swapped[1]
        changed_end = source[:-1] + [(110000, 114000, source[-1][2])]
        for a, b in (
            ([], []),
            (source, source[:5]),
            (repeated, repeated),
            (short, short),
            (source, swapped),
            (source, changed_end),
            (bunched, bunched),
            (source, source[:6]),
            (source, dialogue(lambda t: 5000 if t == 54 else 0)),
            (source, [(a, b, text.replace("signal", "message")) for a, b, text in source]),
        ):
            with self.subTest(length=len(b)):
                self.assertEqual(compare(a, b)["status"], "insufficient")
