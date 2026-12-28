"""Synthetic releases exercise subtitle ownership independently of content probes."""

import unittest
from copy import deepcopy
from pathlib import PurePosixPath

from reelnester import companions
from reelnester.catalog import Catalog
from reelnester.planner import _attachments, plan_library
from reelnester.projection import project
from reelnester.signals import extract
from reelnester.tree import digest
from tests.test_companions import video
from tests.test_planner import episode, snapshot
from tests.test_selection import probe

ROOT = "_Incoming/A"
STEM = "Aurora.S01E02"
BASE = f"{ROOT}/{STEM}"
VIDEO = BASE + ".mkv"
DEST = "TV Shows/Aurora (2020)/Season 01/Aurora (2020) - S01E02"
PAIR = (BASE + ".zh.IDX", BASE + ".zh.sub")


def plan(index, **options):
    signals = extract(index["rows"], {})
    return plan_library(index, signals, {p: episode() for p in signals}, Catalog(), **options)[0]


def checks(path, owner=VIDEO, block=True, reason="字幕时间轴漂移"):
    return dict(schema=1, external={path: dict(owner=owner, block=block, reason=reason)}, videos={})


class SubtitlePaths(unittest.TestCase):
    def test_lone_index_or_payload_stays_for_review(self):
        for path in PAIR:
            with self.subTest(path=path):
                entries = plan(snapshot(VIDEO, path))["entries"]
                self.assertEqual(entries[VIDEO]["status"], "move")
                self.assertEqual((entries[path]["status"], entries[path]["target"]), ("review", path))
                self.assertNotIn("related", entries[path])

    def test_a_conflict_at_either_destination_withholds_the_whole_pair(self):
        for occupied in (DEST + ".zh.idx", DEST + ".zh.SUB"):
            with self.subTest(occupied=occupied):
                index = snapshot(VIDEO, *PAIR, existing=[occupied])
                entries = plan(index)["entries"]
                for path in PAIR:
                    self.assertEqual(
                        (entries[path]["status"], entries[path]["target"]), ("review", path)
                    )
                    self.assertNotIn("related", entries[path])

    def test_partial_or_empty_pair_is_not_complete_even_without_content_checks(self):
        for path in PAIR:
            for marker in ("", ".partial", ".aria2"):
                with self.subTest(path=path, marker=marker):
                    if marker:
                        index = snapshot(VIDEO, *PAIR, path[:-4] + path[-4:].swapcase() + marker)
                    else:
                        index = snapshot(VIDEO, *PAIR)
                        index["rows"][path]["size"] = 0
                    sources = companions.subtitle_sources(index["rows"])
                    entries = plan(index)["entries"]
                    for p in PAIR:
                        self.assertFalse(sources[p]["pair"])
                        self.assertEqual((entries[p]["status"], entries[p]["target"]), ("review", p))

    def test_archived_video_cannot_lose_the_pair_download_marker_in_projection(self):
        pair = [DEST + "-zh" + suffix for suffix in (".idx", ".sub")]
        marker = pair[1] + ".partial"
        index = snapshot(*pair, marker, existing=[DEST + ".mkv"])
        result = plan(index)
        self.assertFalse(plan(project(index, result))["stats"]["proposed_moves"])
        for path in (*pair, marker):
            self.assertEqual(result["entries"][path]["target"], path)
            self.assertEqual(result["entries"][path]["status"], "review")

    def test_generic_episode_stem_does_not_claim_subtitles_between_two_editions(self):
        plain = BASE + ".en.srt"
        extended = BASE + ".Extended"
        explicit = extended + ".en.srt"
        rows = snapshot(VIDEO, plain, extended + ".mkv", explicit)["rows"]
        entries = {VIDEO: video(DEST), extended + ".mkv": video(DEST + " [Extended]")}
        proposals = companions.propose(rows, entries)
        self.assertNotIn(plain, proposals)
        self.assertEqual(proposals[explicit]["related"], extended + ".mkv")

    def test_edition_comparison_handles_year_and_missing_title_or_season(self):
        plain = BASE + ".en.srt"
        for sibling in (
            "Aurora.2020.S01E02.1080p",
            "Aurora (2020) - S01E02 [1080p]",
            "Aurora.E02.1080p",
            "S01E02.1080p",
            "02.1080p",
        ):
            with self.subTest(sibling=sibling):
                other = f"{ROOT}/{sibling}.mkv"
                index = snapshot(VIDEO, plain, other)
                self.assertFalse(companions.subtitle_sources(index["rows"])[plain]["owner"])
                self.assertEqual(plan(index)["entries"][plain]["status"], "review")
        for sibling in ("Other.S01E02", "Aurora.S02E02", "Aurora.S01E03"):
            with self.subTest(sibling=sibling):
                index = snapshot(VIDEO, plain, f"{ROOT}/{sibling}.mkv")
                self.assertEqual(companions.subtitle_sources(index["rows"])[plain]["owner"], VIDEO)

    def test_resolved_episode_beats_spelling_and_release_numbering(self):
        for first, second in (
            (STEM, "极光.ABS0007.1080p"),
            ("Aurora.ABS0007", "Aurora.S01E02.1080p"),
            ("Aurora.S01E07.DVD.Order", "Aurora.S01E02.1080p"),
        ):
            with self.subTest(first=first):
                owner, other = (f"{ROOT}/{stem}.mkv" for stem in (first, second))
                sub = f"{ROOT}/{first}.en.srt"
                index = snapshot(owner, other, sub)
                self.assertEqual(plan(index)["entries"][sub]["status"], "review")
                decisions = {owner: episode(), other: episode()}
                sources = companions.subtitle_sources(index["rows"], decisions=decisions)
                self.assertFalse(sources[sub]["owner"])
        sub, other = BASE + ".en.srt", ROOT + "/S01E02.1080p.mkv"
        rows = snapshot(VIDEO, sub, other)["rows"]
        decisions = {VIDEO: episode(), other: episode(ident=2, title="Other")}
        self.assertEqual(companions.subtitle_sources(rows, decisions=decisions)[sub]["owner"], VIDEO)

    def test_episode_titles_do_not_identify_an_edition(self):
        for title in ("Crossing", "渡口", "The.Crossing", "The Crossing.zh-Hans"):
            with self.subTest(title=title):
                stem = BASE + "." + title
                owner, other = stem + ".mkv", stem + ".1080p.mkv"
                plain, explicit = stem + ".en.srt", stem + ".1080p.en.srt"
                rows = snapshot(owner, other, plain, explicit)["rows"]
                decision = episode()
                english = "The Crossing" if title.startswith("The") else "Crossing"
                decision.media.update(episode_name="渡口", episode_en=english)
                sources = companions.subtitle_sources(rows, decisions={owner: decision, other: decision})
                self.assertFalse(sources[plain]["owner"])
                self.assertEqual(sources[explicit]["owner"], other)

    def test_title_words_are_not_language_tags(self):
        for title, suffix, languages in (
            ("It", ".eng", {"en"}),
            ("Us", "", set()),
            ("It&Us", "", set()),
        ):
            with self.subTest(title=title):
                stem = f"{BASE}.{title}"
                owner, sub = stem + ".mkv", stem + suffix + ".srt"
                index = snapshot(owner, sub)
                decision = episode()
                decision.media.update(episode_en=title)
                decisions = {owner: decision}
                source = companions.subtitle_sources(index["rows"], decisions=decisions)[sub]
                self.assertEqual(source["owner"], owner)
                self.assertEqual(source["suffix"], suffix)
                self.assertEqual(
                    companions.languages(companions.subtitle_tags(sub, source["suffix"])), languages
                )
                result, _ = plan_library(index, extract(index["rows"], {}), decisions, Catalog())
                self.assertEqual(result["entries"][sub]["target"], DEST + suffix + ".srt")

    def test_shared_role_and_script_suffixes_survive_a_renamed_video(self):
        for labels in (
            ".zh-Hans.en.forced.SDH",
            ".eng.forced",
            ".en.sdh",
            ".forced",
            ".zh-Hant",
            ".简体中文",
        ):
            with self.subTest(labels=labels):
                stem = BASE + labels
                index = snapshot(stem + ".mkv", stem + ".srt")
                self.assertEqual(plan(index)["entries"][stem + ".srt"]["target"], DEST + labels + ".srt")
        title = "It"
        stem = BASE + "." + title + ".eng.forced"
        video, sub = stem + ".mkv", stem + ".srt"
        index = snapshot(video, sub)
        decision = episode()
        decision.media.update(episode_name=title)
        source = companions.subtitle_sources(index["rows"], decisions={video: decision})[sub]
        self.assertEqual(source["suffix"], ".eng.forced")

    def test_roles_can_extend_labels_already_shared_with_the_owner(self):
        for title, common, tail in (
            ("Crossing", ".eng", ".forced"),
            ("Crossing", ".zh-Hans.en", ".forced.SDH"),
            ("It", ".eng.forced", ".SDH"),
            ("Us", "", ".forced"),
            ("Crossing", ".forced", ".eng"),
            ("Crossing", ".SDH", ".en"),
        ):
            with self.subTest(title=title, common=common):
                stem = f"{BASE}.{title}{common}"
                video, sub = stem + ".mkv", stem + tail + ".srt"
                index = snapshot(video, sub)
                decision = episode()
                decision.media.update(episode_name=title)
                decisions = {video: decision}
                source = companions.subtitle_sources(index["rows"], decisions=decisions)[sub]
                self.assertEqual(source["suffix"], common + tail)
                result, _ = plan_library(index, extract(index["rows"], {}), decisions, Catalog())
                self.assertEqual(result["entries"][sub]["target"], DEST + common + tail + ".srt")

    def test_compact_bilingual_labels_are_not_a_single_language_guess(self):
        for label in ("chseng", "chteng", "chsengyy", "chs&eng", "中英"):
            with self.subTest(label=label):
                stem = BASE + "." + label
                video, sub = stem + ".mkv", stem + ".forced.srt"
                index = snapshot(video, sub)
                source = companions.subtitle_sources(index["rows"])[sub]
                self.assertEqual(companions.languages(source["suffix"]), {"zh", "en"})
                self.assertEqual(
                    plan(index)["entries"][sub]["target"], DEST + "." + label + ".forced.srt"
                )

    def test_unknown_shared_word_is_not_track_language_evidence(self):
        for title in ("It", "Us", "French"):
            with self.subTest(title=title):
                stem = DEST + "." + title
                names = [stem + sep + "eng.srt" for sep in "._-"]
                index = snapshot(stem + ".srt", *names, existing=[stem + ".mkv"])
                decision = episode()
                other = episode()
                other.media.update(episode_name="Crossing")
                for decisions in (None, {stem + ".mkv": decision}, {stem + ".mkv": other}):
                    sources = companions.subtitle_sources(index["rows"], decisions=decisions)
                    self.assertEqual(sources[stem + ".srt"]["suffix"], "")
                    for p in names:
                        self.assertEqual(sources[p]["suffix"], ".eng")

    def test_archived_episode_title_cannot_distinguish_two_existing_editions(self):
        for label in ("1080p", "Extended"):
            with self.subTest(label=label):
                plain = DEST + " - Crossing"
                edition = f"{plain} [{label}]"
                sub, specific = plain + "-en.srt", edition + "-en.srt"
                index = snapshot(sub, specific, existing=[plain + ".mkv", edition + ".mkv"])
                self.assertFalse(extract(index["rows"], {}))
                sources = companions.subtitle_sources(index["rows"])
                self.assertFalse(sources[sub]["owner"])
                self.assertEqual(sources[specific]["owner"], edition + ".mkv")
                entries = plan(index)["entries"]
                self.assertEqual(entries[sub]["status"], "review")
                self.assertNotIn("related", entries[sub])
                self.assertEqual(entries[specific]["related"], edition + ".mkv")

    def test_shared_technical_words_are_not_a_distinguishing_version(self):
        for title in ("The Web", "Korean", "In the Web", "1080p"):
            with self.subTest(title=title):
                stem = DEST + " - " + title
                other = stem + " [Extended]"
                plain, specific = stem + ".eng.srt", other + ".eng.srt"
                index = snapshot(plain, specific, existing=[stem + ".mkv", other + ".mkv"])
                sources = companions.subtitle_sources(index["rows"])
                self.assertEqual(sources[plain]["owner"], "")
                self.assertEqual(sources[specific]["owner"], other + ".mkv")

    def test_candidates_preserve_language_script_accessibility_and_nested_paths(self):
        folder = ROOT + "/Subs/English/SDH/"
        first = folder + STEM + ".srt"
        second = f"{ROOT}/Subtitles/zh-Hans/{STEM}.zh-Hans&en.forced.CC.ass"
        index = snapshot(VIDEO, first, second)
        original = deepcopy(index)
        sources = companions.subtitle_sources(index["rows"])
        self.assertEqual(companions.subtitle_folder(PurePosixPath(first)), ROOT)
        self.assertEqual(companions.release_folder(first), ROOT)
        self.assertEqual(companions.subtitle_tags(first, sources[first]["suffix"]), "English.SDH")
        self.assertEqual(companions.languages("English.SDH"), {"en"})
        self.assertEqual(companions.languages("zh-Hant.jpn.CC.简体&英文"), {"zh", "ja", "en"})
        self.assertEqual(sources[second]["suffix"], ".zh-Hans&en.forced.CC")
        result = plan(index)
        for path in (first, second):
            self.assertEqual(sources[path]["owner"], VIDEO)
            target = path.replace(ROOT, DEST.rsplit("/", 1)[0]).replace(STEM, DEST.rsplit("/", 1)[1])
            self.assertEqual(result["entries"][path]["target"], target)
            self.assertEqual(result["entries"][path]["related"], VIDEO)
        self.assertEqual(index, original)
        self.assertEqual(plan(project(index, result))["stats"]["proposed_moves"], 0)

    def test_inconsistent_labels_or_unrecognized_folders_do_not_bind(self):
        for branch, suffix in (
            ("Sub/English", ".ja"),
            ("Subs/简体中文", ".zh-Hant"),
            ("Subs/zh-Hant", ".chs"),
            ("Subs/English/中文", ""),
            ("Subs/Other Edition", ".en"),
        ):
            path = f"{ROOT}/{branch}/{STEM}{suffix}.srt"
            with self.subTest(path=path):
                index = snapshot(VIDEO, path)
                self.assertFalse(companions.subtitle_sources(index["rows"])[path]["owner"])
                self.assertEqual(plan(index)["entries"][path]["status"], "review")

    def test_candidates_are_scope_bound_complete_and_order_independent(self):
        other = VIDEO.replace("/A/", "/B/")
        sub = BASE + ".en.srt"
        second = sub.replace("/A/", "/B/")
        orphan = "_Incoming/C/" + STEM + ".en.srt"
        hidden, ignored = ROOT + "/.hidden.srt", ROOT + "/ignored.srt"
        rows = snapshot(VIDEO, other, sub, second, orphan, hidden, ignored, *PAIR)["rows"]
        rows[ignored]["change"] = "system"
        sources = companions.subtitle_sources(rows)
        self.assertEqual(sources, companions.subtitle_sources(dict(reversed(list(rows.items())))))
        self.assertEqual(set(sources), {sub, second, orphan, *PAIR})
        self.assertEqual((sources[sub]["owner"], sources[second]["owner"]), (VIDEO, other))
        self.assertFalse(sources[orphan]["owner"])
        self.assertEqual(sources[PAIR[0]]["pair"], PAIR[1])
        self.assertEqual(sources[PAIR[1]]["pair"], PAIR[0])
        self.assertNotIn(sub, companions.subtitle_sources(rows, excluded={sub}))
        self.assertFalse(companions.subtitle_sources(rows, excluded={VIDEO})[sub]["owner"])

    def test_both_members_follow_their_own_secondary_copy_or_are_held_together(self):
        primary = VIDEO.replace("/A/", "/B/")
        index = snapshot(primary, VIDEO, *PAIR)
        quality = dict(policy="best-v1", probes={VIDEO: probe(1280), primary: probe(3840)})
        result = plan(index, quality=quality)
        entries = result["entries"]
        for path in PAIR:
            self.assertEqual(entries[path]["status"], "duplicate")
            self.assertEqual(entries[path]["related"], VIDEO)
            self.assertEqual(entries[path]["winner"], primary)
            self.assertEqual(entries[path]["target"], entries[VIDEO]["target"][:-4] + path[len(BASE) :])
        self.assertEqual(plan(project(index, result))["stats"]["proposed_moves"], 0)
        for bad in (checks(PAIR[0]), checks(PAIR[1], owner=primary, block=False, reason="候选变化")):
            result = plan(index, quality=quality, subtitles=bad)
            self.assertFalse(result["selections"])
            for path in PAIR:
                self.assertEqual(result["entries"][path]["status"], "review")
                self.assertEqual(result["entries"][path]["target"], path)
            self.assertFalse(plan(project(index, result))["stats"]["proposed_moves"])

    def test_final_parent_conflict_can_reject_one_endpoint_but_never_split_the_pair(self):
        rows = snapshot(VIDEO, *PAIR)["rows"]
        entries = {VIDEO: video(DEST)}
        proposals = {**entries, "other": dict(target=DEST + ".zh.IDX/other.mkv")}
        attachments, owners = _attachments(
            rows, entries, proposals, set(), companions.subtitle_sources(rows), {}
        )
        self.assertFalse(attachments)
        self.assertEqual(owners, {p: VIDEO for p in PAIR})

    def test_veto_only_withdraws_the_version_group_that_owns_the_subtitle(self):
        primary = VIDEO.replace("/A/", "/B/")
        next_primary, next_copy = (p.replace("E02", "E03") for p in (primary, VIDEO))
        sub = BASE + ".en.ass"
        index = snapshot(VIDEO, primary, next_primary, next_copy, sub)
        probes = {
            VIDEO: probe(1280),
            primary: probe(3840),
            next_primary: probe(3840),
            next_copy: probe(1280),
        }
        signals = extract(index["rows"], probes)
        decisions = {p: episode(n=sig.episode) for p, sig in signals.items()}
        result, _ = plan_library(
            index,
            signals,
            decisions,
            Catalog(),
            quality=dict(policy="best-v1", probes=probes),
            subtitles=checks(sub),
        )
        self.assertEqual(set(result["selections"]), {next_primary})
        self.assertEqual(result["entries"][next_copy]["winner"], next_primary)
        for path in (VIDEO, primary, sub):
            self.assertEqual(result["entries"][path]["status"], "review")

    def test_content_can_veto_but_not_invent_an_owner_and_is_frozen_in_the_plan_id(self):
        sub = BASE + ".en.ass"
        index = snapshot(VIDEO, sub)
        self.assertNotIn("subtitles", plan(index))
        for evidence in (checks(sub), checks(sub, owner="wrong", block=False, reason="其他版本")):
            before = deepcopy(evidence)
            result = plan(index, subtitles=evidence)
            entry = result["entries"][sub]
            self.assertEqual((entry["status"], entry["target"]), ("review", sub))
            self.assertIn(evidence["external"][sub]["reason"], entry["reason"])
            self.assertNotIn("related", entry)
            self.assertEqual(result["subtitles"], before)
            self.assertEqual(
                result["plan_id"], digest({k: v for k, v in result.items() if k != "plan_id"})
            )
            self.assertFalse(plan(project(index, result), subtitles=evidence)["stats"]["proposed_moves"])
        result = plan(index, subtitles=checks(sub, block=False, reason="时间轴核验通过"))
        self.assertEqual(result["entries"][sub]["related"], VIDEO)

    def test_checked_partial_stays_with_its_nested_subtitle_without_selecting_a_version(self):
        sub = f"{ROOT}/Subs/English/{STEM}.forced.srt"
        marker = VIDEO + ".aria2"
        index = snapshot(VIDEO, marker, sub)
        self.assertEqual(plan(index)["entries"][VIDEO]["status"], "move")
        result = plan(index, subtitles=dict(schema=1, external={}, videos={}))
        for path in (VIDEO, marker, sub):
            entry = result["entries"][path]
            self.assertEqual((entry["status"], entry["target"]), ("review", path))
            self.assertIn("未完成", entry["reason"])

    def test_held_subtitle_does_not_move_again_after_its_owner_has_left(self):
        sub = BASE + ".en.srt"
        index = snapshot(VIDEO, sub)
        after = project(index, plan(index, subtitles=checks(sub)))
        self.assertEqual(after["rows"][sub]["change"], "pending")
        unbound = checks(sub, owner="", reason="字幕缺少唯一归属")
        unbound["external"][sub]["status"] = "unbound"
        for evidence in (unbound, None):
            with self.subTest(evidence=evidence):
                rerun = plan(after, subtitles=evidence)
                self.assertEqual(rerun["entries"][sub]["status"], "review")
                self.assertEqual(rerun["stats"]["proposed_moves"], 0)
                incoming = plan(snapshot(sub), subtitles=evidence)
                self.assertTrue(incoming["entries"][sub]["target"].startswith("_Review/"))
