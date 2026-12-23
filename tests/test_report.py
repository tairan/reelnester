"""Synthetic report checks. No live paths, catalog, or browser dependencies."""

import unittest
from base64 import b64encode
from copy import deepcopy
from hashlib import sha256
from html import escape
from html.parser import HTMLParser

from reelnester.report import render


def sample(count=4):
    entries, items = {}, {}
    for i in range(count):
        ext = ("mkv", "srt", "mp4", "jpg")[i % 4]
        name = f"星河纪事.S01E{i + 1:02d}.1080p.WEB-DL.zh-Hans.{ext}"
        src = f"_Incoming/星河纪事/Season 01/{name}"
        dst = "_Review/NeedsIdentification/" + src if i % 2 == 0 else src
        reason = ("集号与目录不一致", "缺少同名视频", "多个作品候选", "无法确认关联作品")[i % 4]
        entries[src] = {
            "kind": "file",
            "target": dst,
            "status": "review",
            "reason": reason,
            "evidence": ["季目录与文件名无法相互印证", "保留现有信息供人工复核"],
        }
        items[src] = {"target": dst, "reason": reason, "fingerprint": f"{i + 1:064x}"}
    old = "_Incoming/夏日.mp4"
    new = "Movies/夏日 (2025)/夏日 (2025) [1080p].mp4"
    entries[old] = {
        "kind": "file",
        "status": "move",
        "target": new,
        "reason": "作品与年份一致",
        "media": {"name": "夏日", "kind": "movie", "id": 9, "year": 2025, "version": "1080p"},
    }
    entries["Movies"] = {"kind": "dir", "status": "keep", "target": "Movies"}
    entries[".DS_Store"] = {"kind": "file", "status": "system", "target": ".DS_Store"}
    empty = {"空白": "empty", "缓存": "system_only", "归档": "after_moves"}
    return (
        {"scan_id": "a" * 64, "plan_id": "b" * 64, "entries": entries, "empty_dirs": empty},
        {"items": items},
    )


class Audit(HTMLParser):
    def __init__(self, doc):
        super().__init__()
        self.tags, self.attrs, self.static, self.initial = [], [], {}, []
        self.block = None
        self.feed(doc)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        attrs = dict(attrs)
        self.attrs.append(attrs)
        if tag in ("style", "script"):
            self.block = tag
        if tag == "details" and "data-type" in attrs and "hidden" not in attrs:
            self.initial.append(attrs["data-type"])

    def handle_data(self, data):
        if self.block:
            self.static[self.block] = self.static.get(self.block, "") + data

    def handle_endtag(self, tag):
        if tag == self.block:
            self.block = None


class ReportTests(unittest.TestCase):
    def test_selection_rows_identify_only_group_members_and_keep_review_separate(self):
        plan, review = sample()
        entries = plan["entries"]
        self.assertNotIn('data-mode="versions"', render(plan, review))
        plan["selections"] = {}
        self.assertNotIn('data-mode="versions"', render(plan, review))
        main = "Movies/夏日 (2025)/夏日 (2025) [2160p].mp4"
        copy = "_Incoming/夏日.mp4"
        archived = "_Review/Duplicates/夏日 [1080p].mp4"
        entries[main] = dict(kind="file", status="keep", target=main, reason="保留主版")
        entries[copy].update(status="duplicate", target=archived, winner=main, reason="保留副本")
        entries["_Incoming/夏日.en.srt"] = dict(
            kind="file",
            status="duplicate",
            reason="与视频归档",
            related=copy,
            winner=main,
            target=archived.replace(".mp4", ".en.srt"),
        )
        plan["selections"][main] = dict(members=sorted([main, copy]), reason="实测像素更高")
        side = next(p for p in review["items"] if p.endswith(".srt"))
        review["items"][side].update(possible_video_targets=[main], check="核对时间轴，尚未绑定。")
        before = deepcopy((plan, review))
        doc = render(plan, review)
        self.assertEqual((plan, review), before)
        audit = Audit(doc)
        self.assertEqual(doc.count('data-mode="versions"'), 1)
        self.assertEqual(doc.count('data-version="primary"'), 1)
        self.assertEqual(doc.count('data-version="duplicate"'), 1)
        self.assertIn("版本选择", doc)
        self.assertIn("实测像素更高", doc)
        self.assertIn("主版来源", doc)
        self.assertIn("主版目标", doc)
        self.assertIn("副本目标", doc)
        self.assertEqual(doc.count("尚未绑定"), 1)
        self.assertIn("核对时间轴，尚未绑定。", doc)
        self.assertIn("主版依据", doc)
        self.assertIn('<span class="why">保留副本</span>', doc)
        self.assertIn('<span class="criterion">实测像素更高</span>', doc)
        self.assertIn(escape(archived), doc)
        self.assertEqual(audit.initial.count("side"), 2)
        self.assertEqual(len(audit.initial), 4)
        self.assertEqual(doc.count('class="copy"'), 4)
        self.assertIn("<dt>全部文件</dt><dd>8</dd>", doc)
        self.assertIn("<dt>路径调整</dt><dd>4</dd>", doc)
        del review["items"][side]["check"]
        self.assertIn("附件尚未绑定", render(plan, review))

    def test_selection_values_are_text_and_never_inline_handlers(self):
        plan, review = sample()
        raw = """<img src=x onerror="bad()"> & </script>"""
        winner, other = "In/" + raw + ".mp4", "In/b.mkv"
        plan["entries"][winner] = dict(kind="file", target="Movies/" + raw, status="move", reason=raw)
        plan["entries"][other] = dict(
            kind="file", target="Copies/" + raw, status="duplicate", winner=winner
        )
        plan["selections"] = {winner: dict(members=[other, winner], reason=raw)}
        next(iter(review["items"].values()))["possible_video_targets"] = ["Movies/" + raw]
        doc = render(plan, review)
        audit = Audit(doc)
        self.assertNotIn(raw, doc)
        self.assertNotIn("img", audit.tags)
        self.assertEqual(audit.static, Audit(render(*sample())).static)
        self.assertNotIn(raw, str(audit.attrs))
        self.assertGreaterEqual(doc.count(escape(raw)), 7)

    def test_counts_and_default_visibility(self):
        plan, review = sample()
        before = deepcopy((plan, review))
        doc = render(plan, review)
        self.assertEqual((plan, review), before)
        self.assertEqual(doc, render(plan, review))
        for label, count in (("全部文件", 6), ("路径调整", 3), ("待复核", 4), ("待核视频", 2)):
            self.assertIn(f"<dt>{label}</dt><dd>{count}</dd>", doc)
        self.assertCountEqual(Audit(doc).initial, ["video", "video", "side", "side"])
        self.assertIn("DRY-RUN", doc)
        self.assertIn("未移动、改名或删除", doc)
        for text in (
            "当前为空",
            "仅含系统项",
            "调整后为空",
            "TMDB movie/9",
            plan["scan_id"],
            plan["plan_id"],
        ):
            self.assertIn(text, doc)
        self.assertEqual(doc.count('class="copy"'), 4)
        self.assertIn("This product uses the TMDB API but is not endorsed or certified by TMDB.", doc)

    def test_untrusted_values_stay_text(self):
        benign = Audit(render(*sample()))
        raw = """</script><img src=x onerror="unsafe()"> <button onclick='bad'> &"""
        plan, review = sample(0)
        src = "In/" + raw + ".mkv"
        plan["scan_id"] = plan["plan_id"] = raw
        plan["empty_dirs"] = {raw: "empty"}
        plan["entries"][src] = {
            "kind": "file",
            "status": "review",
            "target": "Out/" + raw,
            "reason": raw,
            "media": {
                "name": raw,
                "id": raw,
                "year": raw,
                "version": raw,
                "kind": raw,
                "season": 0,
                "episode": 2,
            },
            "related": raw,
            "evidence": [raw],
        }
        review["items"][src] = {"target": "Out/" + raw, "reason": raw, "fingerprint": raw}
        doc = render(plan, review)
        audit = Audit(doc)
        self.assertNotIn(raw, doc)
        self.assertGreaterEqual(doc.count(escape(raw)), 10)
        self.assertEqual(audit.static, benign.static)
        self.assertNotIn("img", audit.tags)
        self.assertEqual(audit.tags.count("script"), 1)
        self.assertFalse(
            any(any(k.startswith("on") or raw in str(v) for k, v in a.items()) for a in audit.attrs)
        )
        self.assertIn("第 0 季", doc)
        self.assertIn("第 2 集", doc)

    def test_offline_policy(self):
        doc = render(*sample(0))
        audit = Audit(doc)
        self.assertFalse({"iframe", "link", "img", "form", "a", "object"} & set(audit.tags))
        self.assertFalse(any({"src", "href", "action"} & set(a) for a in audit.attrs))
        self.assertIn("default-src 'none'", doc)
        self.assertNotIn("unsafe-inline", doc)
        for raw in audit.static.values():
            self.assertIn("sha256-" + b64encode(sha256(raw.encode()).digest()).decode(), doc)
        for forbidden in (
            "innerHTML",
            "insertAdjacentHTML",
            "eval(",
            "fetch(",
            "XMLHttpRequest",
            "localStorage",
        ):
            self.assertNotIn(forbidden, audit.static["script"])

    def test_empty_and_large_plans(self):
        plan, review = sample(0)
        plan.update(entries={}, empty_dirs={})
        self.assertFalse(Audit(render(plan, review)).initial)
        self.assertEqual(len(Audit(render(*sample(82))).initial), 82)
