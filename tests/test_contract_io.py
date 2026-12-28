"""Strict local inputs to the portable command line interface."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from reelnester.contract_io import load


class ContractInputs(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.base / "input"

    def test_objects_must_be_unique_finite_and_encodable(self):
        for value in (
            b'{"meta":{"id":1,"id":2}}',
            b'{"name":"\\ud800"}',
            b'{"\\udc00":"bad key"}',
            b'{"bad":[Infinity]}',
            b'{"bad":-1e999}',
            b'{"bad":NaN}',
            b'{"bad":"\xff"}',
            b'["not an object"]',
            b'{"list":' + b"[" * 2000 + b"]" * 2000 + b"}",
        ):
            with self.subTest(value=value[:36]):
                self.path.write_bytes(value)
                with self.assertRaises(ValueError):
                    load(self.path)
        self.path.write_bytes(b'{"n":1.25,"label":"\\u7231\\ud83c\\udfac"}')
        self.assertEqual(load(self.path), {"n": 1.25, "label": "爱🎬"})

    def test_bounded_regular_files(self):
        self.path.write_text("{}")
        self.assertEqual(load(self.path, limit=2), {})
        link = self.base / "link"
        link.symlink_to(self.path)
        for bad in (link, self.path, self.base):
            with self.assertRaises(ValueError):
                load(bad, limit=1 if bad == self.path else 1024)
