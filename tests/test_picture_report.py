"""Exercise the read-only picture report with synthetic comparisons."""

import unittest
from base64 import b64encode
from copy import deepcopy
from hashlib import sha256
from html import escape

from reelnester.picture_report import render
from tests.test_batch_report import Page


def sample():
    anchors = [
        dict(start=t, offset=-0.125, duration=4, audio=0.98765, video=0.99321) for t in (90, 175, 260)
    ]
    windows = [
        dict(
            start=a["start"],
            offset=a["offset"],
            duration=2,
            ok=True,
            reason="对齐有效",
            frames=4,
            detail="左版细节 0.32 · 右版细节 0.65",
            attempts=2,
            decoded_frames=8,
        )
        for a in anchors
    ]
    left, right = "来片/夜航.2160p.mkv", "来片/夜航.1080p.mp4"
    pair = dict(
        left=left,
        right=right,
        targets=["电影/夜航.mkv", "副本/夜航.mp4"],
        primary=left,
        primary_target="电影/夜航.mkv",
        baseline_reason="优先保留中文音轨",
        preference="语言优先",
        edition="导演剪辑",
        title="夜航",
        content="同内容同剪辑",
        decision="suggest",
        winner=right,
        reason="右版细节更稳定",
        notes=["左版疑似放大"],
        windows=windows,
        anchors=anchors,
        versions=[
            dict(spec="HEVC · 3840 × 2160", compatible="未匹配", compatibility_reason="超出分辨率上限"),
            dict(spec="H.264 · 1920 × 1080", compatible="匹配", compatibility_reason="符合示例规格"),
        ],
    )
    return dict(
        schema=1,
        id="a" * 64,
        policy="picture-v1",
        algorithm="signal-v1",
        method="无参考对齐比较",
        budget="每对最多 3 窗",
        plan_id="b" * 64,
        scan_id="c" * 64,
        evidence_id="d" * 64,
        profile="H.264 8 bit SDR",
        tools=dict(ffprobe="9.1", ffmpeg="9.1"),
        limited=False,
        compared=True,
        cost=dict(elapsed_ms=1200, attempts=6, decoded_frames=24, windows=3, valid_windows=3),
        summary=dict(pairs=1, suggested=1, fallback=0, disagreements=1, large_groups=0),
        pairs=[pair],
        larger=[],
    )


class PictureReportTests(unittest.TestCase):
    def test_replay_is_stable_and_separates_the_plan_from_observations(self):
        report = sample()
        saved = deepcopy(report)
        html = render(report)
        self.assertEqual(saved, report)
        self.assertEqual(html, render(report))
        for text in (
            "离线只读",
            "私密",
            "当前主版",
            "左版",
            "目的路径",
            "电影/夜航.mkv",
            "副本/夜航.mp4",
            "来片/夜航.2160p.mkv",
            "来片/夜航.1080p.mp4",
            "语言优先",
            "优先保留中文音轨",
            "导演剪辑",
            "画质建议",
            "右版",
            "与主版不一致",
            "右版细节更稳定",
            "左版疑似放大",
            "同内容同剪辑",
            "H.264 8 bit SDR",
            "HEVC · 3840 × 2160",
            "未匹配",
            "超出分辨率上限",
            "符合示例规格",
            "实机",
            "左版细节 0.32",
            "0.98765",
            "0.99321",
            "-0.125",
            "175",
            "有效 3 / 3",
            "1,200 毫秒",
            "24 帧",
            "6 次",
            "无参考对齐比较",
            "每对最多 3 窗",
            "片头",
            "压缩",
            "模糊",
            "picture-v1",
            "signal-v1",
            "ffprobe",
            "ffmpeg",
            "9.1",
            "b" * 64,
            "c" * 64,
            "d" * 64,
            "reelnester picture --config library.toml --replay " + report["id"],
        ):
            self.assertIn(text, html)
        self.assertNotIn("reelnester apply", html)
        report["pairs"][0]["winner"] = report["pairs"][0]["primary"]
        report["summary"].update(disagreements=0)
        self.assertIn('href="#same"', render(report))
        self.assertNotIn('href="#different"', render(report))

    def test_prioritizes_disagreements_and_preserves_right_hand_primary(self):
        report = sample()
        pair = report["pairs"][0]
        pair.update(primary=pair["right"], primary_target="电影/夜航.mp4", winner=pair["left"])
        report["pairs"] = [
            dict(pair, title="海岸", decision="fallback", winner=None),
            dict(pair, title="余晖", winner=pair["right"]),
            pair,
        ]
        report["summary"].update(pairs=3, suggested=2, fallback=1)
        html = render(report)
        self.assertLess(html.index("夜航"), html.index("余晖"))
        self.assertLess(html.index("余晖"), html.index("海岸"))
        self.assertIn("右版 · 当前主版", html)
        self.assertIn("左版 · 画质建议", html)
        self.assertIn("电影/夜航.mp4", html)
        self.assertNotIn("副本/夜航.mp4", html)
        for anchor in ("different", "same", "pending"):
            self.assertIn(f'href="#{anchor}"', html)
            self.assertEqual(html.count(f'id="{anchor}-1"'), 1)
            self.assertIn(f'aria-describedby="{anchor}-1"', html)

    def test_rejected_windows_and_missing_primary_do_not_imply_a_winner(self):
        report = sample()
        pair = report["pairs"][0]
        pair.update(decision="fallback", winner=None, reason="有效窗口不足", notes=[])
        pair["windows"][1].update(ok=False, detail="", reason="静态帧")
        report["summary"].update(suggested=0, disagreements=0, fallback=1)
        report["cost"].update(valid_windows=2)
        html = render(report)
        for text in ("沿用原选版", "有效窗口不足", "静态帧", "已剔除", "有效 2 / 3"):
            self.assertIn(text, html)
        pair.update(
            primary=None, primary_target="", baseline_reason="", windows=[], anchors=[], edition=""
        )
        pair["versions"][0].update(compatible="未测", compatibility_reason="缺少流信息")
        html = render(report)
        for text in ("尚无主版", "未采样", "无对齐窗口", "未测", "缺少流信息"):
            self.assertIn(text, html)
        for text in ("None", "已剔除", "优先保留中文音轨", "沿用原选版"):
            self.assertNotIn(text, html)

    def test_empty_limited_disabled_and_larger_groups_are_distinct(self):
        report = sample()
        report.update(pairs=[], compared=False, limited=True)
        report["summary"].update(pairs=0, suggested=0, disagreements=0)
        html = render(report)
        for text in (
            "没有候选对",
            "候选上限",
            "best_version = true",
            "compare_content = true",
            "reelnester all --config library.toml",
            "reelnester picture --config library.toml",
        ):
            self.assertIn(text, html)
        report.update(
            compared=True,
            limited=False,
            larger=[dict(primary="甲.mkv", members=["甲.mkv", "乙.mkv", "丙.mkv"], reason="按原盘排序")],
        )
        report["summary"].update(large_groups=1)
        html = render(report)
        for text in ("3 版及以上", "甲.mkv", "乙.mkv", "丙.mkv", "按原盘排序"):
            self.assertIn(text, html)
        for text in ("compare_content = true", "候选上限"):
            self.assertNotIn(text, html)

    def test_untrusted_text_is_inert_and_navigation_is_local(self):
        report = sample()
        source = render(report)
        raw = '甲\r\n乙</style><script>bad()</script><img src=x onerror="x"> &'
        report.update(profile=raw, budget=raw)
        pair = report["pairs"][0]
        pair.update(left=raw, primary=raw, primary_target=raw, title=raw, notes=[raw])
        pair["windows"][1].update(reason=raw, detail=raw)
        pair["versions"][1].update(spec=raw, compatibility_reason=raw)
        html = render(report)
        self.assertGreaterEqual(html.count(escape(raw).replace("\r", "&#13;")), 10)
        page = Page(html)
        self.assertEqual(page.elements, Page(source).elements)
        self.assertEqual(set(page.blocks), {"style"})
        digest = b64encode(sha256(page.blocks["style"].encode()).digest()).decode()
        policy = next(attrs["content"] for _, attrs in page.elements if "http-equiv" in attrs)
        for directive in (
            "default-src 'none'",
            "base-uri 'none'",
            "form-action 'none'",
            f"style-src 'sha256-{digest}'",
        ):
            self.assertIn(directive, policy)
        self.assertNotIn("unsafe-", policy)
        anchors = [attrs["id"] for _, attrs in page.elements if "id" in attrs]
        tags = [tag for tag, _ in page.elements]
        self.assertIn("details", tags)
        self.assertIn("textarea", tags)
        for tag, attrs in page.elements:
            self.assertNotIn(tag, ("form", "script", "button", "iframe", "object", "link", "input"))
            self.assertFalse(any(k.startswith("on") or k in ("src", "style") for k in attrs))
            if tag == "a":
                self.assertTrue(attrs["href"].startswith("#"))
                self.assertEqual(anchors.count(attrs["href"][1:]), 1)
            if tag == "textarea":
                self.assertIn("readonly", attrs)
                self.assertTrue(attrs["aria-label"])
