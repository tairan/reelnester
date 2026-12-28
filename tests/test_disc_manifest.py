"""Safety boundaries for whole-disc directories, real files and the standalone worker."""

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from reelnester import execution, inventory, projection, worker
from reelnester.catalog import Catalog
from reelnester.planner import plan_library
from reelnester.repository import catalog_db
from reelnester.tree import digest
from tests.test_worker import snapshot


class DiscManifest(unittest.TestCase):
    source = "_Incoming/Harbor (2021)"
    target = "Movies/Harbor (2021)"

    def setUp(self):
        where = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(where).resolve() / "media"
        self.journal = self.root.parent / "journal"
        disc = self.root / self.source
        for path in ("BDMV/index.bdmv", "BDMV/STREAM/00001.m2ts", "BDMV/PLAYLIST/00001.mpls"):
            item = disc / path
            item.parent.mkdir(parents=True, exist_ok=True)
            item.write_text(path)
        (disc / "movie.nfo").write_text(
            "<movie><title>Harbor</title><year>2021</year><tmdbid>701</tmdbid></movie>"
        )
        (disc / "CERTIFICATE/BACKUP").mkdir(parents=True)
        (self.root / "_Incoming/Unrelated").mkdir()
        with catalog_db(self.root.parent / "catalog.sqlite") as db:
            self.index = inventory.observe(db, inventory.Source(str(self.root)))
        self.plan, _ = plan_library(self.index, {}, {}, Catalog())
        self.assertEqual(len(self.plan["disc_dirs"]), 5)
        self.batch = self.manifest(self.plan)

    def manifest(self, plan):
        return execution.manifest(self.index, plan, self.root.stat().st_dev)

    def test_original_directory_skeleton_and_rollback(self):
        before = snapshot(self.root)
        self.assertEqual(self.batch["disc_dirs"], self.plan["disc_dirs"])
        proof = worker.execute(self.root, self.journal, "preflight", manifest=self.batch)
        result = worker.execute(
            self.root, self.journal, "apply", manifest=self.batch, fingerprint=proof["fingerprint"]
        )
        after = snapshot(self.root)
        for path, row in before.items():
            self.assertEqual(after[self.batch["moves"].get(path, path)], row)
        self.assertTrue((self.root / self.target / "CERTIFICATE/BACKUP").is_dir())
        worker.execute(self.root, self.journal, "rollback", run_id=result["run_id"])
        self.assertEqual(before, snapshot(self.root))

    def test_reject_unbound_or_partial_trees_even_if_rehashed(self):
        def mutations():
            invalid = deepcopy(self.batch)
            invalid["disc_dirs"].pop(self.source + "/BDMV/PLAYLIST")
            yield invalid
            invalid = deepcopy(self.batch)
            src = self.source + "/CERTIFICATE/BACKUP"
            invalid["dirs"].remove(invalid["disc_dirs"].pop(src))
            yield invalid
            invalid = deepcopy(self.batch)
            invalid["disc_dirs"]["_Incoming/Unrelated"] = self.target + "/Unrelated"
            invalid["dirs"].append(self.target + "/Unrelated")
            yield invalid
            invalid = deepcopy(self.batch)
            invalid["moves"].pop(self.source + "/BDMV/index.bdmv")
            yield invalid
            invalid = deepcopy(self.batch)
            invalid["moves"][self.source + "/BDMV/index.bdmv"] = self.target + "/BDMV/renamed.bdmv"
            yield invalid
            invalid = deepcopy(self.batch)
            invalid["disc_dirs"] = {p: d for p, d in invalid["disc_dirs"].items() if "/BDMV" not in p}
            yield invalid
            invalid = deepcopy(self.batch)
            invalid["dirs"].reverse()
            yield invalid

        before = snapshot(self.root)
        for i, bad in enumerate(mutations()):
            with self.subTest(case=i), self.assertRaises(ValueError):
                worker.execute(self.root, self.journal, "apply", manifest=bad, fingerprint=digest(bad))
            self.assertEqual(before, snapshot(self.root))
            self.assertFalse((self.journal / "runs.sqlite").exists())

    def test_projection_rejects_membership_and_directory_tampering(self):
        anchor = self.source + "/BDMV/index.bdmv"
        note = self.source + "/movie.nfo"
        empty = self.source + "/CERTIFICATE/BACKUP"

        def mutations():
            bad = deepcopy(self.plan)
            bad["entries"][note].update(target=note, status="keep")
            yield bad
            bad = deepcopy(bad)
            bad["entries"][anchor]["disc"]["members"].pop(note)
            bad["entries"][note].pop("disc_anchor")
            yield bad
            bad = deepcopy(self.plan)
            bad["entries"][note]["target"] = self.target + "/other.nfo"
            yield bad
            bad = deepcopy(self.plan)
            bad["entries"][note]["disc_anchor"] = note
            yield bad
            bad = deepcopy(self.plan)
            bad["entries"][anchor]["disc"]["work"]["id"] += 1
            yield bad
            bad = deepcopy(self.plan)
            bad["create_dirs"].remove(bad["disc_dirs"].pop(empty))
            yield bad
            bad = deepcopy(self.plan)
            bad["create_dirs"].reverse()
            yield bad

        projection.project(self.index, self.plan)
        for i, bad in enumerate(mutations()):
            with self.subTest(case=i), self.assertRaises(ValueError):
                projection.project(self.index, bad)

    def test_sibling_empty_directory_cannot_be_laundered_into_a_disc(self):
        index, plan = deepcopy((self.index, self.plan))
        sibling = self.source + "/Archives"
        index["rows"][sibling] = dict(kind="dir", change="new")
        plan["entries"][sibling] = dict(kind="dir", status="keep", target=sibling)
        plan["disc_dirs"][sibling] = self.target + "/Archives"
        plan["create_dirs"].append(plan["disc_dirs"][sibling])
        with self.assertRaises(ValueError):
            projection.validate(index, plan)

    def test_no_unused_key_changes_a_legacy_fingerprint(self):
        old = dict(
            plan_id="c" * 64, create_dirs=[], entries={p: dict(target=p) for p in self.index["rows"]}
        )
        expected = dict(
            schema=1,
            root=str(self.root),
            root_inode=self.root.stat().st_ino,
            device=self.root.stat().st_dev,
            scan_id=self.index["scan_id"],
            plan_id=old["plan_id"],
            rows=snapshot(self.root),
            dirs=[],
            moves={},
        )
        self.assertEqual(self.manifest(old), expected)
        self.assertEqual(digest(self.manifest(dict(old, disc_dirs={}))), digest(expected))
