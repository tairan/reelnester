"""Exercise read-only audit boundaries independent of technical metadata availability."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from reelnester import audit, execution, inventory, pipeline
from reelnester.cli import main
from reelnester.config import Settings
from reelnester.demo import prepare
from reelnester.io import read
from tests.audit_acceptance import AS_OF, FIRST, MINT, SECOND, SHOW, _seed


class ArchiveAudit(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.base)))
        self.enterContext(patch("reelnester.providers.Store._credential", side_effect=AssertionError))
        self.enterContext(patch("reelnester.providers.Store._json", side_effect=AssertionError))
        self.state = self.base / "state"
        self.root = self.base / "media"
        self.root.mkdir()
        self.settings = Settings(state=self.state, root=str(self.root))
        self.out = self.state / "audit"

    def add(self, p, content=b""):
        path = self.root / p
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def cli(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            observed = main(["audit", "--state", str(self.state), "--root", str(self.root), *args])
        self.assertEqual(observed, code, err.getvalue())
        return json.loads(out.getvalue()) if code == 0 else err.getvalue()

    def test_cli_scopes_reads_and_writes_and_rejects_non_videos(self):
        for folder in ("_Incoming", "_Review", "Broken", "Movies/.private", "Movies/@eaDir"):
            self.add(folder + "/hidden.mkv")
            self.add(folder + "/movie.nfo", b"<movie />")
        for name in ("BDMV/STREAM/00001.m2ts", "BDMV/index.bdmv", "movie.nfo"):
            self.add("Movies/Disc/" + name)
        (self.root / "Movies/Disc/BDMV/BACKUP").mkdir()
        (self.root / "Movies/Empty/VIDEO_TS").mkdir(parents=True)
        self.add("Movies/hidden/.keep")
        self.add("Movies/system/.DS_Store")
        self.add("Movies/Show/Extra.zh.srt")
        video = "Movies/Show/Show.mp4"
        self.add(video)
        link = self.root / "Movies/side.mkv"
        link.symlink_to(self.root / "_Incoming/hidden.mkv")
        with patch("reelnester.inventory._metadata", wraps=inventory._metadata) as read_meta:
            summary = self.cli("--as-of", "2026-01-02")
        self.assertEqual(read_meta.call_count, 2)  # Only the in-scope movie NFO on each scan.
        self.assertEqual(summary["videos"], 1)
        self.assertEqual(summary["requested"], 0)
        self.assertEqual(summary["as_of"], "2026-01-02")
        self.assertNotIn(str(self.base), json.dumps(summary))
        self.assertNotIn(video, json.dumps(summary))
        self.assertEqual({p.name for p in self.state.iterdir()}, {"audit"})
        report = read(self.out / "report.json")
        self.assertEqual(set(report["checks"]), {video})
        self.assertEqual(report["checks"][video]["deep"], "not_requested")
        self.assertEqual(summary["audit_id"], report["audit_id"])
        self.assertIn(report["audit_id"], (self.out / "review.txt").read_text())
        self.assertEqual(
            {
                (i["code"], i["path"])
                for i in report["findings"]
                if i["code"] in ("special_file", "orphan_attachment", "residual_directory")
            },
            {
                ("special_file", "Movies/side.mkv"),
                ("orphan_attachment", "Movies/Show/Extra.zh.srt"),
                ("residual_directory", "Movies/system"),
            },
        )
        for bad in (
            str(self.root / video),
            "Movies/../" + video,
            "Movies/Show",
            "_Incoming/hidden.mkv",
            "Movies/side.mkv",
            "Movies/Disc/BDMV/STREAM/00001.m2ts",
            "Movies/Show/Extra.zh.srt",
        ):
            self.assertIn("--deep", self.cli("--deep", video, "--deep", bad, code=2))
        for bad in ("20260101", "2026-W01-2", "2026-02-29"):
            self.cli("--as-of", bad, code=2)
        self.assertEqual(report, read(self.out / "report.json"))

    def test_ambiguous_and_group_attachments_are_not_orphans(self):
        folder = "TV Shows/Aurora (2020)/Season 01/"
        for name in (
            "Aurora.S01E01.mkv",
            "Aurora.S01E01.mp4",
            "Aurora.S01E01.unknown.srt",
            "Aurora.S01E01.nfo",
            "Subs/Aurora.S01E01.zh.idx",
            "Subs/Aurora.S01E01.zh.sub",
            "Subs/Aurora.S01E01.en.forced.ass",
            "Subs/en.srt",
            "Subs/Chinese/Aurora.S01E01.zh.srt",
            "Subtitles/French/forced/Aurora.S01E01.fr.forced.ass",
            "Subs/Chinese/Missing.zh.srt",
            "poster.jpg",
            "season.nfo",
            "Subs/Missing.en.srt",
            "Missing.nfo",
        ):
            self.add(folder + name)
        self.add("TV Shows/Aurora (2020)/tvshow.nfo")
        self.add("TV Shows/Aurora (2020)/season01-poster.png")
        self.add("Movies/Vacant/poster.jpg")
        findings = audit.run(self.settings)["findings"]
        self.assertCountEqual(
            [item["path"] for item in findings if item["code"] == "orphan_attachment"],
            [
                folder + "Subs/Missing.en.srt",
                folder + "Subs/Chinese/Missing.zh.srt",
                folder + "Missing.nfo",
                "Movies/Vacant/poster.jpg",
            ],
        )

    def test_possible_subtitle_versions_only_suppress_orphans_in_their_own_scope(self):
        for name in (
            "Show.S01E01.720p.mkv",
            "Show.S01E01 [1080p].mkv",
            "Show.S01E01.zh.srt",
            "1080p/Show.S01E03.mkv",
            "Subs/Chinese/Show.S01E03.en.srt",
            "Show.S01E02.zh.srt",
            "Other.S01E01.zh.srt",
            "Subs/Missing.en.srt",
            "Show.S01E04.zh.srt",
            "Show.S01E05.en.ass",
            "Show.S01E06.1080p.mkv",
            "Show.S01E06.720p.en.srt",
            "Show.S01E07 [1080p].mkv",
            "Show.S01E07.fr.srt",
            "Show.S01E08.720p.mkv",
            "Show.S01E08.zh.idx",
            "Show.S01E08.zh.sub",
            "Show.S01E09 [1080p HDR].mkv",
            "Show.S01E09.en.srt",
            "Show.S01E10 [2160p DV HDR10].mkv",
            "Show.S01E10.zh.srt",
            "Show.S01E10 [720p].srt",
            "Show.S01E11 [1080p Director Cut].mkv",
            "Show.S01E11.zh.ass",
            "Show.S01E12 [2160p Edition=custom].mkv",
            "Show.S01E12.en.srt",
        ):
            self.add(FIRST + "/" + name)
        self.add(SECOND + "/Show.S01E04.mkv")
        self.add("TV Shows/Other (2019)/Season 01/Show.S01E05.mkv")
        report = audit.run(self.settings, as_of=AS_OF)
        self.assertCountEqual(
            [i["path"] for i in report["findings"] if i["code"] == "orphan_attachment"],
            [
                FIRST + "/" + p
                for p in (
                    "Show.S01E02.zh.srt",
                    "Other.S01E01.zh.srt",
                    "Subs/Missing.en.srt",
                    "Show.S01E04.zh.srt",
                    "Show.S01E05.en.ass",
                    "Show.S01E06.720p.en.srt",
                    "Show.S01E10 [720p].srt",
                    "Show.S01E11.zh.ass",
                    "Show.S01E12.en.srt",
                )
            ],
        )

    def test_extras_are_checked_without_comparing_to_feature_runtime(self):
        _seed(self.state / "cache")
        extras = [
            MINT + "/" + folder + "/01.mkv"
            for folder in ("Trailers", "Bonus", "花絮", "预告片", "Featurette", "Extras/Bloopers")
        ]
        extras.append(SHOW + "/Extras/Season 01/01.mkv")
        extras.extend(
            MINT + "/Mint Field (2020)-" + name + ".mkv" for name in ("花絮", "预告片", "Bonus")
        )
        main = MINT + "/Mint Field (2020).mkv"
        for name in [*extras, main]:
            self.add(name, b"synthetic")
        info = dict(width=160, height=90, seconds=4, codec="ffv1")
        with patch("reelnester.probe.read_info", return_value=info):
            report = audit.run(self.settings, as_of=AS_OF)
        self.assertEqual(report["videos"], len(extras) + 1)
        self.assertTrue(report["partial"])
        self.assertCountEqual(
            [(i["path"], i["code"]) for i in report["findings"]],
            [(main, "suspected_truncation"), *((p, "identity_unknown") for p in extras)],
        )
        self.assertTrue(all(report["checks"][p]["headers"] == info for p in extras))

    def test_bonus_suffix_requires_a_matching_title_or_episode(self):
        for p in (
            "Movies/Bonus/Bonus.mkv",
            "Movies/The Bonus (2020)/The.Bonus.mkv",
            "Movies/Dawn Spot (2020)/The.Bonus.mkv",
            "Movies/The Bonus (2020)/The.Bonus.2020.mkv",
            "TV Shows/Bonus/Season 01/Bonus.S01E01.mkv",
        ):
            with self.subTest(p):
                self.assertFalse(audit._bonus(p))
        for p in (
            "Movies/Dawn Spot (2020)/Dawn Spot (2020)-花絮.mkv",
            "Movies/Dawn Spot (2020)/Dawn.Spot.2020.Bonus.mkv",
            "Movies/Dawn Spot (2020)/Dawn.Spot-预告片.mkv",
            "TV Shows/Bonus/Season 01/Bonus.S01E01-花絮.mkv",
        ):
            with self.subTest(p):
                self.assertTrue(audit._bonus(p))

    def test_technical_tags_do_not_hide_a_feature_extra_or_consume_a_real_title(self):
        _seed(self.state / "cache")
        feature = MINT + "/Mint Field (2020)"
        extras = [
            feature + tail + ".mkv"
            for tech in (" [1080p]", " [1080p HDR]", ".1080p", " [2160p DV HDR10]")
            for tag in ("-Bonus", "-预告片", "-花絮", "-featurette")
            for tail in (tech + tag, tag + tech)
        ]
        for p in extras:
            self.add(p, b"clip")
        info = dict(width=1920, height=1080, seconds=4, codec="ffv1")
        with patch("reelnester.probe.read_info", return_value=info):
            report = audit.run(self.settings, as_of=AS_OF)
        self.assertNotIn("suspected_truncation", report["counts"])
        self.assertCountEqual(
            [f["path"] for f in report["findings"] if f["code"] == "identity_unknown"], extras
        )
        for path in (
            "Movies/The Bonus (2020)/The.Bonus [1080p HDR].mkv",
            "Movies/Bonus (2020)/Bonus.1080p.mkv",
            "Movies/The Bonus (2020)/The.Bonus (2020) [2160p DV].mkv",
            feature + " [1080p Director Cut].mkv",
            feature + " [1080p Edition=Bonus].mkv",
        ):
            with self.subTest(path):
                self.assertFalse(audit._bonus(path))

    def test_episode_extras_do_not_fill_a_slot(self):
        _seed(self.state / "cache")
        path = FIRST + "/Opal Orchard (2020) - S01E01"
        for suffix in ("-花絮", "-预告片", "-Bonus", "-featurette"):
            self.add(path + suffix + ".mkv")
        report = audit.run(self.settings, as_of=AS_OF)
        self.assertEqual(
            [i["episode"] for i in report["findings"] if i["code"] == "missing_episode"],
            [1, 2, 3],
        )

    def test_season_nfo_reads_all_direct_fields_only_for_the_audit(self):
        _seed(self.state / "cache")
        (self.root / SECOND).mkdir(parents=True)
        for raw in (
            "<seasonnumber>2</seasonnumber>",
            "<season>1</season><season>2</season>",
            "<title>Season 1</title><title>Season 2</title>",
            "<season>1</season><seasonnumber>2</seasonnumber>",
            "<seasonnumber>1</seasonnumber><seasonnumber>2</seasonnumber>",
        ):
            with self.subTest(raw=raw):
                self.add(FIRST + "/season.nfo", ("<season>" + raw + "</season>").encode())
                report = audit.run(self.settings, as_of=AS_OF)
                self.assertNotIn("missing_episode", report["counts"])
                self.assertIn("season_unknown", report["counts"])
        for invalid in ("invalid", "-1", "", "1-2"):
            self.add(
                FIRST + "/season.nfo",
                f"<season><seasonnumber>{invalid}</seasonnumber></season>".encode(),
            )
            report = audit.run(self.settings, as_of=AS_OF)
            self.assertEqual(
                [f["season"] for f in report["findings"] if f["code"] == "missing_episode"], [2, 2]
            )
        self.add(
            FIRST + "/season.nfo",
            b"<season><season>1</season><seasonnumber>01</seasonnumber><season>S01</season></season>",
        )
        self.assertEqual(audit.run(self.settings, as_of=AS_OF)["counts"]["missing_episode"], 5)
        data = b"<season><seasonnumber>1</seasonnumber><trailer><season>2</season></trailer></season>"
        self.add(FIRST + "/season.nfo", data)
        self.assertEqual(inventory._metadata(data), {"type": "season"})
        report = audit.run(self.settings, as_of=AS_OF)
        self.assertEqual(report["counts"]["missing_episode"], 5)

    def test_hidden_media_prevents_gap_inference_without_reading_hidden_names(self):
        _seed(self.state / "cache")
        self.add(SHOW + "/tvshow.nfo", b"<tvshow><tmdbid>701</tmdbid></tvshow>")
        (self.root / SECOND).mkdir()
        for name, expected in (
            (FIRST + "/.Opal.Orchard.S01E01.MKV", [2, 2]),
            (FIRST + "/1080p/.unknown/record.nfo", [2, 2]),
            (FIRST + "/1080p/.copy.S01E01.mp4", [2, 2]),
            (SHOW + "/.vault/E01.mkv", []),
        ):
            with self.subTest(name=name):
                hidden = self.add(name, b"<movie/>")
                with patch("reelnester.inventory._metadata", wraps=inventory._metadata) as read_meta:
                    report = audit.run(self.settings, as_of=AS_OF)
                self.assertEqual(read_meta.call_count, 2)
                self.assertEqual(
                    [i["season"] for i in report["findings"] if i["code"] == "missing_episode"], expected
                )
                self.assertEqual(report["counts"].get("season_unknown"), 1)
                self.assertTrue(report["partial"])
                self.assertNotIn(name, json.dumps(report))
                if hidden.parent.name.startswith("."):
                    shutil.rmtree(hidden.parent)
                else:
                    hidden.unlink()
        self.add(SHOW + "/Extras/.behind.mkv")
        self.add(FIRST + "/花絮/.behind.mkv")
        for name in (
            ".keep",
            ".nomedia",
            ".DS_Store",
            "@eaDir/.video.mkv",
            "._index.mp4",
            ".hidden.srt",
        ):
            self.add(FIRST + "/" + name)
        report = audit.run(self.settings, as_of=AS_OF)
        self.assertEqual(report["counts"].get("missing_episode"), 5)

        def arrive(*args, **kwargs):
            self.add(FIRST + "/.new.iso")
            return [], {}

        with patch("reelnester.audit_media.inspect", side_effect=arrive):
            with self.assertRaisesRegex(ValueError, "archive changed"):
                audit.run(self.settings, as_of=AS_OF)
        self.assertEqual(read(self.out / "report.json"), report)

    def test_an_unchecked_disc_is_not_an_empty_season(self):
        _seed(self.state / "cache")
        self.add(SHOW + "/tvshow.nfo", b"<tvshow><tmdbid>701</tmdbid></tvshow>")
        (self.root / SECOND).mkdir()
        for files in (
            ("Opal Orchard (2020) - S01E01.iso",),
            ("Disc 1/BDMV/index.bdmv", "Disc 1/BDMV/STREAM/00001.m2ts"),
            ("VIDEO_TS/VIDEO_TS.IFO", "VIDEO_TS/VTS_01_1.VOB"),
        ):
            with self.subTest(files=files):
                for p in files:
                    self.add(FIRST + "/" + p)
                report = audit.run(self.settings, as_of=AS_OF)
                self.assertEqual(report["videos"], 0)
                self.assertEqual(
                    [
                        (i["season"], i["episode"])
                        for i in report["findings"]
                        if i["code"] == "missing_episode"
                    ],
                    [(2, 1), (2, 2)],
                )
                self.assertEqual(report["counts"].get("season_unknown"), 1)
                shutil.rmtree(self.root / FIRST)

    def test_state_overlap_and_symlinked_reports_refused(self):
        with self.assertRaisesRegex(ValueError, "outside media"):
            audit.run(replace(self.settings, state=self.root / "state"))
        with self.assertRaisesRegex(ValueError, "overlap"):
            audit.run(replace(self.settings, root=str(self.out)))
        self.state.mkdir()
        self.out.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            audit.run(self.settings)
        self.out.unlink()
        self.out.mkdir()
        for name in ("report.json", "repairs.json", "review.txt"):
            (self.out / name).symlink_to(self.root / "file")
            with self.assertRaisesRegex(ValueError, "unsafe"):
                audit.run(self.settings)
            (self.out / name).unlink()
        self.assertFalse(any(self.root.iterdir()))

    def test_drift_does_not_replace_completed_audit(self):
        self.add("Movies/Echo/Echo.mkv")
        audit.run(self.settings)
        previous = {p: p.read_bytes() for p in self.out.iterdir()}

        def arrive(*args, **kwargs):
            self.add("Movies/Echo/new.mkv")
            return [], {}

        with patch("reelnester.audit_media.inspect", side_effect=arrive):
            with self.assertRaisesRegex(ValueError, "changed during audit"):
                audit.run(self.settings)
        self.assertEqual(previous, {p: p.read_bytes() for p in self.out.iterdir()})

    def test_read_denied_on_nfo_only_is_explicit_and_does_not_relax_regular_scan(self):
        self.add("Movies/Echo/movie.nfo", b"<movie/>")
        with patch("builtins.open", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                inventory._scan(self.settings.source)
            scan = inventory._scan(self.settings.source, archive_roots=("Movies",))
        rows = scan["rows"]
        self.assertEqual(rows["Movies/Echo/movie.nfo"]["nfo"], {"error": "unreadable"})
        self.assertIn("unreadable", [i["code"] for i in audit._layout(rows, [], rows)])

    def test_ssh_without_local_mirror_never_reports_healthy(self):
        video = "Anime & Variety/Aurora/S01E01.mkv"
        self.add(video, b"synthetic")
        self.add("_Incoming/new.mkv")
        settings = replace(self.settings, host="archive", journal="~/journal", archive=self.base / "old")
        real = subprocess.run

        def ssh(args, **kw):
            self.assertEqual(args[0], "ssh")
            self.assertNotIn(b"~/journal", kw["input"])
            return real(["python3", "-B", "-"], **kw)

        with patch("reelnester.inventory.subprocess.run", side_effect=ssh) as transport:
            report = audit.run(settings, deep=[video])
        self.assertEqual(transport.call_count, 2)
        self.assertTrue(report["partial"])
        self.assertEqual(report["videos"], 1)
        self.assertEqual(report["checks"][video]["deep"], "unavailable")
        self.assertIn("probe_unavailable", report["counts"])
        self.assertIn("decode_unavailable", report["counts"])

    def test_applied_baseline_is_read_only_scoped_and_retired_on_rollback(self):
        config = prepare(self.state)
        pipeline.run("all", config)
        proof = execution.run("preflight", config)
        receipt = execution.run("apply", config, fingerprint=proof["fingerprint"])
        applied = replace(config, baseline_scan=receipt["baseline_scan"])

        def original():
            return {
                p: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes())
                for p in self.state.rglob("*")
                if p.is_file() and self.out not in p.parents
            }

        before = original()
        with patch("reelnester.audit_identity.inspect", wraps=audit.audit_identity.inspect) as check:
            first = audit.run(applied)
            prior = check.call_args.args[-1]
        self.assertTrue(first["partial"])
        self.assertEqual(first["counts"], {"unreadable": 2})
        self.assertEqual(first["videos"], 2)
        self.assertEqual({m["id"] for m in prior.values()}, {901, 902})
        blocked = audit.run(applied, deep=[next(iter(prior))])
        self.assertTrue(blocked["partial"])
        self.assertEqual(blocked["decoding"], {"not_requested": 1, "unavailable": 1})
        self.assertEqual(before, original())
        with self.assertRaisesRegex(ValueError, "baseline source mismatch"):
            audit.run(replace(applied, root=str(self.root)))
        video = next(iter(prior))
        path = Path(config.root) / video
        old = path.stat()
        path.write_bytes(b"replacement")
        with patch("reelnester.audit_identity.inspect", wraps=audit.audit_identity.inspect) as check:
            audit.run(applied)
            self.assertEqual(set(check.call_args.args[-1]), prior.keys() - {video})
        path.write_bytes(b"")
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        execution.run("rollback", config, run_id=receipt["run_id"])
        with self.assertRaisesRegex(ValueError, "rolled back"):
            audit.run(applied)
