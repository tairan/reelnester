"""Schema migration and read-only checks for exported inventories and previews."""

import sqlite3
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from reelnester import demo, interfaces, inventory, pipeline, repository, snapshots
from reelnester.config import Settings
from reelnester.io import read, write
from reelnester.tree import digest


def resign(value, key):
    value[key] = digest({k: v for k, v in value.items() if k != key})
    return value


class MigrationTest(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source = inventory.Source(str(root))
            (root / "empty").mkdir()
            (root / "film").mkdir()
            (root / "film/movie.nfo").write_text("<movie><title>Leaf</title><tmdbid>3</tmdbid></movie>")
            (root / "ep.nfo").write_text(
                "<episodedetails><episode>E3</episode><episode>4</episode></episodedetails>"
            )
            (root / "clip.mp4").touch()
            (root / "old").touch()
            (root / "gone").touch()
            (root / "link").symlink_to("empty")
            (root / ".DS_Store").touch()
            first = inventory.capture(db, source)
            (root / "old").rename(root / "moved")
            (root / "ep.nfo").write_text((root / "ep.nfo").read_text() + "\n")
            (root / "new").touch()
            (root / "gone").unlink()
            self.index = inventory.capture(
                db, source, baseline_scan=first["scan_id"], pending=["clip.mp4"]
            )

    def test_migration_is_lossless_idempotent_and_offline(self):
        original = deepcopy(self.index)
        self.assertEqual(original["missing"], ["gone"])
        self.assertEqual(
            {r["change"] for r in original["rows"].values()},
            {"unchanged", "pending", "system", "modified", "moved", "new"},
        )
        with patch.object(inventory, "_scan", side_effect=AssertionError):
            result = snapshots.migrate(self.index)
            self.assertEqual(self.index, original)
            expected = dict(format="reelnester.snapshot", version=1, inventory=original)
            self.assertEqual(result, resign(expected, "snapshot_id"))
            self.assertEqual(snapshots.migrate(result), expected)
            result["inventory"]["rows"].clear()
            self.assertEqual(self.index, original)

    def test_archive_retains_short_run_id_original_name_and_created_directory(self):
        index = dict(self.index, baseline_run="aa", archive_sha256=digest("plan"))
        index["rows"]["empty"]["previous"] = None
        index["rows"]["moved"]["previous"] = "first"
        resign(index, "scan_id")
        self.assertEqual(snapshots.migrate(index)["inventory"], index)

    def test_versions_and_digests(self):
        envelope = snapshots.migrate(self.index)
        for change in (
            {"format": "new"},
            {"future": True},
            *({"version": value} for value in (True, 1.0, 2, "1", None)),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                snapshots.migrate(resign(dict(envelope, **change), "snapshot_id"))
        for value in (
            dict(envelope, snapshot_id="0" * 64),
            dict(self.index, scan_id="0" * 64),
            resign(dict(envelope, inventory=dict(self.index, missing=[])), "snapshot_id"),
            {},
            [],
        ):
            with self.assertRaises(ValueError):
                snapshots.migrate(value)

    def test_resigned_invalid_inventory(self):
        for field, value in (
            ("schema", 1),
            ("future", None),
            ("root", "relative"),
            ("root", "/a/../b"),
            ("root_inode", True),
            ("baseline_run", "not-a-scan"),
            ("baseline_fingerprint", "broken"),
            ("archive_sha256", None),
            ("missing", ["gone", "gone"]),
            ("missing", ["../gone"]),
            ("missing", ["missing-parent/gone"]),
            ("missing", ["film"]),
            ("missing", ["old"]),
            ("missing", ["z", "a"]),
            ("missing", ["A", "a"]),
            ("rows", []),
        ):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                snapshots.migrate(resign(dict(self.index, **{field: value}), "scan_id"))

    def test_resigned_invalid_rows(self):
        for changes in (
            dict(future=1),
            dict(kind="other"),
            dict(change="other"),
            dict(change="system"),
            dict(inode=False),
            dict(size=-1),
            dict(mtime=1.0),
            dict(previous="/outside"),
            dict(baseline_path="../gone"),
            dict(tmdb=True),
            dict(type="tvshow"),
            dict(nfo={"type": "movie", "tmdb": 3, "future": 1}),
        ):
            index = deepcopy(self.index)
            index["rows"]["film/movie.nfo"].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                snapshots.migrate(resign(index, "scan_id"))

    def test_resigned_invalid_hierarchy_and_portable_collisions(self):
        for path in ("", "/x", "../x", "./x", "film//x", "missing/x", "new/x", "NEW", "e\u0301", "x\0x"):
            index = deepcopy(self.index)
            rows = index["rows"]
            rows["é"] = rows["new"]
            rows[path] = rows["new"]
            with self.subTest(path=path), self.assertRaises(ValueError):
                snapshots.migrate(resign(index, "scan_id"))


class PublishedTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve()
        settings = demo.prepare(self.state)
        pipeline.run("all", settings)
        self.index, self.plan, self.bundle = (
            read(self.state / (name + ".json")) for name in ("index", "plan", "evidence")
        )
        (self.state / "sample-media").rename(self.state / "offline")

    def republish(self):
        with repository.catalog_db(self.state / "catalog.sqlite") as db:
            self.plan["evidence_id"] = repository.freeze(db, self.bundle)
            repository.save_plan(db, resign(self.plan, "plan_id"))
        write(self.state / "plan.json", self.plan)
        write(self.state / "evidence.json", self.bundle)

    def test_read_current_and_legacy_without_replaying_or_writing(self):
        def files():
            return {
                p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.state.rglob("*") if p.is_file()
            }

        for legacy in (False, True):
            if legacy:
                del self.bundle["identity_policy"]
                self.republish()
            before = files()
            with (
                patch.object(inventory, "_scan", side_effect=AssertionError),
                patch.object(pipeline, "calculate", side_effect=AssertionError),
                patch.object(repository, "catalog_db", side_effect=AssertionError),
            ):
                self.assertEqual(snapshots.published(self.state), (self.index, self.plan, self.bundle))
            self.assertEqual(files(), before)

    def test_virtual_inventory_with_synthetic_directories_is_not_a_scan(self):
        projected = read(self.state / "projected/index.json")
        self.assertTrue(any(row["previous"] != path for path, row in projected["rows"].items()))
        self.assertTrue(any(row["inode"] == 0 for row in projected["rows"].values()))
        with self.assertRaises(ValueError):
            snapshots.migrate(projected)

    def test_differing_export_even_when_python_equality_would_pass(self):
        for name, record, change in (
            ("index", self.index, dict(root_inode=float(self.index["root_inode"]))),
            ("plan", self.plan, dict(schema=True)),
            ("evidence", self.bundle, dict(schema=1.0)),
            ("index", self.index, dict(future=None)),
        ):
            path = self.state / (name + ".json")
            write(path, dict(record, **change))
            with self.subTest(name=name, change=change), self.assertRaises(ValueError):
                snapshots.published(self.state)
            write(path, record)

    def test_duplicate_key_and_link_rejected_in_each_export(self):
        for name in ("index", "plan", "evidence"):
            path = self.state / (name + ".json")
            original = path.read_text()
            path.write_text('{"scan_id":"ignored",' + original[1:])
            with self.subTest(name=name), self.assertRaises(ValueError):
                snapshots.published(self.state)
            path.write_text(original)
            target = path.rename(path.with_suffix(".bak"))
            path.symlink_to(target)
            with self.subTest(name=name), self.assertRaises(ValueError):
                snapshots.published(self.state)
            path.unlink()
            target.rename(path)

    def test_unknown_schema_or_policy_even_with_matching_ids_and_records(self):
        original, evidence = self.plan, self.bundle
        for plan, bundle in (
            (dict(original, schema=2), evidence),
            (original, dict(evidence, schema=True)),
            (original, dict(evidence, identity_policy="future")),
        ):
            self.plan, self.bundle = plan.copy(), bundle
            # Emulate an incompatible writer, then read with the real version checks enabled.
            with (
                patch.object(repository, "check_schema"),
                patch.object(repository, "check_evidence_version"),
            ):
                self.republish()
            with self.assertRaises(ValueError):
                snapshots.published(self.state)

    def test_unknown_nested_versions_even_with_matching_ids_and_catalog(self):
        plan, bundle = self.plan, self.bundle
        for key, obj in (
            ("quality", {"policy": "next"}),
            ("content", {"policy": "next"}),
            ("subtitles", {"policy": "next"}),
            ("feedback", {"rule": {"version": "next"}}),
            ("policy", {"rules": {"schema": 999}}),
        ):
            with self.subTest(key=key):
                self.plan, self.bundle = deepcopy(plan), deepcopy(bundle)
                self.bundle[key] = obj
                if key in {"policy", "feedback"}:
                    self.plan[key] = obj
                self.republish()
                with self.assertRaises(ValueError):
                    snapshots.published(self.state)

    def test_invalid_decision_fields_even_with_matching_catalog(self):
        original = self.plan
        sub = "_Incoming/Night.Ferry.S01E01.en.srt"
        video = original["entries"][sub]["related"]
        media = original["entries"][video]["media"]
        for path, invalid in (
            (sub, dict(related="_Incoming/Absent.mkv")),
            (sub, dict(related="_Incoming")),
            (sub, dict(related=sub)),
            (sub, dict(related=None)),
            (video, dict(related="_Incoming/Box/Leaf/Blue.Observatory.2020.mp4")),
            (video, dict(media=dict(media, kind="unknown"))),
            (video, dict(media=dict(media, id=True))),
            (video, dict(media=dict(media, season=-1))),
            (video, dict(media=dict(media, episode="unknown"))),
            (video, dict(winner="_Incoming/Absent.mkv")),
            (video, dict(policy_hold="unknown/901")),
        ):
            with self.subTest(path=path, invalid=invalid):
                self.plan = deepcopy(original)
                self.plan["entries"][path].update(invalid)
                self.republish()
                with self.assertRaises(ValueError):
                    snapshots.published(self.state)

    def test_structure_preserves_recorded_owner_but_replay_checks_the_match(self):
        source = "_Incoming/Night.Ferry.S01E01.en.srt"
        other = "_Incoming/Box/Leaf/Blue.Observatory.2020.mp4"
        self.plan["entries"][source]["related"] = other
        self.republish()
        write(self.state / "changes.json", pipeline._changes(self.plan))
        write(self.state / "selections.json", pipeline._selections(self.plan))
        report = interfaces.report(self.state)
        self.assertEqual(report["validation"], "structure")
        recorded = next(row for row in report["decisions"] if row["source"] == source)
        self.assertEqual(recorded["related"], other)
        with self.assertRaisesRegex(ValueError, "offline replay differs"):
            pipeline.run("verify", Settings(state=self.state))

    def test_linked_state_rejected(self):
        alias = self.state / "alias"
        alias.symlink_to(self.state)
        with self.assertRaises(ValueError):
            snapshots.published(alias)

    def test_matching_catalog_and_export_still_need_a_safe_projection(self):
        self.plan["create_dirs"].append("../outside")
        self.republish()
        with self.assertRaises(ValueError):
            snapshots.published(self.state)

    def test_damaged_catalog_rejected(self):
        with repository.catalog_db(self.state / "catalog.sqlite") as db, db:
            db.execute("UPDATE scan_entries SET size = size + 1")
        with self.assertRaises(ValueError):
            snapshots.published(self.state)
