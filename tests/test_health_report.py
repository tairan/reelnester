"""Static health report contracts using a synthetic snapshot only."""

import unittest
from base64 import b64encode
from copy import deepcopy
from hashlib import sha256
from html import escape

from reelnester.health_report import render
from tests.test_batch_report import Page


def sample(path="剧集/夜航/第一集.mkv"):
    work = dict(work="tv/901", title="夜航", paths=[path])
    episode = dict(work, season=0, episode=1)
    member = dict(source=path, status="review", reason="核实正片归属")
    group = dict(title="夜航", label="同组", members=[member])
    finding = dict(
        code="missing_episode",
        title="已播出但未找到",
        risk="P1",
        season=0,
        episode=2,
        path=path,
        evidence=["季表完整"],
        advice="先排查合并集",
    )
    upgrade = dict(
        episode,
        path=path,
        edition="导演剪辑",
        width=960,
        height=540,
        evidence=["已核实尺寸"],
        advice="核实其他版本",
    )
    paths = [path, "隔离/别名.mkv"]
    file = dict(
        paths=paths,
        size=4096,
        allocated=None,
        inode=314,
        device=8,
        nlink=2,
        external_links=0,
        zones=["library", "quarantine"],
        protected=True,
    )
    totals = dict(
        bytes=4096,
        allocated=None,
        quarantine_bytes=0,
        pending_bytes=0,
        shared_bytes=4096,
        external_bytes=0,
        theoretical_bytes=None,
        released_bytes=0,
        hash_status="skipped",
        hash_candidates=0,
        hashed_files=0,
    )
    summary = dict(
        works=1,
        episodes=1,
        files=1,
        paths=2,
        videos=1,
        review_groups=1,
        duplicates=None,
        findings=1,
        upgrades=1,
        unresolved=1,
    )
    return dict(
        as_of="2026-01-02",
        scanned_at="2026-01-03T04:05:06Z",
        previous=None,
        target_height=1080,
        partial=True,
        hash_duplicates=False,
        summary=summary,
        works=[work],
        episodes=[episode],
        review=dict(reason="", groups=[group]),
        storage=dict(summary=totals, files=[file], duplicates=[]),
        findings=[finding],
        upgrades=[upgrade],
        assessment=dict(not_measured=[dict(path="预告.mkv", reason="附属视频")]),
        unresolved=[dict(path="原盘", reason="原盘身份未确认")],
        trend=dict(
            baseline=True, delta={}, first_seen=[], new=[], fixed=[], persistent=[], unverified=[]
        ),
    )


class HealthReportTests(unittest.TestCase):
    def test_overview_links_to_evidence_and_distinguishes_an_unmeasured_baseline(self):
        report = sample()
        saved = deepcopy(report)
        html = render(report)
        self.assertEqual(report, saved)
        self.assertEqual(html, render(report))
        for target in (
            "works",
            "episodes",
            "files",
            "quarantine",
            "review",
            "duplicates",
            "findings",
            "upgrades",
            "unresolved",
        ):
            self.assertIn(f'href="#{target}"', html)
            self.assertEqual(html.count(f'id="{target}"'), 1)
        for text in (
            "首次扫描",
            "未测",
            "--hash-duplicates",
            "硬链接",
            "隔离/别名.mkv",
            "314",
            "tv/901",
            "核实正片归属",
            "S00E01",
            "S00E02",
            "已播出但未找到",
            "季表完整",
            "先排查合并集",
            "导演剪辑",
            "960 × 540",
            "1080",
            "已核实尺寸",
            "核实其他版本",
            "附属视频",
            "原盘身份未确认",
            "私密",
            "--redact",
            "redacted.json",
        ):
            self.assertIn(text, html)
        for text in ("None", 'href="#fixed"', "已修复 0", "已分配 0 B"):
            self.assertNotIn(text, html)
        report["review"].update(reason="计划已过期", groups=[])
        report["summary"]["review_groups"] = None
        unavailable = render(report)
        self.assertIn("计划已过期", unavailable)
        self.assertIn("待复核组</span><strong>未测", unavailable)
        self.assertIn("重复组</span><strong>未测", unavailable)
        self.assertIn("理论可节省<strong>未测", unavailable)

    def test_trend_uses_observed_categories_without_repeating_the_current_findings(self):
        report = sample()
        trend = report["trend"]
        trend.update(baseline=False, delta=dict(files=-2, works=1, allocated=-1024))
        report["previous"] = "a" * 64
        current = report["findings"].pop()
        for key in ("new", "first_seen", "persistent", "fixed", "unverified"):
            record = dict(current, path=f"{key}.mkv")
            trend[key].append(dict(record, reason=f"{key} 的判据"))
            if key in ("new", "first_seen", "persistent"):
                report["findings"].append(record)
        report["summary"]["findings"] = 3
        html = render(report)
        for key in ("new", "first_seen", "persistent", "fixed", "unverified"):
            self.assertIn(f'href="#{key}"', html)
            self.assertEqual(html.count(f'id="{key}"'), 1)
            self.assertEqual(html.count(f"{key}.mkv"), 1)
            self.assertIn(f"{key} 的判据", html)
        for text in ("新增", "首次发现", "持续", "已修复", "未复验", "+1", "-2", "-1 KiB", "无法证明"):
            self.assertIn(text, html)

    def test_storage_shows_duplicate_evidence_and_independent_space_measures(self):
        report = sample()
        report["hash_duplicates"] = True
        report["summary"].update(duplicates=1, files=2, paths=3)
        storage = report["storage"]
        storage["summary"].update(
            theoretical_bytes=4096,
            quarantine_bytes=4096,
            hash_status="complete",
            hash_candidates=2,
            hashed_files=2,
            bytes=8192,
            allocated=8192,
        )
        storage["files"].append(
            dict(
                storage["files"][0],
                paths=["副本.mkv"],
                inode=315,
                nlink=1,
                zones=["quarantine"],
                protected=False,
            )
        )
        storage["duplicates"].append(
            dict(
                paths=[*storage["files"][0]["paths"], "副本.mkv"],
                sha256="d" * 64,
                files=2,
                size=4096,
                bytes=4096,
                protected_files=1,
                protected_library=True,
            )
        )
        html = render(report)
        for text in (
            "理论可节省",
            "实际释放",
            "0 B",
            "隔离占用",
            "4 KiB",
            "8 KiB",
            "d" * 64,
            "副本.mkv",
            "2 个物理文件",
            "3 条路径",
            "隔离区独占 · 1 个文件",
        ):
            self.assertIn(text, html)

    def test_partial_hashing_and_large_inventory_retain_missing_evidence_and_all_paths(self):
        report = sample()
        report["hash_duplicates"] = True
        storage = report["storage"]
        storage["summary"].update(hash_status="incomplete", hash_candidates=2, hashed_files=1)
        storage["files"][0].update(
            zones=["quarantine"], external_links=1, nlink=3, hash_status="unverified"
        )
        storage["files"].extend(
            dict(
                storage["files"][0],
                paths=[f"归档/{i}.mkv"],
                inode=500 + i,
                zones=["library"],
                external_links=0,
                nlink=1,
                hash_status="excluded",
            )
            for i in range(110)
        )
        report["summary"].update(files=111, paths=112)
        html = render(report)
        for text in (
            "已核对 1 / 2",
            "SHA-256 未核实",
            "范围外硬链接 1 条",
            "隔离区独占 · 0 个文件",
            "第 11–110 项",
            "归档/109.mkv",
            "理论可节省<strong>未测",
        ):
            self.assertIn(text, html)

    def test_private_text_cannot_change_markup_or_create_remote_or_writable_controls(self):
        raw = '甲\r\n乙</style><script>bad()</script><img src=x onerror="x"> &'
        report = sample(raw)
        report["findings"][0].update(title=raw, evidence=[raw], advice=raw)
        report["review"]["groups"][0]["members"][0].update(reason=raw)
        report["upgrades"][0].update(edition=raw)
        html = render(report)
        self.assertIn(escape(raw).replace("\r", "&#13;"), html)
        page = Page(html)
        self.assertEqual(page.elements, Page(render(sample())).elements)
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
        for tag, attrs in page.elements:
            self.assertNotIn(tag, ("form", "script", "button", "iframe", "object", "link"))
            self.assertTrue(attrs.get("href", "#").startswith("#"))
            self.assertFalse(any(k.startswith("on") or k in ("src", "style") for k in attrs))
