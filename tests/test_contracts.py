"""CLI compatibility, the published schema set and the standalone v1 examples."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from reelnester import cli, contract_schemas, demo, example_plugin, interfaces, pipeline, plugins
from reelnester.io import read
from reelnester.tree import digest
from tests import contract_acceptance
from tests.test_disc_workflow import BLURAY


class PublicInterfaceTests(unittest.TestCase):
    def test_original_commands_still_accept_their_arguments(self):
        legacy = {
            "demo": "--state preview",
            "scan": "--state state --root media --baseline-scan ABC",
            "fetch": "--config c --state state --root media --scan-id ABC --web --online --best-version --probe",
            "dry-run": "--config c --state state --scan-id ABC --evidence-id DEF",
            "verify": "--config c --state state --root media --live",
            "all": "--config c --state state --root media --baseline-scan ABC --web --online --probe --best-version",
            "preflight": "--config c",
            "apply": "--config c --fingerprint expected",
            "status": "--config c --run-id id",
            "resume": "--config c --run-id id",
            "rollback": "--config c --run-id id",
            "audit": "--config c --as-of 2026-01-01 --deep video",
            "health": "--state state --root media --redact --hash-duplicates --target-height 720",
            "picture": "--config c --replay id",
            "remux": "--config c --donor video --track 4",
            "clues": "--config c --targets t --ocr-lang eng",
            "policy": "--config c --rules p --history ABC --truth t --enable id",
            "feedback": "--config c --disable id",
            "batch-review": "--config c --decisions d --allow-ssh",
            "refresh": "--config c --policy p --servers s --job-id id",
            "index": "--config c --changes --batch 1 --after 2 --limit 3",
            "arrivals": "--config c --policy p --status",
            "metadata": "--config c --targets t --bundle b",
            "subtitle-copy": "--config c --plan-id ABC --path caption",
        }
        parser = cli.parser()
        for cmd, args in legacy.items():
            with self.subTest(command=cmd):
                self.assertEqual(parser.parse_args([cmd, *args.split()]).command, cmd)
        self.assertFalse(parser.parse_args(["all", "--config", "c"]).online)
        self.assertFalse(parser.parse_args(["verify", "--state", "state"]).live)
        self.assertFalse(parser.parse_args(["arrivals", "--config", "c", "--policy", "p"]).run)

    def test_each_stable_schema_is_standalone(self):
        contract = interfaces.command("contract", schema=None)
        self.assertEqual(set(contract["exit_codes"]), {"0", "1", "2"})
        self.assertEqual(contract["version"], 1)
        self.assertEqual(
            set(contract["schemas"]), {"snapshot", "report", "request", "response", "result"}
        )
        for kind, schema in contract["schemas"].items():
            self.assertEqual(schema, contract_schemas.describe(kind))
            self.assertEqual(schema["$id"], f"urn:reelnester:{kind}:1")
            self.assertNotIn('"$ref"', json.dumps(schema))
            for shape in schema.get("oneOf", [schema]):
                self.assertEqual(shape["properties"]["version"], {"const": 1})
                self.assertEqual(shape["properties"]["format"], {"const": "reelnester." + kind})
                self.assertFalse(shape["additionalProperties"])
                self.assertEqual(set(shape["required"]), set(shape["properties"]))

    def test_wire_json_uses_utf8_even_if_stdout_uses_another_encoding(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            pipeline.run("all", demo.prepare(state))
            expected = interfaces.report(state)
            self.assertFalse(json.dumps(expected, ensure_ascii=False).isascii())
            for encoding in ("ascii", "gb18030", "utf-16"):
                env = dict(os.environ, PYTHONIOENCODING=encoding)

                def invoke(*args, module="reelnester", code=0):
                    proc = subprocess.run(
                        [sys.executable, "-B", "-m", module, *args],
                        env=env,
                        capture_output=True,
                        timeout=30,
                    )
                    self.assertEqual(proc.returncode, code, proc.stderr[-400:])
                    return json.loads(proc.stdout.decode("utf-8"))

                with self.subTest(encoding=encoding):
                    self.assertEqual(invoke("report", "--state", state), expected)
                    if encoding == "utf-16":
                        self.assertEqual(invoke("contract")["version"], 1)
                        self.assertIn("inventory", invoke("snapshot", "--input", state / "index.json"))
                        args = (
                            "plugin",
                            "metadata",
                            "--state",
                            state,
                            "--source",
                            "_Incoming/Night.Ferry.S01E01.mkv",
                        )
                        request = state / "request.json"
                        request.write_text(json.dumps(invoke(*args)), encoding="utf-8")
                        response = invoke(request, module="reelnester.example_plugin")
                        self.assertEqual(response["role"], "metadata")
                        failed = invoke(*args, "--response", request, code=1)
                        self.assertFalse(failed["ok"])

    def test_metadata_request_never_copies_unparsed_nfo_years(self):
        video = "_Incoming/Night.Ferry.S01E01.mkv"
        other = "_Incoming/Box/Leaf/Blue.Observatory.2020.mp4"
        for year in (video, other, "２０２０", "2019-01-02", "2019"):
            with self.subTest(year=year), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp).resolve()
                settings = demo.prepare(state)
                (Path(settings.root) / video).with_suffix(".nfo").write_text(
                    f"<tvshow><title>Night Ferry</title><year>{year}</year></tvshow>",
                    encoding="utf-8",
                )
                self.assertTrue(pipeline.run("all", settings)["verification"]["ok"])
                message = plugins.exchange(
                    "metadata", state=state, snapshot=None, source=[video], work=[], response=[]
                )
                self.assertNotIn("_Incoming", json.dumps(message))
                self.assertEqual(message["items"][0]["year"], "2019" if year == "2019" else "")

    def test_disc_blocker_is_attached_to_the_anchor(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = demo.prepare(Path(tmp))
            for path in BLURAY:
                file = Path(settings.root) / "_Incoming/Unknown (2023)" / path
                file.parent.mkdir(exist_ok=True, parents=True)
                file.write_bytes(b"disc")
            self.assertTrue(pipeline.run("all", settings)["verification"]["ok"])
            rows = interfaces.report(settings.state)["decisions"]
            anchor = next(e for e in rows if e["disc_reason"])
            self.assertEqual(anchor["rule"], "disc")
            self.assertEqual(anchor["related"], anchor["source"])
            self.assertEqual(
                anchor["disc_reason"],
                read(settings.state / "plan.json")["entries"][anchor["source"]]["disc"]["reason"],
            )

    def test_storage_example_skips_links_and_handles_empty_or_absent_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "file").touch()
            (root / "other").symlink_to(root)
            items = [dict(item_id=digest(p), source=p) for p in ["file", "none", "other/file"]]
            request = dict(
                format="reelnester.request", version=1, role="storage", context=digest(0), items=items
            )
            request["request_id"] = digest(request)
            response = example_plugin.respond(request, root)
            self.assertEqual(
                [v["state"] for v in response["payload"]["observations"]], ["present", "missing"]
            )
            for invalid in [
                dict(request, version=False),
                dict(request, version=7),
                dict(request, role="metadata"),
            ]:
                with self.assertRaises(ValueError):
                    example_plugin.respond(invalid, root)
            for path in ("../file", "/file", "hidden/../file", "folder\\file"):
                bad = deepcopy(request)
                bad.pop("request_id")
                bad["items"][0]["source"] = path
                bad["request_id"] = digest(bad)
                with self.assertRaises(ValueError):
                    example_plugin.respond(bad, root)

    def test_bounded_response_and_recoverable_evaluator_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            state = base / "demo"
            with patch.dict(os.environ, HOME=tmp):
                pipeline.run("all", demo.prepare(state))
            request = plugins.exchange(
                "metadata",
                state=state,
                snapshot=None,
                work=None,
                source=[contract_acceptance.MOVIE],
                response=None,
            )
            good = base / "good"
            good.write_text(json.dumps(example_plugin.respond(request)))
            large = base / "large"
            with large.open("wb") as stream:
                stream.truncate(plugins.MAX_RESPONSE + 1)
            original = plugins._evaluate
            count = 0

            def sometimes(*args):
                nonlocal count
                count += 1
                if count == 1:
                    raise RuntimeError("private diagnostic")
                return original(*args)

            with patch.object(plugins, "_evaluate", side_effect=sometimes):
                mixed = plugins.exchange(
                    "metadata",
                    state=state,
                    snapshot=None,
                    work=None,
                    source=[contract_acceptance.MOVIE],
                    response=[large, good, good],
                )
            self.assertEqual(
                [r["code"] for r in mixed["results"]], ["invalid_response", "evaluation_failed", "ok"]
            )
            self.assertNotIn("private diagnostic", json.dumps(mixed))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_cli_and_standalone_examples(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = contract_acceptance.run(Path(tmp) / "acceptance")
            self.assertEqual(result["M3"], [0, 4])
            self.assertEqual(result["M8"], [4, 4])
            self.assertEqual(result["M9"], [3, 3])
            self.assertEqual(result["policy"]["changed_targets"], 3)
            self.assertEqual(result["calls"]["plugin:1"], 3)
            self.assertEqual(result["calls"]["sample:0"], 3)
