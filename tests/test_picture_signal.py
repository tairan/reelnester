"""Local, deterministic picture-policy tests without FFmpeg or a media library."""

import json
import random
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from reelnester import picture_signal as signal

WINDOWS = [dict(start=t, duration=2, offset=0.125) for t in (2, 6, 10)]
PROBES = [dict(width=128, height=72, seconds=14, hdr="SDR") for _ in range(2)]


# Four coarse moving fields, each with an optional two-pixel checker texture.
def picture(seed, soft=False):
    rng = random.Random(seed)
    data = bytearray()
    for _ in range(4):
        for y in range(72):
            if y % 11 == 0:
                row = [rng.randrange(45, 210) for _ in range(10)]
            for x in range(128):
                delta = 16 * (-1) ** (x // 2 + y // 2) if not soft else 0
                data.append(row[x // 13] + delta)
    return bytes(data)


def run(*outputs, windows=WINDOWS, probes=PROBES):
    with patch.object(
        signal.subprocess,
        "run",
        side_effect=[
            subprocess.CompletedProcess([], 0, x) if isinstance(x, bytes) else x for x in outputs
        ],
    ) as ff:
        measured = signal.measure(Path("private-L"), Path("private-R"), windows, probes)
    return measured, ff


class SignalTests(unittest.TestCase):
    def test_decode_bounds_offsets_and_private_replay(self):
        observed, ff = run(*(picture(i) for i in (1, 1, 2, 2, 3, 3)))
        self.assertTrue(all(w["ok"] for w in observed), observed)
        self.assertEqual(sum(w["decoded_frames"] for w in observed), 24)
        self.assertEqual(ff.call_count, 6)
        for call, start in zip(ff.call_args_list, (2, 2.125, 6, 6.125, 10, 10.125), strict=True):
            cmd = call.args[0]
            self.assertEqual(float(cmd[cmd.index("-ss") + 1]), start)
            self.assertEqual(cmd[cmd.index("-protocol_whitelist") + 1], "file")
            self.assertIn("-format_whitelist", cmd)
            self.assertEqual(cmd[cmd.index("-map") + 1], "0:V:0")
            self.assertIn("-xerror", cmd)
            self.assertEqual(cmd[cmd.index("-frames:v") + 1], "4")
            self.assertEqual(cmd[-1], "pipe:1")
            self.assertLessEqual(call.kwargs["timeout"], 20)
        frozen = json.dumps(observed, allow_nan=False)
        self.assertNotIn("private", frozen)
        with patch.object(signal.subprocess, "run", side_effect=AssertionError):
            self.assertIsNone(signal.judge(json.loads(frozen), PROBES)["side"])

    def test_native_strip_is_not_used_as_the_scene_and_short_windows_are_centered(self):
        # Identical common grids with dense 8px discontinuities only on the native strip.
        probes = [PROBES[0], dict(PROBES[1], width=256, height=144)]
        windows = [dict(w, duration=1.8) for w in WINDOWS]
        pixels = 128 * 72
        stripe = bytes((100, 120)[(i // 8) % 2] for i in range(pixels))
        outputs = []
        for seed in range(3):
            grid = picture(seed)[: 3 * pixels]
            combined = b"".join(grid[i : i + pixels] + stripe for i in range(0, len(grid), pixels))
            outputs.extend([grid, combined])
        observed, ff = run(*outputs, windows=windows, probes=probes)
        self.assertEqual([w["frames"] for w in observed], [3] * 3)
        self.assertEqual(observed[0]["start"], 2.15)
        self.assertEqual(observed[0]["duration"], 1.5)
        cmd = ff.call_args_list[1].args[0]
        self.assertIn("crop=128:72", cmd[cmd.index("-vf") + 1])
        self.assertEqual(cmd[cmd.index("-frames:v") + 1], "3")
        verdict = signal.judge(observed, probes)
        self.assertIn("块边界", "".join(verdict["notes"]))
        self.assertIsNone(verdict["side"])

    def test_reject_black_frozen_repeated_or_wrong_timing_on_either_side(self):
        a, b, c = (picture(i) for i in range(3))
        for bad in (
            bytes(len(b)),
            bytes(128 + x // 64 for x in b),
            b[: 128 * 72] * 4,
            b[: 2 * 128 * 72] * 2,
            a,
            c,
        ):
            for pair in ((b, bad), (bad, b)):
                observed, _ = run(a, a, *pair, c, c)
                self.assertFalse(observed[1]["ok"], observed)
                self.assertIsNone(signal.judge(observed, PROBES)["side"])

    def test_no_private_tool_errors_or_short_reads(self):
        a, b, c = (picture(i) for i in range(3))
        for bad in (
            b[:-1],
            FileNotFoundError("private"),
            subprocess.TimeoutExpired("private", 20),
            subprocess.CalledProcessError(1, "private"),
        ):
            observed, _ = run(a, a, b, bad, c, c)
            self.assertEqual([w["ok"] for w in observed], [True, False, True])
            self.assertNotIn("private", json.dumps(observed))
            self.assertIsNone(signal.judge(observed, PROBES)["side"])

    def test_agreement_requires_both_signals_and_all_three_windows(self):
        observed, _ = run(*(picture(i, soft) for i in range(3) for soft in (False, True)))
        probes = [PROBES[0], dict(PROBES[1], width=256, height=144)]
        replay = signal.judge(json.loads(json.dumps(observed)), probes)
        self.assertEqual(replay["side"], 0, replay)
        self.assertIn("疑似放大", "".join(replay["notes"]))
        self.assertIsNone(signal.judge(observed[:2], probes)["side"])
        self.assertIsNone(signal.judge(observed[:1] * 3, probes)["side"])
        self.assertIsNone(signal.judge(observed, [dict(p, seconds=500) for p in probes])["side"])
        observed[0]["metrics"].reverse()
        self.assertIsNone(signal.judge(observed, probes)["side"])
        for row in observed[1:]:
            row["metrics"].reverse()
        self.assertEqual(signal.judge(observed, probes[::-1])["side"], 1)
        for key, bad in (("noise", 5), ("texture", 0.1), ("focus", float("nan")), ("block", 6)):
            altered = dict(observed[0]["metrics"][1], **{key: bad})
            changed = dict(observed[0], metrics=[observed[0]["metrics"][0], altered])
            self.assertIsNone(signal.judge([changed, *observed[1:]], probes[::-1])["side"])

    def test_regular_bars_do_not_reward_a_resized_or_sharpened_copy(self):
        # Native colour bars aligned to an 8px grid fooled an isolated block vote.
        bars = dict(focus=0.18, texture=0.85, noise=0.04, halo=9, clipped=0, block=6.2)
        for variant in (
            dict(focus=0.186, texture=0.89, halo=12),
            dict(focus=0.32, texture=1.65, halo=24),
        ):
            copy = dict(bars, **variant, block=1.6)
            self.assertIsNone(signal._vote([bars, copy])[0])
