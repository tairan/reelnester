"""Review and authorize real plans, replacing only the media adapters for these tests."""

import os
import shutil
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import demo, execution, pipeline, remux, remux_media
from reelnester.config import configure
from reelnester.io import read, write, write_text
from tests.test_picture import A, B, evidence
from tests.test_selection import probe


class RemuxTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.state = base / "state"
        self.root = Path(demo.prepare(self.state).root)
        shutil.rmtree(self.root / "_Incoming")
        for p, data in ((A, b"source"), (B, b"main")):
            (self.root / p).parent.mkdir(parents=True)
            (self.root / p).write_bytes(data)
        config = base / "library.toml"
        write_text(
            config, 'state="state"\nroot="state/sample-media"\nbest_version=true\ncompare_content=true\n'
        )
        self.settings = configure(config)
        streams = {A: probe(1280, seconds=2400), B: probe(1920, seconds=2400)}
        for name in ("measure", "measure_quality"):
            self.enterContext(patch("reelnester.probe." + name, return_value=streams))
        self.enterContext(patch("reelnester.providers.Store._credential", side_effect=AssertionError))
        self.enterContext(patch("reelnester.providers.Store._json", side_effect=AssertionError))
        self.av = evidence()
        for w in self.av["windows"]:
            w["offset"] = 0
        self.enterContext(patch("reelnester.avmatch.measure", return_value=self.av))
        info = dict(
            streams=[dict(index=i, type=t) for i, t in enumerate(("video", "audio", "subtitle"))],
            measurements=[dict(payload_bytes=32)] * 3,
            chapters=[],
        )
        self.catalog = self.enterContext(patch.object(remux_media, "catalog", return_value=info))
        self.plan = self.enterContext(
            patch.object(
                remux_media, "plan", side_effect=lambda a, b, t: dict(primary=info, donor=info, tracks=t)
            )
        )
        self.mux = self.enterContext(
            patch.object(
                remux_media, "mux", side_effect=lambda a, b, t, fd, proof: os.write(fd, b"export")
            )
        )
        self.verify = self.enterContext(
            patch.object(remux_media, "verify", return_value={"decoded": True})
        )

    def preview(self):
        pipeline.run("all", self.settings)

    def proposal(self):
        return remux.command(self.settings, donor=A, tracks=[2, 1])

    def rewrite(self):
        p = self.root / A
        st = p.stat()
        p.write_bytes(b"edited")
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))

    def test_catalog_writes_nothing_and_donor_must_be_the_other_copy(self):
        self.preview()
        for path in (B, "../B.mkv", "missing.mkv"):
            with self.assertRaises(ValueError):
                remux.command(self.settings, donor=path)
        self.catalog.assert_not_called()
        catalog = remux.command(self.settings, donor=A)
        self.assertEqual((catalog["primary"], catalog["donor"]), (B, A))
        self.assertEqual(catalog["window_order"], [A, B])
        self.assertFalse((self.state / "remux").exists())
        self.plan.assert_not_called()

    def test_no_implicit_action_or_alternate_media_root(self):
        self.preview()
        for args in (
            {},
            {"donor": A, "confirm": "a" * 64},
            {"confirm": "short"},
            {"rollback": "../rollback"},
            {"tracks": [2], "confirm": "a" * 64},
            {"donor": A, "tracks": [1, 1]},
            {"donor": A, "tracks": [-1]},
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                remux.command(self.settings, **args)
        for override in (
            dict(best_version=False),
            dict(compare_content=False),
            dict(host="nas"),
            dict(probe_root=self.root.parent.parent / "mirror"),
        ):
            with self.assertRaises(ValueError):
                remux.command(replace(self.settings, **override), donor=A)
        self.assertFalse((self.state / "remux").exists())
        (self.state / "remux").symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symbolic"):
            self.proposal()
        self.plan.assert_not_called()

    def test_duration_alignment_and_sample_count_are_not_enough(self):
        for offsets in ([0.041] * 5, [-0.03, 0, 0.03, 0, 0]):
            for w, offset in zip(self.av["windows"], offsets, strict=True):
                w["offset"] = offset
            self.preview()
            with self.assertRaisesRegex(ValueError, "40 ms"):
                self.proposal()
        self.av["windows"][2]["video"] = 0.4
        self.preview()
        with self.assertRaises(ValueError):
            self.proposal()
        self.plan.assert_not_called()

    def test_proposal_binds_order_and_does_not_start_a_write(self):
        self.preview()
        first = self.proposal()
        after = remux.command(self.settings, donor=A, tracks=[1, 2])
        self.assertNotEqual(first["fingerprint"], after["fingerprint"])
        self.assertEqual(read(self.state / first["proposal"])["media"]["tracks"], [2, 1])
        self.assertEqual(first["required_bytes"], 160 + 8 * 1024**2)
        self.assertFalse((self.state / first["output"]).exists())
        self.mux.assert_not_called()
        self.rewrite()
        with self.assertRaises(ValueError):
            remux.command(self.settings, confirm=first["fingerprint"])
        self.mux.assert_not_called()

    def test_invalid_published_preview_refuses_confirmation_cleanly(self):
        self.preview()
        task = self.proposal()
        for value in ([], None, {"plan_id": []}):
            with self.subTest(value=value):
                write(self.state / "plan.json", value)
                with self.assertRaisesRegex(ValueError, "invalid published plan"):
                    remux.command(self.settings, confirm=task["fingerprint"])
        self.mux.assert_not_called()

    def test_media_change_during_export_prevents_publication(self):
        self.preview()
        task = self.proposal()
        self.verify.side_effect = lambda path, proof: self.rewrite() or {"decoded": True}
        with self.assertRaises(ValueError):
            remux.command(self.settings, confirm=task["fingerprint"])
        self.mux.assert_called_once()
        self.assertFalse((self.state / task["output"]).exists())

    def test_changed_plan_blocks_confirmation_but_not_proven_withdrawal(self):
        self.preview()
        task, other = self.proposal(), self.proposal()
        remux.command(self.settings, confirm=task["fingerprint"])
        (self.root / "added.txt").write_bytes(b"new entry")
        self.preview()
        with self.assertRaisesRegex(ValueError, "preview changed"):
            remux.command(self.settings, confirm=other["fingerprint"])
        self.mux.assert_called_once()
        remux.command(self.settings, rollback=task["fingerprint"])
        self.assertFalse((self.state / task["output"]).exists())

    def test_archive_rollback_restores_the_files_needed_for_withdrawal(self):
        self.preview()
        archive = execution.run("preflight", self.settings)
        task = self.proposal()
        key = task["fingerprint"]
        remux.command(self.settings, confirm=key)
        applied = execution.run("apply", self.settings, fingerprint=archive["fingerprint"])
        with self.assertRaises((OSError, ValueError)):
            remux.command(self.settings, rollback=key)
        self.assertTrue((self.state / task["output"]).exists())
        self.assertTrue(execution.run("rollback", self.settings, run_id=applied["run_id"])["ok"])
        with self.assertRaises(ValueError):
            remux.command(self.settings, confirm=key)
        self.assertEqual(remux.command(self.settings, rollback=key)["phase"], "rolled_back")
        self.assertFalse((self.state / task["output"]).exists())

    def test_withdrawal_rechecks_first_original_after_hashing_second(self):
        self.preview()
        task = self.proposal()
        key = task["fingerprint"]
        remux.command(self.settings, confirm=key)
        measure = remux.filematch._digest

        def mutate_first(path, stamp):
            if path == self.root / B:
                self.rewrite()
            return measure(path, stamp)

        with patch.object(remux.filematch, "_digest", mutate_first), self.assertRaises(ValueError):
            remux.command(self.settings, rollback=key)
        self.assertTrue((self.state / task["output"]).exists())

    def test_withdrawal_requires_originals_even_if_the_preview_is_unavailable(self):
        self.preview()
        task = self.proposal()
        remux.command(self.settings, confirm=task["fingerprint"])
        (self.state / "plan.json").unlink()
        self.rewrite()
        with self.assertRaises(ValueError):
            remux.command(self.settings, rollback=task["fingerprint"])
        self.assertEqual((self.state / task["output"]).read_bytes(), b"export")
