"""Offline v1 preferences use only frozen, independently usable evidence."""

import tempfile
import unittest
from itertools import permutations
from pathlib import Path
from types import SimpleNamespace

from reelnester import policy_rules, quality
from reelnester.naming import TAGS
from reelnester.probe import clean_quality
from tests.test_selection import probe


def rules(preference="picture", **overrides):
    result = dict(schema=1, version="test-1", preference=preference, scope=["*"], template="inherit")
    if preference == "language":
        result["languages"] = ["zho", "eng"]
    return dict(result, **overrides)


def audio(*labels):
    return [dict(codec="aac", channels=2, language=label) for label in labels]


class PolicyRulesTests(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "policy.toml"
            path.write_text(text, encoding="utf-8")
            return policy_rules.load(path)

    def test_load_normalizes_inputs_without_reordering_priorities(self):
        data = """schema = 1
version = "影院.2+beta-3"
scope = ["tv/901", "movie/902"]
preference = "language"
languages = ["ZH", "en", "ja", "fre", "ger", "yue"]
"""
        normalized = self.load(data)
        self.assertEqual(
            normalized,
            rules(
                "language",
                version="影院.2+beta-3",
                scope=["movie/902", "tv/901"],
                languages=["zho", "eng", "jpn", "fra", "deu", "yue"],
            ),
        )
        policy_rules.validate(normalized)
        for invalid in ('["chi", "zho"]', '["und"]', '["xx"]', '["en", 1]', '"en"'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.load(data.split("languages")[0] + "languages = " + invalid)
        with self.assertRaises(ValueError):
            self.load(data + 'template = "{filename}"')

    def test_validate_requires_exact_canonical_schema(self):
        for missing in rules():
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                policy_rules.validate({k: v for k, v in rules().items() if k != missing})
        for invalid in (
            None,
            [],
            rules(schema=True),
            rules(schema=1.0),
            rules(schema=2),
            rules("other"),
            rules(["picture"]),
            rules(extra=True),
            rules(version=1),
            rules(version=""),
            rules(version="test\n"),
            rules(version="bad/path"),
            rules(version="a" * 49),
            rules(template=""),
            rules(template="plex"),
            rules(template=[]),
            rules(languages=[]),
            dict(rules(), preference="language"),
            rules("language", languages=[]),
            rules("language", languages=["zh"]),
            rules("language", languages=["eng", "eng"]),
            rules("language", languages=[[]]),
            rules("language", languages=["und"]),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                policy_rules.validate(invalid)
        for scope in (
            "*",
            [],
            [None],
            ["*", "movie/1"],
            ["tv/*"],
            ["movie/0"],
            ["movie/01"],
            ["tv/１"],
            ["movie/1/2"],
            ["movie/1", "movie/1"],
            ["tv/2", "movie/1"],
        ):
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                policy_rules.validate(rules(scope=scope))

    def test_scope_and_template_defaults_remain_local_to_verified_work(self):
        self.assertFalse(policy_rules.applies(None, "tv/901"))
        self.assertEqual(policy_rules.naming_for("kodi-v1", None, "tv/901"), "kodi-v1")
        self.assertTrue(policy_rules.applies(rules(), "tv/901"))
        for key in (None, "*", "", "movie/0", "tv/901/1"):
            self.assertFalse(policy_rules.applies(rules(), key))
        for template in ("inherit", "default", *TAGS):
            candidate = rules(template=template, scope=["movie/902", "tv/901"])
            policy_rules.validate(candidate)
            expected = {"inherit": "kodi-v1", "default": ""}.get(template, template)
            for key in ("movie/902", "tv/901"):
                self.assertTrue(policy_rules.applies(candidate, key))
                self.assertEqual(policy_rules.naming_for("kodi-v1", candidate, key), expected)
            for key in ("movie/901", "tv/902", "movie/9021"):
                self.assertFalse(policy_rules.applies(candidate, key))
                self.assertEqual(policy_rules.naming_for("kodi-v1", candidate, key), "kodi-v1")


class PolicyRankingTests(unittest.TestCase):
    def setUp(self):
        self.rows = {"large": {"size": 900}, "small": {"size": 300}}
        self.small = probe(1280, codec="h264", bit_depth=8, audio=audio("chi"))
        self.large = probe(3840, audio=audio("eng"))
        self.probes = {"large": self.large, "small": self.small}

    def choose(self, preference, **updates):
        args = dict(
            probes=self.probes, signals={}, rows=self.rows, incumbents=(), rules=rules(preference)
        )
        args.update(updates)
        return quality.choose(tuple(args["probes"]), **args)

    def test_legacy_choice_is_identical_and_original_does_not_trust_filenames(self):
        old = quality.Choice("large", "实测画面像素优先")
        self.assertEqual(quality.choose(tuple(self.probes), (), self.probes, {}), old)
        self.assertEqual(self.choose("picture", rules=None), old)
        self.assertEqual(self.choose("picture").winner, "large")
        probes = {"large": self.large, "BDMV/Original.REMUX.原盘.mkv": self.small}
        result = self.choose("original", probes=probes)
        self.assertEqual(result.winner, "large")
        for term in ("原盘", "回退", "实测画面像素"):
            self.assertIn(term, result.reason)

    def test_alternatives_cannot_turn_a_refused_group_into_a_selection(self):
        for preference in ("picture", "original", "space", "language", "compatibility"):
            for small, signals in (
                (dict(self.small, audio=[]), {}),
                (dict(self.small, seconds=700), {}),
                (self.small, {"large": SimpleNamespace(stream={"codec": "h264"})}),
                (dict(self.large, codec="h264", audio=audio("zho")), {}),
                (dict(self.large, audio=audio("zho")), {}),
            ):
                probes = {"large": self.large, "small": small}
                with self.subTest(preference=preference, small=small, signals=signals):
                    old = quality.choose(tuple(probes), (), probes, signals)
                    self.assertIsNone(old.winner)
                    self.assertEqual(self.choose(preference, probes=probes, signals=signals), old)
            missing = dict(self.large, bitrate=0)
            self.assertIsNone(self.choose(preference, probes=dict(large=missing, small=missing)).winner)

    def test_duration_exception_requires_the_same_three_windows_and_keeps_the_reason(self):
        self.large.update(seconds=3000)
        self.small.update(seconds=3060)
        check = dict(shorter="large", longer="small", offsets=[60] * 3, correlations=[0.9] * 3)
        self.assertIsNone(self.choose("space", alignments=[dict(check, offsets=[60])]).winner)
        choice = self.choose("space", alignments=[check])
        self.assertEqual(choice.winner, "small")
        self.assertIn("三段音频偏移一致", choice.reason)

    def test_language_order_uses_main_audio_only(self):
        self.large["subtitles"] = ["zho"]
        selected = self.choose("language")
        self.assertEqual(selected.winner, "small")
        self.assertIn("zho", selected.reason)
        self.assertEqual(
            self.choose("language", rules=rules("language", languages=["eng", "zho"])).winner, "large"
        )
        self.small["audio"] = audio("en", "zh", "und")
        self.assertEqual(self.choose("language").winner, "small")
        self.small["audio"] = audio("fr")
        self.large["audio"] = audio("jpn")
        self.assertIn("回退", self.choose("language").reason)
        stream = dict(codec_type="audio", codec_name="aac", channels=2)
        self.large["audio"] = clean_quality(
            dict(
                format={"duration": "2700"},
                streams=[
                    dict(codec_type="video", codec_name="hevc", width=3840, height=2160),
                    dict(stream, tags={"language": "zho"}, disposition={"comment": 1}),
                    dict(stream, tags={"language": "fra"}),
                ],
            )
        )["audio"]
        self.small["audio"] = audio("en")
        self.assertEqual(self.choose("language").winner, "small")

    def test_unknown_language_must_not_be_ranked_as_absent(self):
        for label in ("und", "mul", "xxx", "isl"):
            self.large["audio"] = audio(label, "en")
            with self.subTest(label=label):
                choice = self.choose("language")
                self.assertEqual(choice.winner, "large")
                self.assertIn("回退", choice.reason)

    def test_space_uses_only_positive_snapshot_sizes(self):
        choice = self.choose("space")
        self.assertEqual(choice.winner, "small")
        self.assertIn("300", choice.reason)
        for rows in [None, {}, *(dict(self.rows, large={"size": n}) for n in (0, -1, "30", True, 300))]:
            with self.subTest(rows=rows):
                choice = self.choose("space", rows=rows)
                self.assertEqual(choice.winner, "large")
                self.assertIn("回退", choice.reason)

    def test_compatibility_requires_every_property_of_the_profile(self):
        self.small.update(width=1920, height=1080)
        self.small["audio"].insert(0, dict(codec="ac3", channels=6, language="eng"))
        self.assertEqual(self.choose("compatibility").winner, "small")
        for change in (
            dict(codec="hevc"),
            dict(height=1081),
            dict(width=1921),
            dict(hdr="PQ"),
            dict(bit_depth=10),
            dict(audio=[dict(codec="aac", channels=6, language="eng")]),
            dict(audio=[dict(codec="ac3", channels=2, language="eng")]),
        ):
            with self.subTest(change=change):
                probes = dict(self.probes, small=dict(self.small, **change))
                choice = self.choose("compatibility", probes=probes)
                self.assertEqual(choice.winner, "large")
                self.assertIn("回退", choice.reason)

    def test_unknown_compatibility_is_not_a_negative_vote(self):
        for unknown in (dict(hdr=""), dict(bit_depth=0), dict(bit_depth="8")):
            self.probes["large"] = probe(1920, codec="h264", bit_depth=8)
            self.probes["large"].update(unknown)
            choice = self.choose("compatibility")
            self.assertEqual(choice.winner, "large")
            self.assertIn("回退", choice.reason)

    def test_picture_breaks_partial_preference_ties_only_when_still_comparable(self):
        middle = probe(1920, codec="h264", bit_depth=8, audio=audio("zho"))
        self.probes["middle"] = middle
        self.rows["middle"] = dict(size=300)
        for preference in ("language", "space", "compatibility"):
            for order in permutations(self.probes):
                with self.subTest(preference=preference, order=order):
                    choice = self.choose(preference, probes={p: self.probes[p] for p in order})
                    self.assertEqual(choice.winner, "middle")
                    self.assertIn("实测画面像素", choice.reason)
        self.probes["middle"] = dict(self.small, codec="hevc")
        self.assertIsNone(self.choose("space").winner)

    def test_full_ties_retain_the_incumbent_or_the_legacy_stable_path(self):
        self.probes["large"] = self.small
        self.rows["large"] = self.rows["small"]
        for preference in ("picture", "original", "language", "space", "compatibility"):
            with self.subTest(preference=preference):
                choice = self.choose(preference, incumbents=("small",))
                self.assertEqual(choice.winner, "small")
                self.assertIn("保留已归档路径", choice.reason)
                self.assertEqual(self.choose(preference).winner, "large")
