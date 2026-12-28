"""Native catalog and preview formats, including the original offline demo."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from reelnester import audit, execution, inventory, pipeline, repository
from reelnester.demo import prepare
from reelnester.io import read, write
from reelnester.tree import digest


class NativeVersions(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = base / "preview"
        self.settings = prepare(self.state)
        self.database = self.state / "catalog.sqlite"

    def test_future_catalog_is_rejected_before_creating_tables_or_reports(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA user_version=23")
        before = self.database.read_bytes()
        with self.assertRaisesRegex(ValueError, "catalog version"):
            pipeline.run("scan", self.settings)
        self.assertEqual(self.database.read_bytes(), before)
        self.assertFalse((self.state / "verification.json").exists())
        with (
            self.assertRaisesRegex(ValueError, "catalog version"),
            repository.readonly_catalog(self.state),
        ):
            self.fail("opened unsupported catalog")

    def test_readonly_scan_needs_no_plan_and_never_initializes_or_updates_a_catalog(self):
        with self.assertRaises(ValueError), repository.readonly_catalog(self.state):
            self.fail("opened missing catalog")
        self.assertFalse(self.database.exists())
        scan = pipeline.run("scan", self.settings)
        before = self.database.read_bytes()
        with repository.readonly_catalog(self.state) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (0,))
            self.assertEqual(inventory.load(db)["scan_id"], scan["scan_id"])
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM scan_runs")
        self.assertEqual(self.database.read_bytes(), before)
        for suffix in ("-wal", "-journal"):
            log = self.database.with_name(self.database.name + suffix)
            log.write_bytes(b"pending")
            with self.assertRaisesRegex(ValueError, "busy"), repository.readonly_catalog(self.state):
                self.fail("ignored pending changes")
            log.unlink()
        link = self.database.with_suffix(".sqlite-shm")
        for create in (link.symlink_to, link.hardlink_to):
            create(self.database)
            with (
                self.assertRaisesRegex(ValueError, "unsafe catalog"),
                repository.readonly_catalog(self.state),
            ):
                self.fail("followed a side-file link")
            link.unlink()

    def test_review_and_audit_reject_future_catalog_even_with_valid_records(self):
        preview = pipeline.run("all", self.settings)
        baseline = replace(self.settings, baseline_scan=preview["scan_id"])
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA user_version=23")
        with self.assertRaisesRegex(ValueError, "catalog version"):
            execution.reviewed_preview(self.settings)
        with self.assertRaisesRegex(ValueError, "catalog version"):
            audit.run(baseline)
        self.assertFalse((self.state / "audit").exists())

    def test_published_schema_must_be_integer_one_even_when_python_compares_equal(self):
        pipeline.run("all", self.settings)
        for kind in ("plan", "evidence"):
            path = self.state / f"{kind}.json"
            original = read(path)
            for version in (True, 1.0, 2, "1", None):
                with self.subTest(kind=kind, version=version):
                    write(path, dict(original, schema=version))
                    with self.assertRaisesRegex(ValueError, f"{kind} schema"):
                        pipeline.run("verify", self.settings)
            write(path, {k: v for k, v in original.items() if k != "schema"})
            with self.assertRaisesRegex(ValueError, f"{kind} schema"):
                pipeline.run("verify", self.settings)
            write(path, original)
        self.assertTrue(pipeline.run("verify", self.settings)["ok"])

    def test_dry_run_rejects_self_consistent_unknown_evidence_before_replacing_exports(self):
        preview = pipeline.run("all", self.settings)
        original = read(self.state / "evidence.json")
        for key, value in (
            ("schema", 2),
            ("schema", True),
            ("schema", 1.0),
            ("identity_policy", "next"),
        ):
            with self.subTest(key=key, value=value):
                bundle = dict(original, **{key: value})
                eid = digest(bundle)
                message = "identity policy" if key == "identity_policy" else "evidence schema"
                with repository.catalog_db(self.database) as db, db:
                    with self.assertRaisesRegex(ValueError, message):
                        repository.freeze(db, bundle)
                    # Simulate a different writer. All IDs, references and query records match.
                    db.execute(
                        "INSERT INTO evidence_sets VALUES(?,?,1,?)",
                        (eid, preview["scan_id"], json.dumps(bundle)),
                    )
                    db.execute(
                        "INSERT INTO provider_queries SELECT ?, request, cache_name, error "
                        "FROM provider_queries WHERE evidence_id=?",
                        (eid, preview["evidence_id"]),
                    )
                with self.assertRaisesRegex(ValueError, message):
                    pipeline.run("dry-run", self.settings, evidence_id=eid)
                self.assertEqual(read(self.state / "evidence.json"), original)
                self.assertEqual(read(self.state / "plan.json")["plan_id"], preview["plan_id"])

    def test_self_consistent_unknown_plan_is_not_a_supported_history_record(self):
        preview = pipeline.run("all", self.settings)
        plan = read(self.state / "plan.json")
        del plan["plan_id"]
        plan["schema"] = 2
        pid = plan["plan_id"] = digest(plan)
        with (
            repository.catalog_db(self.database) as db,
            self.assertRaisesRegex(ValueError, "plan schema"),
        ):
            repository.save_plan(db, plan)
        del plan["entries"]
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE plan_runs SET plan_id=?, header=?", (pid, json.dumps(plan)))
            db.execute("UPDATE decisions SET plan_id=?", (pid,))
        with repository.readonly_catalog(self.state) as db:
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            self.assertNotEqual(pid, preview["plan_id"])
            with self.assertRaisesRegex(ValueError, "plan schema"):
                repository.load_plan(db, pid)

    def test_legacy_evidence_has_schema_one_but_no_identity_policy(self):
        preview = pipeline.run("all", self.settings)
        bundle = read(self.state / "evidence.json")
        del bundle["identity_policy"]
        with repository.catalog_db(self.database) as db:
            eid = repository.freeze(db, bundle)
        revised = pipeline.run("dry-run", self.settings, evidence_id=eid)
        self.assertEqual(revised["scan_id"], preview["scan_id"])
        self.assertEqual(read(self.state / "evidence.json"), bundle)
        self.assertTrue(pipeline.run("verify", self.settings, live=True)["ok"])
        with repository.readonly_catalog(self.state) as db:
            self.assertEqual(repository.load_plan(db, preview["plan_id"])["schema"], 1)

    def test_internal_unversioned_inputs_cannot_be_saved_as_native_records(self):
        pipeline.run("all", self.settings)
        index = read(self.state / "index.json")
        bundle = read(self.state / "evidence.json")
        del bundle["schema"]
        plan = pipeline.calculate(index, bundle).plan
        del plan["schema"]
        with repository.catalog_db(self.database) as db:
            with self.assertRaisesRegex(ValueError, "evidence schema"):
                repository.freeze(db, bundle)
            with self.assertRaisesRegex(ValueError, "plan schema"):
                repository.save_plan(db, plan)
