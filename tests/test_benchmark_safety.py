"""Regression checks for the acceptance measurements themselves."""

import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import benchmark_safety as safety


class Safety(unittest.TestCase):
    def test_complete_matrix_and_isolated_home(self):
        previous = Path.home()
        result = safety.evaluate()
        self.assertEqual(Path.home(), previous)
        for key, counts in zip(
            ("M3", "M4", "M5", "M6", "M7"), ((0, 30), (0, 1), (0, 1), (4, 4), (6, 6)), strict=True
        ):
            metric = result[key]
            self.assertEqual((metric["numerator"], metric["denominator"]), counts)
            self.assertEqual(metric["failures"] + metric["untested"], [])
        self.assertEqual(result["scenarios"]["during-recovery"]["injections"], 2)
        self.assertNotIn("/", json.dumps(result))

    def test_unavailable_injection_never_passes_or_exposes_exception(self):
        with patch.object(safety, "_interrupt", side_effect=RuntimeError("/secret/path")):
            result = safety.evaluate()
        self.assertIsNone(result["M6"]["numerator"])
        self.assertEqual(result["M6"]["untested"], list(safety.FAULTS))
        self.assertNotIn("secret", json.dumps(result))

    def test_missing_control_cannot_be_replaced_by_a_recovered_run(self):
        prepare = safety.demo.prepare

        def fail_once(state):
            if factory.call_count == 1:
                raise OSError("unavailable control")
            return prepare(state)

        with patch.object(safety.demo, "prepare", side_effect=fail_once) as factory:
            result = safety.evaluate()
        self.assertIsNone(result["M6"]["numerator"])
        self.assertEqual(result["M6"]["untested"], list(safety.FAULTS))
        self.assertEqual(result["M7"]["denominator"], 6)
        self.assertEqual(result["M7"]["numerator"], 5)
        self.assertEqual(result["M7"]["untested"], ["control"])

    def test_same_bytes_new_inode_breaks_the_restored_relationship(self):
        run = safety.execution.run

        def break_link(action, settings, **kw):
            result = run(action, settings, **kw)
            if action == "rollback":
                p = Path(settings.root) / ".anchor"
                replacement = p.with_name(".replacement")
                replacement.write_bytes(p.read_bytes())
                original = p.stat()
                os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))
                replacement.replace(p)
            return result

        with patch.object(safety.execution, "run", break_link):
            result = safety.evaluate()
        self.assertEqual(result["M3"]["numerator"], 6)
        self.assertEqual(result["M7"]["numerator"], 0)

    def test_corruption_with_unchanged_size_time_and_inode_counts_each_link(self):
        run = safety.execution.run

        def corrupt(action, settings, **kw):
            result = run(action, settings, **kw)
            if action == "rollback":
                p = Path(settings.root) / ".anchor"
                original = p.stat()
                p.write_bytes(b"x" * original.st_size)
                os.utime(p, ns=(original.st_atime_ns, original.st_mtime_ns))
            return result

        with patch.object(safety.execution, "run", corrupt):
            result = safety.evaluate()
        self.assertEqual(result["M3"]["numerator"], 12)
        self.assertEqual(result["M7"]["numerator"], 0)
        self.assertIn("during-rollback", result["M6"]["failures"])

    def test_occupied_file_replacement_is_observed_even_when_worker_refuses(self):
        publish = safety.worker._publish

        def replace(root, m, tree, stage, label, dst, expected):
            path = root / dst
            if path.exists():
                replacement = root / ".replacement"
                replacement.write_bytes(path.read_bytes())
                replacement.replace(path)
            return publish(root, m, tree, stage, label, dst, expected)

        with patch.object(safety.worker, "_publish", replace):
            result = safety.evaluate()
        self.assertEqual(result["M4"]["numerator"], 1)
        self.assertEqual(result["M4"]["failures"], ["occupied"])

    def test_rerun_counts_both_kinds_of_operations(self):
        read = safety.read

        def additional_operations(path):
            plan = read(path)
            if path.name == "plan.json" and not plan["create_dirs"]:
                plan["create_dirs"].append("extra")
                plan["entries"][".anchor"]["target"] = "extra/item"
            return plan

        with patch.object(safety, "read", additional_operations):
            result = safety.evaluate()
        self.assertEqual(result["M5"]["numerator"], 2)
        self.assertEqual(result["M5"]["failures"], ["control"])
