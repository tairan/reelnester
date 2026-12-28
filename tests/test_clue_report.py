"""Read-only local clue report using synthetic, private inputs."""

import unittest
from base64 import b64encode
from copy import deepcopy
from hashlib import sha256
from html import escape

from reelnester.clue_report import render
from tests.test_batch_report import Page


def sample():
    match = dict(source="ocr", at_ms=3723004, stream="v:0", phrase="雾岛归航")
    movie = dict(
        kind="movie",
        id=901,
        name="雾岛归航",
        year=1987,
        aliases=["归航之夜"],
        source="私有片单",
        matches=[match, dict(match, source="subtitle", stream="来片/甲.srt", at_ms=0)],
    )
    source = dict(
        source="ocr",
        status="ok",
        reason="成功提取文字",
        sample_bytes=4096,
        observed=3,
        scopes=["视频开头和片尾"],
        engine=dict(name="读图", version="1.2", model="字符模型", sha256="e" * 64, settings={"步长": 7}),
    )
    subtitle = dict(source, source="subtitle", engine={}, scopes=["外置字幕 甲.srt"])
    item = dict(
        path="来片/甲.mkv",
        target="待识别/甲.mkv",
        original_reason="缺少可靠片名",
        original_evidence=["未发现 NFO", "仅有时长"],
        status="unique",
        reason="仅命中一部作品",
        candidates=[movie],
        sources=[source, subtitle],
    )
    return dict(
        id="a" * 64,
        scan_id="b" * 64,
        plan_id="c" * 64,
        evidence_id="d" * 64,
        policy="clues-v1",
        items=[item],
    )


class ClueReportTests(unittest.TestCase):
    def test_original_plan_and_new_evidence_survive_replay_without_confirming_a_match(self):
        report = sample()
        report["items"][0]["sources"][0]["transcript"] = "不应显示的原始对白"
        before = deepcopy(report)
        html = render(report)
        self.assertEqual(report, before)
        self.assertEqual(html, render(report))
        for text in (
            "离线只读",
            "私密",
            "原复核理由",
            "缺少可靠片名",
            "既有证据",
            "未发现 NFO",
            "仅有时长",
            "来片/甲.mkv",
            "原计划去向",
            "待识别/甲.mkv",
            "单一候选",
            "仅命中一部作品",
            "雾岛归航",
            "归航之夜",
            "1987",
            "movie/901",
            "私有片单",
            "01:02:03.004",
            "00:00:00.000",
            "来片/甲.srt",
            "v:0",
            "轨道 ",
            "外挂 ",
            "视频开头和片尾",
            "外置字幕 甲.srt",
            "4,096",
            "观测 3 条",
            "读图",
            "1.2",
            "字符模型",
            "e" * 64,
            "步长",
            "clues-v1",
            "b" * 64,
            "c" * 64,
            "d" * 64,
            "模型猜测不能单独触发归档",
            "同名",
            "翻拍",
            "对白",
            "预告片",
            "季集",
            "剪辑",
            "独立查证",
            "使用指南",
            "reelnester clues --config library.toml --replay " + report["id"],
        ):
            self.assertIn(text, html)
        for text in ("不应显示的原始对白", "reelnester apply", "已确认归属", "置信度", 'href="#none"'):
            self.assertNotIn(text, html)

    def test_short_audio_distinguishes_requested_window_from_actual_duration(self):
        report = sample()
        report["items"][0]["sources"][0].update(
            source="speech",
            status="empty",
            sample_bytes=32_000,
            scopes=["第一音轨", "0.000–10.000 秒"],
            observed=0,
        )
        html = render(report)
        self.assertIn("请求区间", html)
        self.assertIn("0.000–10.000 秒", html)
        self.assertIn("实际音频共 1.000 秒", html)

    def test_conflicts_and_incomplete_measurements_retain_all_candidates(self):
        report = sample()
        item = report["items"][0]
        movie = item["candidates"][0]
        other = dict(movie, kind="tv", id=902, year=2019, aliases=[])
        audio = dict(
            item["sources"][0],
            source="speech",
            status="unavailable",
            reason="语音模型缺失",
            engine={},
            scopes=[],
            observed=0,
            sample_bytes=0,
        )
        report["items"] = [
            dict(
                item,
                path="乙.mkv",
                status="unavailable",
                reason="部分来源未测",
                sources=[*item["sources"], audio],
            ),
            dict(item, path="丙.mkv", status="ambiguous", reason="同名冲突", candidates=[movie, other]),
            dict(
                item,
                path="丁.mkv",
                status="none",
                reason="短词未匹配",
                candidates=[],
                sources=[
                    dict(audio, status="empty", reason="未提取到文字"),
                    dict(audio, source="subtitle", status="unsupported", reason="仅有图形字幕"),
                ],
            ),
        ]
        html = render(report)
        self.assertEqual(html.count("movie/901"), 2)
        # Only the completed empty measurement has an observed zero.
        self.assertEqual(html.count("观测 0 条"), 1)
        for text in (
            "候选冲突",
            "同名冲突",
            "tv/902",
            "2019",
            "部分来源未测",
            "语音模型缺失",
            "证据不完整",
            "未命中",
            "短词未匹配",
            "未提取到文字",
            "不支持",
            "仅有图形字幕",
        ):
            self.assertIn(text, html)
        for anchor in ("ambiguous", "unavailable", "none"):
            self.assertIn(f'href="#{anchor}"', html)
            self.assertIn(f'aria-describedby="{anchor}-1"', html)
        self.assertNotIn('href="#unique"', html)

    def test_unmeasured_and_empty_reports_do_not_imply_a_negative_result(self):
        report = sample()
        item = report["items"][0]
        item.update(
            status="unavailable",
            reason="文件不可用",
            sources=[],
            candidates=[],
            target="",
            original_evidence=[],
        )
        html = render(report)
        for text in ("文件不可用", "未测", "未记录", "未确定"):
            self.assertIn(text, html)
        self.assertNotIn('href="#none"', html)
        report["items"] = []
        empty = render(report)
        self.assertIn("没有待复核文件", empty)
        self.assertNotIn('href="#unavailable"', empty)
        self.assertIn("--replay " + report["id"], empty)

    def test_untrusted_text_cannot_add_markup_or_remote_actions(self):
        report = sample()
        clean = Page(render(report))
        raw = '甲\r\n乙</style></textarea><script>bad()</script><img src=x onerror="x"> &'
        item = report["items"][0]
        item.update(path=raw, target=raw, original_reason=raw, original_evidence=[raw, raw], reason=raw)
        movie = item["candidates"][0]
        movie.update(name=raw, aliases=[raw], source=raw)
        movie["matches"][0].update(phrase=raw, stream=raw)
        item["sources"][0].update(scopes=[raw], reason=raw, engine={"label": raw})
        html = render(report)
        self.assertGreaterEqual(html.count(escape(raw).replace("\r", "&#13;")), 13)
        page = Page(html)
        self.assertEqual(page.elements, clean.elements)
        self.assertEqual(set(page.blocks), {"style"})
        digest = b64encode(sha256(page.blocks["style"].encode()).digest()).decode()
        policy = next(attrs["content"] for _, attrs in page.elements if "http-equiv" in attrs)
        for rule in (
            "default-src 'none'",
            "base-uri 'none'",
            "form-action 'none'",
            f"style-src 'sha256-{digest}'",
        ):
            self.assertIn(rule, policy)
        self.assertNotIn("unsafe-", policy)
        ids = [attrs["id"] for _, attrs in page.elements if "id" in attrs]
        self.assertEqual(len(ids), len(set(ids)))
        for tag, attrs in page.elements:
            self.assertNotIn(tag, ("form", "script", "button", "iframe", "object", "link", "input"))
            self.assertFalse(any(k.startswith("on") or k in ("src", "style") for k in attrs))
            if tag == "a":
                self.assertTrue(attrs["href"].startswith("#"))
                self.assertIn(attrs["href"][1:], ids)
            if tag == "textarea":
                self.assertIn("readonly", attrs)
                self.assertTrue(attrs["aria-label"])
