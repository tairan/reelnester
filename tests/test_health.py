"""Verify snapshot attribution, positive repair evidence and the health publication boundary."""

import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import cli, filematch, health, pipeline
from reelnester.config import Settings
from reelnester.io import read, write
from reelnester.providers import cache_name
from tests import audit_acceptance as fixtures

FILM = f"{fixtures.MINT}/Mint Field (2020).mkv"
EP = fixtures.GOOD
SECOND = EP.replace("E01", "E02")
CUT = FILM[:-4] + " [Extended].mkv"


def codes(report, key):
    return [i["code"] for i in report["trend"][key]]


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.base)))
        self.root = self.base / "library"
        self.state = self.base / "state"
        self.settings = Settings(root=str(self.root), state=self.state)
        self.out = self.state / "health"
        self.root.mkdir()
        fixtures._seed(self.state / "cache")
        self.enterContext(patch("reelnester.providers.Store._json", side_effect=AssertionError))
        self.enterContext(patch("reelnester.providers.Store._credential", side_effect=AssertionError))
        self.bad = set()
        self.sizes = {}
        self.seconds = {}
        self.enterContext(patch("reelnester.audit_media._read", side_effect=self.observe))

    def observe(self, path):
        rel = path.relative_to(self.root).as_posix()
        if rel in self.bad:
            return {}, ("unreadable", "cannot read")
        width, height = self.sizes.get(rel, (854, 480))
        return dict(width=width, height=height, seconds=self.seconds.get(rel, 60)), None

    def add(self, p, value=b"content", *, link=None):
        path = self.root / p
        path.parent.mkdir(parents=True, exist_ok=True)
        if link:
            path.hardlink_to(self.root / link)
        else:
            path.write_bytes(value)
        return path

    def scan(self, **options):
        options.setdefault("as_of", fixtures.AS_OF.isoformat())
        result = health.command(self.settings, **options)
        self.assertTrue(result["ok"])
        self.assertEqual((self.state / result["page"]).stat().st_mode & 0o777, 0o600)
        return read(self.state / result["report"])

    def test_recurring_quick_checks_do_not_clear_or_recommend_a_known_bad_frame(self):
        self.add(FILM)
        with patch("reelnester.audit_media._decode", return_value=("decode_error", "frame")):
            broken = self.scan(deep=[FILM])
        self.assertFalse(broken["upgrades"])
        for _ in range(2):
            report = self.scan()
            self.assertEqual(codes(report, "unverified"), ["decode_error"])
            self.assertFalse(report["findings"])
            self.assertFalse(report["upgrades"])
            self.assertTrue(report["partial"])
            self.assertIn("重新解码", report["assessment"]["not_measured"][0]["reason"])
        with patch("reelnester.audit_media._decode", return_value=None):
            repaired = self.scan(deep=[FILM])
        self.assertEqual(codes(repaired, "fixed"), ["decode_error"])
        self.assertEqual([u["path"] for u in repaired["upgrades"]], [FILM])
        self.assertFalse(self.scan()["trend"]["fixed"])

    def test_the_last_duplicate_must_be_present_and_readable(self):
        self.add(FILM)
        copy = self.add("_Review/Duplicates/copy.mkv")
        self.scan(hash_duplicates=True)
        copy.unlink()
        self.bad.add(FILM)
        report = self.scan(hash_duplicates=True)
        self.assertIn("duplicate", codes(report, "unverified"))
        self.assertNotIn("duplicate", codes(report, "fixed"))
        self.assertIn("unreadable", codes(report, "new"))
        self.assertIsNone(report["trend"]["released_bytes"])

    def test_replacement_cannot_repair_an_unchecked_quarantined_original(self):
        path = self.add(FILM)
        with patch("reelnester.audit_media._decode", return_value=("decode_error", "bad")):
            self.scan(deep=[FILM])
        moved = "_Review/Duplicates/old.mkv"
        (self.root / moved).parent.mkdir(parents=True)
        path.rename(self.root / moved)
        self.add(FILM, b"independent")
        with patch("reelnester.audit_media._decode", return_value=None):
            for _ in range(2):
                report = self.scan(deep=[FILM])
                self.assertNotIn("decode_error", codes(report, "fixed"))
                self.assertEqual([i["path"] for i in report["trend"]["unverified"]], [moved])
                self.assertEqual([i["path"] for i in report["upgrades"]], [FILM])

    def test_retained_hard_link_conflict_survives_replacement_of_the_first_path(self):
        first = self.add(EP)
        self.add(SECOND, link=EP)
        self.add(EP.replace("E01", "E03"), link=EP)
        self.scan()
        first.unlink()
        self.add(EP, b"replacement")
        report = self.scan()
        self.assertIn("identity_conflict", codes(report, "persistent"))
        self.assertNotIn("identity_conflict", codes(report, "fixed"))

    def test_lost_runtime_cannot_prove_a_still_truncated_episode_or_duplicate_is_healthy(self):
        self.add(EP, b"first")
        self.scan(hash_duplicates=True)
        self.add(SECOND)
        copy = self.add("_Review/Duplicates/copy.mkv")
        self.seconds[SECOND] = 12
        self.scan(hash_duplicates=True)
        copy.unlink()
        table = self.state / "cache" / cache_name(("season", 701, 1))
        data = read(table)
        data["value"][1]["runtime"] = 0
        write(table, data)
        lost = self.scan(hash_duplicates=True)
        self.assertCountEqual(
            codes(lost, "unverified"), ["missing_episode", "duplicate", "suspected_truncation"]
        )
        with patch("reelnester.audit_media._decode", return_value=None):
            decoded = self.scan(deep=[SECOND])
        self.assertCountEqual(codes(decoded, "unverified"), ["missing_episode", "suspected_truncation"])
        self.add(SECOND[:-4] + ".mp4", b"intact")
        separate = self.scan()
        self.assertEqual(codes(separate, "fixed"), ["missing_episode"])
        self.assertEqual(codes(separate, "unverified"), ["suspected_truncation"])
        fixtures._seed(self.state / "cache")
        self.seconds.clear()
        self.assertEqual(codes(self.scan(), "fixed"), ["suspected_truncation"])

    def test_persistent_header_alert_must_retain_a_previous_failed_decode(self):
        self.add(EP)
        self.scan()
        self.add(SECOND)
        self.seconds[SECOND] = 12
        with patch("reelnester.audit_media._decode", return_value=("suspected_truncation", "bad")):
            self.scan(deep=[SECOND])
        for _ in range(2):
            self.assertIn("suspected_truncation", codes(self.scan(), "persistent"))
        self.seconds.clear()
        self.add(SECOND, b"replacement")
        report = self.scan()
        self.assertCountEqual(codes(report, "unverified"), ["suspected_truncation", "missing_episode"])
        self.assertNotIn(SECOND, [p["path"] for p in report["upgrades"]])
        with patch("reelnester.audit_media._decode", return_value=None):
            decoded = self.scan(deep=[SECOND])
        self.assertCountEqual(codes(decoded, "fixed"), ["suspected_truncation", "missing_episode"])

    def test_all_regular_files_count_once_but_only_eligible_archive_videos_count_as_features(self):
        for p in [
            FILM,
            EP,
            SECOND,
            FILM[:-4] + "-trailer.mkv",
            fixtures.MINT + "/Extras/t.mkv",
            fixtures.MINT + "/folder.jpg",
            "_Review/NeedsIdentification-2/pending.mkv",
        ]:
            self.add(p)
        self.add("_Review/Duplicates/alias.mkv", link=FILM)
        self.add("_Review/Duplicates/copy.mkv")
        self.add("_Incoming/new.mkv")
        self.add("Books/ignored.pdf")
        self.add("Movies/Hidden/.secret.mkv")
        self.add("_Review/UserVault/movie.nfo")
        self.add("Movies/.cache/secret.nfo")
        self.add("Movies/@eaDir/ok")
        (self.root / fixtures.MINT / "link.mkv").symlink_to(self.root / FILM)
        with patch("reelnester.filematch.measure", side_effect=AssertionError):
            report = self.scan()
        self.assertEqual(report["summary"]["works"], 2)
        self.assertEqual(report["summary"]["episodes"], 2)
        self.assertEqual(report["summary"]["videos"], 3)
        self.assertEqual(report["summary"]["files"], 8)
        self.assertEqual(report["summary"]["paths"], 9)
        self.assertIsNone(report["summary"]["review_groups"])
        self.assertIsNone(report["summary"]["duplicates"])
        self.assertIsNone(report["storage"]["summary"]["theoretical_bytes"])
        self.assertIn("special_file", [i["code"] for i in report["findings"]])
        self.assertFalse(list(self.out.rglob("redacted.json")))
        self.assertFalse((self.state / "catalog.sqlite").exists())
        self.assertFalse((self.state / "audit").exists())

    def test_distinct_episode_labels_on_one_file_are_a_conflict_not_two_slots(self):
        self.add(EP)
        self.add(SECOND, link=EP)
        report = self.scan(hash_duplicates=True)
        summary = report["summary"]
        self.assertEqual(
            (summary["works"], summary["episodes"], summary["files"], summary["paths"]), (0, 0, 1, 2)
        )
        self.assertEqual(summary["unresolved"], 2)
        self.assertEqual(summary["duplicates"], 0)
        self.assertIn("identity_conflict", [item["code"] for item in report["findings"]])
        self.assertFalse(report["upgrades"])

    def test_numbered_episode_without_a_verified_episode_table_does_not_fill_a_confirmed_slot(self):
        self.add(EP)
        old = self.scan()
        self.assertEqual(len(old["episodes"]), 1)
        table = self.state / "cache" / cache_name(("season", 701, 1))
        table.unlink()
        current = self.scan()
        self.assertEqual(current["summary"]["episodes"], 0)
        self.assertEqual(current["summary"]["unresolved"], 1)
        self.assertEqual(codes(current, "unverified").count("missing_episode"), 2)
        self.assertFalse(codes(current, "fixed"))

    def test_air_date_passing_is_first_observation_not_new_loss(self):
        self.add(EP)
        self.scan()
        report = self.scan(as_of="2099-12-31")
        self.assertNotIn("missing_episode", codes(report, "new"))
        self.assertIn("missing_episode", codes(report, "first_seen"))
        self.assertNotIn("unreleased", codes(report, "fixed"))

    def test_target_tier_uses_best_measured_version_per_cut_including_cropped_video(self):
        self.add(FILM)
        self.add(CUT)
        crop = FILM[:-4] + " [1080p].mkv"
        self.add(crop)
        self.sizes[crop] = (1920, 800)
        report = self.scan()
        self.assertEqual(report["summary"]["works"], 1)
        self.assertEqual([u["path"] for u in report["upgrades"]], [CUT])
        self.assertEqual(report["upgrades"][0]["edition"], "extended")
        report = self.scan(target_height=2160)
        self.assertCountEqual([u["path"] for u in report["upgrades"]], [CUT, crop])
        self.assertIsNone(report["trend"]["delta"]["upgrades"])
        self.bad.add(crop)
        self.assertEqual([u["path"] for u in self.scan()["upgrades"]], [CUT])

    def test_complete_disc_is_one_work_and_no_fragment_is_an_upgrade(self):
        from tests.test_disc_workflow import BLURAY, movie

        for p in BLURAY:
            self.add(f"{fixtures.MINT}/{p}")
        self.add(f"{fixtures.MINT}/movie.nfo", movie("Mint Field", 702).encode())
        report = self.scan(hash_duplicates=True)
        self.assertEqual(report["summary"]["files"], len(BLURAY) + 1)
        self.assertEqual(report["summary"]["works"], 1)
        self.assertEqual(report["summary"]["videos"], 0)
        self.assertFalse(report["upgrades"])
        self.assertFalse(report["checks"])
        self.assertIn("原盘", report["assessment"]["not_measured"][0]["reason"])

    def test_only_complete_hash_coverage_with_a_remaining_copy_closes_a_duplicate(self):
        self.add(FILM)
        copy = self.add("_Review/Duplicates/copy.mkv")
        self.scan(hash_duplicates=True)
        self.assertIn("duplicate", codes(self.scan(), "unverified"))
        self.scan(hash_duplicates=True)
        copy.unlink()
        report = self.scan(hash_duplicates=True)
        self.assertEqual(codes(report, "fixed"), ["duplicate"])
        self.assertEqual(report["storage"]["summary"]["released_bytes"], 0)
        self.assertIsNone(report["trend"]["released_bytes"])
        self.assertEqual(report["trend"]["delta"]["files"], -1)

    def test_renames_persist_but_moving_out_of_scope_is_not_a_repair(self):
        first = self.add(FILM)
        self.add(EP)
        renamed = FILM[:-4] + ".mp4"
        self.bad.update((FILM, renamed))
        self.scan()
        new = first.rename(self.root / renamed)
        report = self.scan()
        self.assertIn("unreadable", codes(report, "persistent"))
        self.assertFalse(codes(report, "new"))
        self.assertFalse(codes(report, "fixed"))
        new.rename(self.base / "elsewhere")
        report = self.scan()
        self.assertIn("unreadable", codes(report, "unverified"))
        self.assertNotIn("unreadable", codes(report, "fixed"))
        self.assertNotIn("unreadable", codes(self.scan(), "unverified"))

    def test_stale_or_incomplete_active_review_is_unmeasured_and_never_republished(self):
        self.add(FILM)
        self.add("_Incoming/Unknown.mkv")
        pipeline.run("all", self.settings)
        report = self.scan()
        self.assertEqual(report["summary"]["review_groups"], 1)
        self.assertTrue(report["review"]["groups"][0]["members"][0]["reason"])
        plan = self.state / "plan.json"
        original = plan.read_bytes()
        self.add("_Incoming/Added.mkv")
        self.assertIsNone(self.scan()["summary"]["review_groups"])
        self.assertEqual(plan.read_bytes(), original)
        (self.root / "_Incoming/Added.mkv").unlink()
        self.assertEqual(self.scan()["summary"]["review_groups"], 1)
        write(self.state / "evidence.json", {})
        self.assertIsNone(self.scan()["summary"]["review_groups"])
        self.assertEqual(read(self.state / "evidence.json"), {})

    def test_failed_scans_never_advance_latest_or_publish_a_partial_snapshot(self):
        video = self.add(FILM)
        self.scan()
        before = {p: p.read_bytes() for p in self.out.rglob("*") if p.is_file()}
        renderer = health.health_report.render

        def change(report):
            video.write_bytes(b"changed")
            return renderer(report)

        with (
            patch.object(health.health_report, "render", side_effect=change),
            self.assertRaisesRegex(ValueError, "changed"),
        ):
            self.scan(redact=True)
        with (
            patch.object(health.index_walk, "check_mounts", side_effect=ValueError("mount")),
            self.assertRaisesRegex(ValueError, "mount"),
        ):
            self.scan()
        replacement = self.base / "new-library"
        replacement.mkdir()
        with self.assertRaisesRegex(ValueError, "source changed"):
            health.command(replace(self.settings, root=str(replacement)))
        video.unlink()
        with self.assertRaisesRegex(ValueError, "emptied"):
            self.scan()
        self.assertEqual({p: p.read_bytes() for p in self.out.rglob("*") if p.is_file()}, before)
        self.assertEqual(len(list(self.out.iterdir())), 2)

    def test_invalid_receipt_or_output_link_cannot_import_another_baseline(self):
        self.add(FILM)
        self.scan()
        pointer = self.out / "latest.json"
        snapshot = self.out / read(pointer)["id"] / "report.json"
        write(snapshot, {})
        with self.assertRaisesRegex(ValueError, "damaged"):
            self.scan()
        pointer.unlink()
        pointer.symlink_to(self.root / FILM)
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.scan()
        pointer.unlink()
        self.out.rename(self.base / "backup")
        self.out.symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, "symbolic"):
            self.scan()
        self.assertEqual((self.root / FILM).read_bytes(), b"content")

    def test_cli_rejects_wrong_scope_and_exports_only_fixed_numeric_fields(self):
        self.add(FILM)
        self.add("Movies/Private <name>/Secret & Title.mkv")
        options = ["health", "--state", str(self.state), "--root", str(self.root)]
        for tail in (["--deep", "../x"], ["--as-of", "2024-02-30"]):
            with redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main([*options, *tail]), 2)
        self.assertFalse(self.out.exists())
        with (
            patch("reelnester.inventory._remote", side_effect=AssertionError),
            self.assertRaisesRegex(ValueError, "mounted volume"),
        ):
            health.command(replace(self.settings, host="remote"))
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(
                cli.main([*options, "--redact", "--hash-duplicates", "--target-height", "720"]), 0
            )
        result = json.loads(stdout.getvalue())
        self.assertNotIn("Secret", stdout.getvalue())
        private = self.state / result["report"]
        public = read(self.state / result["redacted"])
        self.assertIn("Secret", private.read_text())
        self.assertNotIn("Secret", json.dumps(public))
        self.assertEqual(public["target_height"], 720)

        def numeric(obj):
            if isinstance(obj, dict):
                for value in obj.values():
                    numeric(value)
            else:
                self.assertIn(type(obj), (int, bool, type(None)))

        numeric(public)
        report = read(private)
        report["summary"]["Secret"] = "injected"
        report["trend"]["delta"]["private path"] = 321
        self.assertEqual(health._redacted(report), public)
        self.assertEqual(private.parent.stat().st_mode & 0o777, 0o700)

    def test_duplicate_resolution_cannot_assume_an_unrechecked_decode_failure_is_healthy(self):
        self.add(FILM)
        copy = self.add("_Review/Duplicates/copy.mkv")
        with patch("reelnester.audit_media._decode", return_value=("decode_error", "frame")):
            self.scan(deep=[FILM], hash_duplicates=True)
        copy.unlink()
        current = self.scan(hash_duplicates=True)
        self.assertCountEqual(codes(current, "unverified"), ["decode_error", "duplicate"])
        self.assertFalse(codes(current, "fixed"))

    def test_quarantine_only_duplicate_is_a_storage_check_not_a_playback_check(self):
        self.add("_Review/Duplicates/a.mkv")
        for same_size in (False, True):
            with self.subTest(rehashed=same_size):
                copy = self.add("_Review/Duplicates/b.mkv")
                if same_size:
                    self.add("_Review/Duplicates/c.mkv", b"another")
                before = self.scan(hash_duplicates=True)
                self.assertEqual(before["summary"]["duplicates"], 1)
                copy.unlink()
                current = self.scan(hash_duplicates=True)
                self.assertFalse(current["checks"])
                self.assertEqual(current["summary"]["duplicates"], 0)
                self.assertEqual(codes(current, "fixed"), ["duplicate"])
                self.assertIn("可播放性未测", current["trend"]["fixed"][0]["reason"])

    def test_quarantine_must_be_exclusive_and_both_hash_scans_complete(self):
        kept = self.add("_Review/Duplicates/a.mkv")
        copy = self.add("_Review/Duplicates/b.mkv")
        external = self.base / "outside"
        external.hardlink_to(kept)
        self.scan(hash_duplicates=True)
        copy.unlink()
        self.assertIn("duplicate", codes(self.scan(hash_duplicates=True), "unverified"))
        external.unlink()
        copy = self.add("_Review/Duplicates/b.mkv")
        self.add("_Review/Duplicates/c.mkv", b"another")
        original = filematch._digest

        def incomplete(path, key):
            return {"state": "unreadable"} if path.name == "c.mkv" else original(path, key)

        with patch.object(filematch, "_digest", side_effect=incomplete):
            partial = self.scan(hash_duplicates=True)
        self.assertEqual(partial["storage"]["summary"]["hash_status"], "incomplete")
        self.assertNotIn("duplicate", codes(partial, "new"))
        copy.unlink()
        self.assertIn("duplicate", codes(self.scan(hash_duplicates=True), "unverified"))

    def test_unchecked_quarantine_copy_cannot_stand_in_for_a_lost_archive_original(self):
        self.add(EP, b"independent")
        original = self.add(FILM)
        self.add("_Review/Duplicates/a.mkv")
        self.scan(hash_duplicates=True)
        original.unlink()
        current = self.scan(hash_duplicates=True)
        self.assertIn("duplicate", codes(current, "unverified"))
        self.assertNotIn("duplicate", codes(current, "fixed"))

    def test_only_an_archive_feature_can_supply_a_playable_survivor(self):
        self.add(EP, b"independent")
        kept = "_Review/Duplicates/kept.mkv"
        self.add(kept)
        for alias in [
            FILM[:-4] + "-trailer.mkv",
            FILM[:-4] + ".sample.mkv",
            FILM[:-4] + ".partial.mkv",
            f"{fixtures.MINT}/Extras/copy.mkv",
            FILM[:-4] + ".mp4",
        ]:
            with self.subTest(alias=alias):
                link = self.add(alias, link=kept)
                original = self.add(FILM)
                self.scan(hash_duplicates=True)
                original.unlink()
                report = self.scan(hash_duplicates=True)
                link.unlink()
                if alias.endswith(".mp4"):
                    self.assertIn("duplicate", codes(report, "fixed"))
                else:
                    self.assertIn("duplicate", codes(report, "unverified"))
                    self.assertNotIn("duplicate", codes(report, "fixed"))

    def test_resolution_reason_cites_the_actual_video_even_if_another_alias_sorts_first(self):
        self.add(EP, b"independent")
        for video in (FILM, "_Review/Duplicates/kept.mkv"):
            with self.subTest(video=video):
                original = self.add(video)
                alias = self.add(str(Path(video).with_name("A.gif")), link=video)
                copy = self.add("_Review/Duplicates/copy.mkv")
                self.scan(hash_duplicates=True)
                copy.unlink()
                current = self.scan(hash_duplicates=True)
                alias.unlink()
                original.unlink()
                duplicate = next(i for i in current["trend"]["fixed"] if i["code"] == "duplicate")
                self.assertIn(video, duplicate["reason"])
                self.assertNotIn("A.gif", duplicate["reason"])

    def test_quarantine_requires_complete_hash_coverage_and_an_unchanged_survivor(self):
        self.add(EP, b"independent")
        kept = self.add("_Review/Duplicates/a.mkv")
        for fail in ("skipped", "changed", "missing"):
            with self.subTest(fail=fail):
                copy = self.add("_Review/Duplicates/b.mkv", kept.read_bytes())
                self.scan(hash_duplicates=True)
                copy.unlink()
                if fail == "changed":
                    kept.write_bytes(b"modified")
                if fail == "missing":
                    kept.unlink()
                current = self.scan(hash_duplicates=fail != "skipped")
                self.assertIn("duplicate", codes(current, "unverified"))
                self.assertNotIn("duplicate", codes(current, "fixed"))

    def test_quarantining_a_damaged_original_never_removes_the_decode_requirement(self):
        self.add(EP, b"independent")
        original = self.add(FILM)
        with patch("reelnester.audit_media._decode", return_value=("decode_error", "frame")):
            self.scan(deep=[FILM], hash_duplicates=True)
        copy = self.add("_Review/Duplicates/copy.mkv")
        original.rename(copy.parent / "original.mkv")
        self.scan(hash_duplicates=True)
        copy.unlink()
        report = self.scan(hash_duplicates=True)
        self.assertCountEqual(codes(report, "unverified"), ["duplicate", "decode_error"])
        self.assertFalse(codes(report, "fixed"))

    def test_matching_resolution_does_not_close_an_identity_check_or_hide_new_uncertainty(self):
        path = FILM[:-4] + " [1080p].mkv"
        file = self.add(path)
        original = self.scan()
        self.assertEqual(original["findings"][0]["code"], "wrong_resolution")
        file.rename(self.root / (FILM[:-4] + " [1080p] [720p].mkv"))
        report = self.scan()
        self.assertIn("wrong_resolution", codes(report, "unverified"))
        self.assertNotIn("wrong_resolution", codes(report, "fixed"))

    def test_damage_follows_a_renamed_archive_path_even_with_multiple_hard_links(self):
        path = self.add(FILM)
        self.add("_Review/Duplicates/shared.mkv", link=FILM)
        renamed = FILM[:-4] + ".mp4"
        with patch("reelnester.audit_media._decode", return_value=("decode_error", "frame")):
            self.scan(deep=[FILM])
        path.rename(self.root / renamed)
        for _ in range(2):
            current = self.scan()
            self.assertEqual(current["trend"]["unverified"][0]["path"], renamed)
            self.assertFalse(current["upgrades"])
        with patch("reelnester.audit_media._decode", return_value=None):
            self.assertEqual(codes(self.scan(deep=[renamed]), "fixed"), ["decode_error"])

    def test_a_retained_archive_alias_still_needs_decode(self):
        path = self.add(FILM)
        alias = FILM[:-4] + ".mp4"
        self.add(alias, link=FILM)
        with patch("reelnester.audit_media._decode", return_value=("decode_error", "frame")):
            self.scan(deep=[FILM])
        path.unlink()
        for _ in range(2):
            current = self.scan()
            self.assertEqual([i["path"] for i in current["trend"]["unverified"]], [alias])
            self.assertFalse(current["upgrades"])

    def test_healthy_replacement_must_not_clear_a_different_remaining_bad_file(self):
        path = self.add(FILM)
        alias = FILM[:-4] + ".mp4"
        self.add(alias, link=FILM)
        with patch("reelnester.audit_media._decode", return_value=("decode_error", "frame")):
            self.scan(deep=[FILM])
        path.unlink()
        self.add(FILM, b"replacement")
        with patch("reelnester.audit_media._decode", return_value=None):
            report = self.scan(deep=[FILM])
        self.assertFalse(report["trend"]["fixed"])
        self.assertEqual([i["path"] for i in report["trend"]["unverified"]], [alias])
        self.assertFalse(report["upgrades"])

    def test_incomplete_inputs_do_not_repair_gaps_or_suggest_quality_changes(self):
        self.add(EP)
        self.scan()
        for marker in (".partial", ".tmp", ".download.1080p", ".partial.1080p"):
            with self.subTest(marker=marker):
                file = self.add(SECOND[:-4] + marker + ".mkv")
                result = self.scan(hash_duplicates=True)
                file.unlink()
                self.assertEqual(result["summary"]["episodes"], 1)
                self.assertEqual(result["summary"]["duplicates"], 0)
                self.assertNotIn("missing_episode", codes(result, "fixed"))
                self.assertNotIn(
                    file.relative_to(self.root).as_posix(), [i["path"] for i in result["upgrades"]]
                )
        placeholder = self.add(SECOND, b"")
        empty = self.scan()
        self.assertEqual(empty["summary"]["episodes"], 1)
        self.assertNotIn("missing_episode", codes(empty, "fixed"))
        self.assertEqual(codes(empty, "persistent").count("missing_episode"), 2)
        placeholder.write_bytes(b"complete")
        filled = self.scan()
        self.assertEqual(filled["summary"]["episodes"], 2)
        self.assertIn("missing_episode", codes(filled, "fixed"))

    def test_archive_and_quarantine_exclude_the_same_extras_and_download_suffixes(self):
        self.add(FILM)
        copy = "_Review/Duplicates/" + FILM[:-4]
        for suffix in ("-featurette.mkv", ".download.1080p.mkv", ".tmp.mkv", ".partial.1080p.mkv"):
            with self.subTest(suffix=suffix):
                path = self.add(copy + suffix)
                report = self.scan(hash_duplicates=True)
                path.unlink()
                self.assertEqual(report["summary"]["files"], 2)
                self.assertEqual(report["summary"]["duplicates"], 0)
                self.assertEqual(report["storage"]["summary"]["hash_candidates"], 0)

    def test_known_bad_bonus_alias_blocks_upgrading_the_same_physical_feature(self):
        self.add(FILM)
        alias = FILM[:-4] + "-trailer.mkv"
        self.add(alias, link=FILM)
        with patch("reelnester.audit_media._decode", return_value=("decode_error", "frame")):
            self.assertFalse(self.scan(deep=[alias])["upgrades"])
        self.assertFalse(self.scan()["upgrades"])
        with patch("reelnester.audit_media._decode", return_value=None):
            self.assertEqual(len(self.scan(deep=[FILM])["upgrades"]), 1)

    def test_finished_empty_placeholder_is_rechecked_in_the_same_scan(self):
        self.add(EP)
        placeholder = self.add(SECOND, b"")
        self.scan()
        placeholder.unlink()
        self.add(SECOND, b"full episode")
        with patch("reelnester.audit_media._decode", return_value=None):
            report = self.scan(deep=[SECOND])
        self.assertCountEqual(
            codes(report, "fixed"), ["incomplete_media", "unreadable", "missing_episode"]
        )
        self.assertFalse(report["trend"]["unverified"])
        self.assertIn(SECOND, [i["path"] for i in report["upgrades"]])

    def test_an_unreadable_episode_occupies_its_slot_without_proving_a_repair(self):
        self.add(EP)
        self.scan()
        path = self.add(SECOND, b"garbage")
        self.bad.add(SECOND)
        for _ in range(2):
            found = self.scan()
            self.assertEqual(found["summary"]["episodes"], 2)
            self.assertNotIn(
                2, [i["episode"] for i in found["findings"] if i["code"] == "missing_episode"]
            )
            self.assertEqual(codes(found, "unverified"), ["missing_episode"])
            self.assertFalse(codes(found, "fixed"))
        self.bad.clear()
        path.write_bytes(b"valid media")
        fixed = self.scan()
        self.assertCountEqual(codes(fixed, "fixed"), ["unreadable", "missing_episode"])

    def test_known_bad_frames_cannot_close_a_gap_after_a_downgraded_check(self):
        self.add(EP)
        self.scan()
        self.add(SECOND)
        with patch("reelnester.audit_media._decode", return_value=("decode_error", "bad")):
            observed = self.scan(deep=[SECOND])
        self.assertEqual(codes(observed, "unverified"), ["missing_episode"])
        for _ in range(2):
            self.assertCountEqual(codes(self.scan(), "unverified"), ["missing_episode", "decode_error"])
        with patch("reelnester.audit_media._decode", return_value=None):
            passed = self.scan(deep=[SECOND])
        self.assertCountEqual(codes(passed, "fixed"), ["missing_episode", "decode_error"])
