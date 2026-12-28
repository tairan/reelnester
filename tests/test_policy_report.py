"""Exercise policy previews with synthetic decisions and untrusted text only."""

import unittest
from base64 import b64encode
from copy import deepcopy
from hashlib import sha256
from html import escape

from reelnester.policy_report import render
from tests.test_batch_report import Page


def sample(source="来片/夜航.mkv"):
    identity = dict(work="tv/901", season=0, episode=2, edition="导演剪辑")
    before = dict(
        **identity, status="move", primary=True, target="剧集/夜航.mkv", reason="实测画面像素优先"
    )
    after = dict(
        **identity,
        status="duplicate",
        primary=False,
        target="副本/夜航.mkv",
        winner="来片/中文.mkv",
        reason="正片音轨语言 zho 优先",
    )
    current = dict(
        scan_id="a" * 64,
        plan_id="b" * 64,
        candidate_id="c" * 64,
        checks=dict(replayed=True, projected_moves=0, projected_unavailable=0, review_retained=True),
        blockers=[],
        unlabelled=1,
        changes={source: dict(before=before, after=after)},
        labels={
            source: dict(before=False, after=True, expected=dict(**identity, primary=False)),
            "来片/夜航.srt": dict(before=True, after=True, expected=dict(related=source)),
            "来片/待定.mkv": dict(before=True, after=True, expected=dict(status="review")),
        },
    )
    rules = dict(
        schema=1,
        version="偏好.2",
        preference="language",
        languages=["zho", "eng"],
        scope=["tv/901"],
        template="plex-v1",
    )
    return dict(schema=1, rules=rules, fingerprint="f" * 64, ok=True, snapshots=[current])


class PolicyReportTests(unittest.TestCase):
    def test_decisions_labels_and_activation_are_distinct(self):
        report = sample()
        saved = deepcopy(report)
        html = render(report)
        self.assertEqual(report, saved)
        self.assertEqual(html, render(report))
        for text in (
            "仅预览",
            "当前快照",
            "偏好.2",
            "语言优先",
            "zho → eng",
            "plex-v1",
            "tv/901",
            "S00E02",
            "导演剪辑",
            "主版",
            "副本",
            "剧集/夜航.mkv",
            "副本/夜航.mkv",
            "实测画面像素优先",
            "正片音轨语言 zho 优先",
            "来片/中文.mkv",
            "来片/夜航.srt",
            "来片/待定.mkv",
            "待复核",
            "不匹配",
            "缺少身份标注",
            "不代表",
            "a" * 64,
            "b" * 64,
            "c" * 64,
            "原参数",
            "--enable " + report["fingerprint"],
        ):
            self.assertIn(text, html)
        self.assertNotIn("reelnester apply", html)

    def test_grouped_changes_explain_what_changed_even_when_paths_match(self):
        source = "来片/甲\r\n乙.mkv"
        report = sample(source)
        changes = report["snapshots"][0]["changes"]
        before = changes[source]["before"]
        for path, fields in (
            ("乙.mkv", dict(reason="回退画质排序")),
            ("丙.mkv", dict(target="新去向.mkv")),
            ("丁.mkv", dict(episode=3)),
        ):
            changes[path] = dict(before=before, after=dict(before, **fields))
        html = render(report)
        self.assertEqual(html.count("<h3>"), 1)
        self.assertIn("来片/甲&#13;\n乙.mkv", html)
        for text in ("4 条变化", "主版 → 副本", "仅依据变化", "去向变化", "身份变化", "S00E03"):
            self.assertIn(text, html)
        self.assertEqual(html, render(report))

    def test_blocked_history_prevents_current_activation(self):
        report = sample()
        report["ok"] = False
        history = deepcopy(report["snapshots"][0])
        history["plan_id"] = "d" * 64
        history["blockers"] = [dict(code="owner", source="字幕.srt", reason="附件改绑到其他来源")]
        history["labels"] = {}
        history["changes"] = {
            "字幕.srt": dict(
                before=dict(status="move", target="甲.srt", related="甲.mkv"),
                after=dict(status="move", target="乙.srt", related="乙.mkv"),
            ),
        }
        history["checks"].update(projected_moves=7, projected_unavailable=4, review_retained=False)
        report["snapshots"].append(history)
        html = render(report)
        self.assertNotIn("--enable", html)
        self.assertLess(html.index("当前快照"), html.index("历史快照 1"))
        for text in (
            "阻断",
            history["plan_id"],
            "附件改绑到其他来源",
            "字幕.srt",
            "甲.mkv",
            "乙.mkv",
            "未提供独立标注",
            "额外移动 7",
            "查询不可用 4",
            "复核项变化",
        ):
            self.assertIn(text, html)

    def test_failed_calculation_is_not_an_empty_comparison(self):
        report = sample()
        current = report["snapshots"][0]
        current.update(changes={}, labels={}, unlabelled=0)
        self.assertIn("无决策变化", render(report))
        report["ok"] = False
        current.update(
            candidate_id=None,
            unlabelled=None,
            checks={},
            blockers=[dict(code="replay", source="", reason="离线计算失败")],
        )
        html = render(report)
        for text in ("离线计算失败", "整个快照", "未生成", "未测"):
            self.assertIn(text, html)
        for text in ("--enable", "无决策变化", "None", "额外移动 0"):
            self.assertNotIn(text, html)

    def test_untrusted_text_is_inert_and_styles_are_hash_bound(self):
        raw = """甲\n  乙</style><script>alert(1)</script><img src=x onerror="x"> & '"""
        report = sample(raw)
        report["snapshots"][0]["changes"][raw]["after"].update(target=raw, winner=raw, reason=raw)
        report["rules"]["version"] = raw
        html = render(report)
        page = Page(html)
        self.assertEqual(page.elements, Page(render(sample("甲"))).elements)
        self.assertGreaterEqual(html.count(escape(raw)), 6)
        self.assertNotIn(raw, html)
        self.assertEqual(set(page.blocks), {"style"})
        digest = b64encode(sha256(page.blocks["style"].encode()).digest()).decode()
        csp = next(attrs["content"] for tag, attrs in page.elements if "http-equiv" in attrs)
        for directive in (
            "default-src 'none'",
            "base-uri 'none'",
            "form-action 'none'",
            f"style-src 'sha256-{digest}'",
        ):
            self.assertIn(directive, csp)
        self.assertNotIn("unsafe-", csp)
        for tag, attrs in page.elements:
            self.assertNotIn(tag, ("form", "iframe", "object", "link", "script", "button"))
            self.assertTrue(attrs.get("href", "#").startswith("#"))
            self.assertFalse(any(k.startswith("on") or k in ("src", "style") for k in attrs))
