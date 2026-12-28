"""Check the offline boundary independently of a browser or live inventory."""

import json
import unittest
from base64 import b64encode
from copy import deepcopy
from hashlib import sha256
from html.parser import HTMLParser

from reelnester.batch_report import render


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.elements = []
        self.blocks = {}
        self.block = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        self.elements.append((tag, attributes))
        if tag in ("script", "style"):
            self.block = attributes.get("id", tag)
            self.blocks[self.block] = ""

    def handle_data(self, data):
        if self.block:
            self.blocks[self.block] += data

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.block = None


class BatchReportTests(unittest.TestCase):
    def test_payload_round_trips_verbatim_without_mutating_the_snapshot(self):
        members = [
            dict(
                source="资料/甲.mkv", role="primary", probe={"seconds": 0, "audio": [], "subtitles": []}
            ),
            dict(source="资料/乙.mkv", role="candidate", probe={}),
        ]
        groups = [dict(id="a" * 64, members=members), dict(id="b" * 64, members=[])]
        actions = {groups[0]["id"]: "confirm", groups[1]["id"]: "hold"}
        original = deepcopy((groups, actions))
        html = render("c" * 64, groups, actions)
        payload = json.loads(Page(html).blocks["data"])
        self.assertEqual(payload, dict(plan_id="c" * 64, groups=groups, actions=actions))
        self.assertEqual((groups, actions), original)
        self.assertEqual(html, render("c" * 64, groups, dict(reversed(actions.items()))))

    def test_untrusted_values_cannot_change_the_executable_blocks_or_markup(self):
        raw = """</script><img src=x onerror="bad()"> & <!-- <style> \u2028 \u2029"""
        page = Page(render(raw, [dict(title=raw, members=[dict(source=raw)])], {raw: raw}))
        clean = Page(render("a" * 64, [], {}))
        self.assertEqual(page.elements, clean.elements)
        self.assertNotIn("<", page.blocks["data"])
        self.assertEqual(json.loads(page.blocks["data"])["groups"][0]["members"][0]["source"], raw)
        policy = next(attrs["content"] for tag, attrs in page.elements if "http-equiv" in attrs)
        self.assertIn("default-src 'none'", policy)
        self.assertIn("form-action 'none'", policy)
        self.assertIn("base-uri 'none'", policy)
        self.assertNotIn("unsafe-", policy)
        for kind in ("style", "script"):
            self.assertEqual(page.blocks[kind], clean.blocks[kind])
            digest = b64encode(sha256(page.blocks[kind].encode()).digest()).decode()
            self.assertIn(f"{kind}-src 'sha256-{digest}'", policy)
        for tag, attrs in page.elements:
            self.assertNotIn(tag, ("form", "iframe", "object", "link"))
            self.assertFalse(any(key.startswith("on") or key in ("href", "src") for key in attrs))
        for operation in (
            "innerHTML",
            "eval(",
            "fetch(",
            "XMLHttpRequest",
            "localStorage",
            "sessionStorage",
        ):
            self.assertNotIn(operation, page.blocks["script"])

    def test_no_script_or_empty_report_cannot_trigger_a_decision_or_download(self):
        page = Page(render("a" * 64, [], {}))
        self.assertIn(("noscript", {}), page.elements)
        self.assertEqual(json.loads(page.blocks["data"])["groups"], [])
        controls = {attrs.get("id"): attrs for tag, attrs in page.elements if tag == "button"}
        for name in ("confirm", "hold", "undo", "restore", "clear", "export"):
            self.assertIn("disabled", controls[name])
            self.assertEqual(controls[name]["type"], "button")
