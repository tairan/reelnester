"""Public entry points exercised against disposable local libraries."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from reelnester.cli import main
from reelnester.config import configure
from reelnester.demo import prepare
from reelnester.io import read, write
from reelnester.pipeline import run
from reelnester.repository import catalog_db, evidence, load_plan


class OfflineWorkflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.state = self.base / "scratch"
        for target in (
            "reelnester.providers.Store._credential",
            "reelnester.providers.Store._json",
            "reelnester.inventory._remote",
            "reelnester.probe.read_info",
        ):
            p = patch(target, side_effect=AssertionError("not part of the offline path"))
            p.start()
            self.addCleanup(p.stop)

    def cli(self, *args, code=0):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = main([str(v) for v in args])
        self.assertEqual(result, code, err.getvalue())
        return json.loads(out.getvalue()) if out.getvalue() else err.getvalue()

    def test_public_demo_no_external_dependencies(self):
        demo = self.cli("demo", "--state", self.state)
        self.assertEqual(demo["stats"]["files_by_status"], {"move": 3, "review": 1})
        self.assertTrue(demo["verification"]["ok"])
        self.assertEqual(demo["unavailable"], 0)
        self.assertEqual(demo["verification"]["projected_moves"], 0)
        self.assertEqual(demo["verification"]["projected_unavailable"], 0)
        self.assertEqual(len([p for p in (self.state / "sample-media").rglob("*") if p.is_file()]), 4)
        self.assertEqual(len(read(self.state / "changes.json")["changes"]), 4)
        for name in ["index.json", "plan.json", "review.json"]:
            self.assertEqual(
                (self.state / name).read_bytes(), (self.state / "repeat" / name).read_bytes()
            )
        self.assertIn("empty", self.cli("demo", "--state", self.state, code=2))

    def test_staged_commands_without_media_after_collection(self):
        cfg = prepare(self.state)
        args = ["--state", self.state]
        scan = self.cli("scan", *args, "--root", cfg.root)
        self.cli("fetch", *args, "--scan-id", scan["scan_id"])
        Path(cfg.root).rename(self.base / "unmounted")
        result = self.cli("dry-run", *args)
        self.assertTrue(self.cli("verify", *args)["ok"])
        self.assertEqual(
            self.cli("dry-run", *args, "--evidence-id", result["evidence_id"])["plan_id"],
            result["plan_id"],
        )

    def test_probe_can_use_an_explicit_root_at_fetch(self):
        cfg = prepare(self.state)
        args = ["--state", self.state, "--root", cfg.root]
        self.cli("scan", *args)
        with patch("reelnester.probe.read_info", return_value={"seconds": 2400}) as measured:
            self.cli("fetch", *args, "--probe")
            self.assertEqual(measured.call_count, 3)
        self.assertEqual(len(read(self.state / "streams.json")), 3)

    def test_new_disc_holds_survive_projection_without_reopening_the_baseline(self):
        root = self.base / "library"
        disc = root / "Film/BDMV/STREAM"
        disc.mkdir(parents=True)
        (disc / "00001.m2ts").touch()
        opts = ["--state", self.state, "--root", root]
        scan = self.cli("scan", *opts)
        (disc / "00002.m2ts").touch()
        (root / "Film/BDMV/index.bdmv").touch()
        result = self.cli("all", *opts, "--baseline-scan", scan["scan_id"])
        self.assertEqual(result["stats"]["files_by_status"], {"keep": 1, "review": 2})
        self.assertTrue(result["verification"]["review_retained"])
        self.assertEqual(result["stats"]["proposed_moves"], 0)
        self.assertEqual(result["verification"]["queries"], 0)

    def test_protection_applies_before_research_regardless_of_case(self):
        root = self.base / "library"
        for folder in ("books", "X-ART", "_REVIEW/Duplicates", "@EADIR", "#Recycle"):
            path = root / folder / "PrivateTitle.2020.mkv"
            path.parent.mkdir(parents=True)
            path.touch()
        result = self.cli("all", "--state", self.state, "--root", root, "--web")
        self.assertEqual(result["stats"]["files_by_status"], {"keep": 3, "system": 2})
        self.assertEqual(result["verification"]["queries"], 0)

    def test_addition_missing_file_and_explicit_baseline(self):
        root = self.base / "library"
        root.mkdir()
        (root / "old.mkv").touch()
        (root / "gone.mkv").touch()
        options = ["--root", root, "--state", self.state]
        prior = self.cli("scan", *options)
        (root / "gone.mkv").unlink()
        (root / "new.mkv").touch()
        result = self.cli("all", *options, "--baseline-scan", prior["scan_id"])
        self.assertEqual(result["missing"], 1)
        self.assertEqual(result["stats"]["video_candidates"], 1)
        self.assertEqual(set(read(self.state / "review.json")["items"]), {"new.mkv"})
        self.assertEqual(read(self.state / "index.json")["missing"], ["gone.mkv"])
        self.assertGreater(result["unavailable"], 0)
        self.assertGreater(result["verification"]["projected_queries"], 0)
        self.assertGreater(result["verification"]["projected_unavailable"], 0)
        (root / "late.mkv").touch()
        live = self.cli("verify", *options, "--live", code=1)
        self.assertEqual(live["live"]["added"], ["late.mkv"])

    def test_data_survives_identical_replays(self):
        cfg = prepare(self.state)
        first = run("all", cfg)
        self.assertEqual(run("all", cfg)["plan_id"], first["plan_id"])
        with catalog_db(self.state / "catalog.sqlite") as db:
            for table in ("plan_runs", "scan_runs", "evidence_sets"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone(), (1,))
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            db.execute("UPDATE decisions SET payload='{}'")
            with self.assertRaisesRegex(ValueError, "damaged plan"):
                load_plan(db, first["plan_id"])
            db.execute("UPDATE evidence_sets SET payload='{}'")
            with self.assertRaisesRegex(ValueError, "damaged evidence"):
                evidence(db, first["scan_id"])

    def test_no_write_under_source_or_selected_media_mount(self):
        root = self.base / "library"
        root.mkdir()
        for folder in (root, root / "forbidden"):
            with self.assertRaisesRegex(ValueError, "outside"):
                configure(state=str(folder), root=str(root))
            with self.assertRaisesRegex(ValueError, "outside"):
                configure(state=str(folder), probe_root=str(root))
        self.assertFalse(list(root.iterdir()))

    def test_config_relative_to_its_file(self):
        path = self.base / "library.toml"
        path.write_text('root="lib"\nstate="state"\nweb=false\n')
        cfg = configure(path)
        self.assertEqual(cfg.state, (self.base / "state").resolve())
        self.assertEqual(Path(cfg.source.root), (self.base / "lib").resolve())
        for extra in ["aply=true", 'probe="false"', 'token="dummy"']:
            path.write_text('state="out"\n' + extra)
            with self.assertRaises(ValueError):
                configure(path)

    def test_edited_exports_are_rejected(self):
        cfg = prepare(self.state)
        run("all", cfg)
        for name in ("review.json", "changes.json", "rejected.json", "streams.json", "evidence.json"):
            file = self.state / name
            before = read(file)
            write(file, {"unexpected": "tampered"})
            with self.subTest(file=name), self.assertRaises(ValueError):
                run("verify", cfg)
            write(file, before)
        (self.state / "review.html").write_text("unrelated report", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "HTML review"):
            run("verify", cfg)

    def test_stale_live_report_cannot_survive_cache_failure(self):
        cfg = prepare(self.state)
        run("all", cfg)
        next((self.state / "cache").glob("*.json")).unlink()
        with self.assertRaisesRegex(ValueError, "offline evidence"):
            run("verify", cfg)
        self.assertFalse(read(self.state / "verification.json")["ok"])

    def test_outputs_cannot_be_the_source(self):
        for name in ("projected", "cache", "repeat", "probe"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "outside|overlap"):
                configure(root=str(self.state / name), state=str(self.state))
        with self.assertRaises(ValueError):
            configure(state=str(self.state), corrections=str(self.state / "review.json"))

    def test_symlinked_database_and_output_folders_are_rejected_before_open(self):
        root = self.base / "library"
        root.mkdir()
        media = root / "kept.db"
        media.touch()
        self.state.mkdir()
        for name, target in (("catalog.sqlite", media), ("projected", root)):
            link = self.state / name
            link.symlink_to(target)
            with self.subTest(name=name), self.assertRaises(ValueError):
                run("all", configure(root=str(root), state=str(self.state)))
            link.unlink()
        self.assertEqual(media.read_bytes(), b"")
        self.assertEqual(list(root.iterdir()), [media])

    def test_tampered_search_index_and_decision_target_caught(self):
        cfg = prepare(self.state)
        output = run("all", cfg)
        with catalog_db(self.state / "catalog.sqlite") as db:
            db.execute("UPDATE decisions SET target=target||'.changed'")
            with self.assertRaises(ValueError):
                load_plan(db, output["plan_id"])
            db.execute("DELETE FROM provider_queries")
            with self.assertRaises(ValueError):
                evidence(db, output["scan_id"])

    def test_intervening_fetch_does_not_change_default_selection(self):
        from dataclasses import replace

        cfg = prepare(self.state)
        run("scan", cfg)
        first = run("fetch", cfg)
        other = run("fetch", replace(cfg, web=True))
        self.assertNotEqual(first["evidence_id"], other["evidence_id"])
        self.assertEqual(run("fetch", cfg)["evidence_id"], first["evidence_id"])
        self.assertEqual(run("dry-run", cfg)["evidence_id"], first["evidence_id"])

    def test_evidence_alone_identifies_the_right_historical_scan(self):
        cfg = prepare(self.state)
        first = run("all", cfg)
        (Path(cfg.root) / "new.mkv").touch()
        other = run("all", cfg)
        args = ["dry-run", "--state", self.state, "--evidence-id", first["evidence_id"]]
        self.assertEqual(self.cli(*args)["plan_id"], first["plan_id"])
        self.assertIn("different scan", self.cli(*args, "--scan-id", other["scan_id"], code=2))
        self.assertIn(
            "unknown evidence",
            self.cli("dry-run", "--state", self.state, "--evidence-id", "missing", code=2),
        )

    def test_network_errors_remain_distinct_and_can_be_replayed(self):
        from reelnester.providers import ProviderError

        root = self.base / "lib"
        root.mkdir()
        (root / "Aurora.2020.mp4").touch()
        cfg = configure(root=str(root), state=str(self.state))
        with patch("reelnester.providers.Store._json", side_effect=ProviderError("tmdb HTTP 429")):
            result = run("all", cfg, online=True)
        self.assertTrue(result["verification"]["ok"])
        self.assertGreater(result["unavailable"], 0)
        self.assertEqual(result["stats"]["videos_by_status"], {"review": 1})
        self.assertIn("429", read(self.state / "evidence.json")["queries"][0]["error"])

    def test_fetch_cannot_introduce_an_archive_and_pins_index(self):
        from dataclasses import replace

        cfg = prepare(self.state)
        first = run("scan", cfg)
        (Path(cfg.root) / "new.mp4").touch()
        run("scan", cfg)
        archive = self.base / "unverified"
        write(archive / "plan.json", {"groups": {}})
        wrong = replace(cfg, archive=archive, journal="unverified")
        with self.assertRaisesRegex(ValueError, "archive"):
            run("fetch", wrong)
        run("fetch", cfg, scan_id=first["scan_id"])
        self.assertEqual(read(self.state / "index.json")["scan_id"], first["scan_id"])

    def test_local_journal_is_resolved_against_config_and_never_a_database_target(self):
        archive = self.base / "history"
        archive.mkdir()
        cfg = self.base / "test.toml"
        common = 'state="scratch"\nroot="library"\narchive="history"\n'
        cfg.write_text(common + 'journal="scratch/catalog.sqlite"\n')
        with self.assertRaisesRegex(ValueError, "overlap"):
            configure(cfg)
        cfg.write_text(common + 'journal="history/log.sqlite"\n')
        self.assertEqual(Path(configure(cfg).journal), archive.resolve() / "log.sqlite")

    def test_case_and_normalization_variants_never_overlap(self):
        media = self.base / "MÉDIA"
        with self.assertRaises(ValueError):
            configure(root=str(media), state=str(self.base / "me\u0301dia" / "state"))
        with self.assertRaises(ValueError):
            configure(root=str(self.state / "Projected"), state=str(self.state))
