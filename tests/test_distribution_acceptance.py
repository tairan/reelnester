"""Failure controls for the installed release check, without builds or network access."""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import distribution_acceptance as trial


class DistributionTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dist = self.base / "dist"
        self.source = self.dist / "source"
        self.source.mkdir(parents=True)
        self.archive = self.dist / "reelnester-0.2.0.tar.gz"
        self.wheel = self.dist / "reelnester-0.2.0-py3-none-any.whl"
        self.manifest = self.dist / "SHA256SUMS"
        self.archive.write_bytes(b"source")
        self.wheel.write_bytes(b"module")
        self.hashes = {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (self.archive, self.wheel)
        }
        self.digests = "".join(f"{digest}  {name}\n" for name, digest in self.hashes.items())
        self.manifest.write_text(self.digests, encoding="ascii")

    def test_missing_extra_and_corrupt_artifacts(self):
        self.assertEqual(trial.artifacts(self.dist), (self.wheel, self.hashes))
        for path in (self.archive, self.wheel, self.manifest):
            with self.subTest(path=path.name):
                original = path.read_bytes()
                path.write_bytes(original + b"corrupt")
                with self.assertRaisesRegex(ValueError, "checksum"):
                    trial.artifacts(self.dist)
                path.unlink()
                with self.assertRaises(ValueError):
                    trial.artifacts(self.dist)
                path.write_bytes(original)
        (self.dist / "unreviewed.txt").touch()
        with self.assertRaises(ValueError):
            trial.artifacts(self.dist)

    def test_checksum_list_cannot_drop_or_duplicate_an_entry(self):
        for text in (
            self.digests.splitlines(True)[0],
            self.digests * 2,
            self.digests.replace("  ", " "),
        ):
            self.manifest.write_text(text, encoding="ascii")
            with self.assertRaisesRegex(ValueError, "checksum"):
                trial.artifacts(self.dist)

    def test_public_export_rejects_extra_private_directories_and_links_before_build(self):
        (self.source / "LICENSE").write_bytes(b"MIT")
        extra = self.source / "local-state"
        with (
            patch.object(trial.release, "collect", return_value={"LICENSE": b"MIT"}),
            patch.object(trial.release, "verify_wheel") as verify,
            patch.object(trial, "command") as execute,
        ):
            for linked in (False, True):
                if linked:
                    extra.symlink_to(self.base, target_is_directory=True)
                else:
                    extra.mkdir()
                with self.subTest(linked=linked), self.assertRaisesRegex(ValueError, "public source"):
                    trial.rebuild(self.dist, self.base, {})
                if linked:
                    extra.unlink()
                else:
                    extra.rmdir()
            verify.assert_not_called()
            execute.assert_not_called()

    def test_rebuild_must_match_both_digests(self):
        (self.source / "LICENSE").write_bytes(b"MIT")
        with (
            patch.object(trial.release, "collect", return_value={"LICENSE": b"MIT"}),
            patch.object(trial.release, "verify_wheel"),
            patch.object(trial, "command") as execute,
            patch.object(trial, "artifacts", side_effect=[(self.wheel, self.hashes), (self.wheel, {})]),
            self.assertRaisesRegex(ValueError, "changed an artifact"),
        ):
            trial.rebuild(self.dist, self.base, {})
        self.assertIn("--offline", execute.call_args.args)

    def test_failure_does_not_reuse_an_existing_report(self):
        existing = self.base / "existing"
        existing.mkdir()
        report = existing / "results.json"
        report.write_bytes(b"previous")
        with self.assertRaises((FileExistsError, ValueError)):
            trial.run(self.dist, existing)
        self.assertEqual(report.read_bytes(), b"previous")

    def test_cli_smoke_checks_live_projection_and_unresolved_file(self):
        demo = {
            "plan_id": "a",
            "stats": {"files_by_status": {"move": 3, "review": 1}},
            "verification": {"ok": True},
        }
        live = dict(
            ok=True,
            live={"ok": True},
            replayed=True,
            plan_id="a",
            projected_moves=0,
            unavailable=0,
            projected_unavailable=0,
        )
        for preview, final in (
            (demo, dict(live, plan_id="stale")),
            (demo, dict(live, projected_moves=1)),
            (demo, dict(live, live={"ok": False})),
            (demo, dict(live, projected_unavailable=1)),
            (dict(demo, stats={"files_by_status": {"move": 4}}), live),
        ):
            with (
                patch.object(trial, "command", side_effect=[json.dumps(preview), json.dumps(final)]),
                self.assertRaisesRegex(ValueError, "demo"),
            ):
                trial.demo(self.base / "python", self.base, {"PATH": os.defpath})
