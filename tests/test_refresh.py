"""Exercise the public mediator with a real queue and synthetic services."""

import io
import json
import os
import sqlite3
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from http.server import HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from reelnester import arrivals, cli, server_protocol
from tests.arrivals_acceptance import prepare, snapshot
from tests.test_server_protocol import Handler, entry


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.library = self.base / "library"
        self.library.mkdir()
        self.settings, self.policy = prepare(self.base, self.library, "copy")
        self.config = self.base / "config.toml"
        self.servers = self.base / "servers.toml"
        self.db = self.settings.state / "arrivals/queue.sqlite"
        self.folder = self.db.parent
        self.servers.write_text(entry("plex", "https://example.invalid"))
        self.real_send = server_protocol.send
        self.send = self.enterContext(patch.object(server_protocol, "send", return_value="accepted"))
        # Enable the actual transfer after two complete stable observations.
        with patch("time.time_ns", return_value=10**9):
            self.assertEqual(arrivals.command(self.settings, self.policy)["counts"], {"waiting": 1})
        ready = arrivals.command(self.settings, self.policy)
        self.job = ready["groups"][0]["id"]
        self.assertEqual(ready["counts"], {"ready": 1})

    def finish(self):
        done = arrivals.command(self.settings, self.policy, run=True)
        self.assertEqual(done["counts"], {"done": 1})
        self.assertEqual(self.job, done["groups"][0]["id"])
        self.send.assert_not_called()
        return done["groups"][0]

    def invoke(self, *actions, code=0, job=None):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            rc = cli.main(
                [
                    "refresh",
                    "--config",
                    str(self.config),
                    "--policy",
                    str(self.policy),
                    "--servers",
                    str(self.servers),
                    "--job-id",
                    job or self.job,
                    *actions,
                ]
            )
        self.assertEqual(rc, code, err.getvalue() or out.getvalue())
        if code == 2:
            self.assertFalse(out.getvalue())
            return err.getvalue()
        self.assertFalse(err.getvalue())
        return json.loads(out.getvalue())

    def sql(self, query, *args):
        with closing(sqlite3.connect(self.db)) as db, db:
            return db.execute(query, args).fetchall()

    def test_ready_or_unknown_job_cannot_notify(self):
        for job in (self.job, self.job[:8], "0" * 64):
            self.invoke("--send", code=2, job=job)
        self.send.assert_not_called()
        self.assertEqual(list(self.library.iterdir()), [])

    def test_explicit_group_read_is_approved_before_copy_and_rechecked_before_refresh(self):
        self.library.chmod(0o2750)
        gid = self.library.stat().st_gid
        self.policy.write_text(self.policy.read_text() + f"copy_read_gid={gid}\n")
        ready = arrivals.command(self.settings, self.policy)["groups"][0]
        self.assertEqual(ready["copy_read_gid"], gid)
        self.assertNotEqual(ready["id"], self.job)
        self.job = ready["id"]
        receipt = self.finish()
        outputs = [self.library / item["dst"] for item in receipt["items"]]
        self.assertTrue(all(p.stat().st_mode & 0o777 == 0o640 for p in outputs))
        self.assertTrue(self.invoke("--send")["ok"])
        self.send.assert_called_once()
        outputs[0].chmod(0o600)
        self.invoke("--send", code=2)
        self.send.assert_called_once()

    def test_only_explicit_copy_can_publish_to_a_numeric_group(self):
        options = self.policy.read_text()
        for mode, value in (
            ("copy", "true"),
            ("copy", "-1"),
            ("copy", '"55"'),
            ("copy", "4294967295"),
            ("hardlink", "55"),
            ("move", "55"),
            ("auto", "55"),
        ):
            with self.subTest(mode=mode, value=value):
                text = options.replace('"copy"', f'"{mode}"').replace("seeding=true", "seeding=false")
                self.policy.write_text(text + f"copy_read_gid={value}\n")
                with self.assertRaisesRegex(ValueError, "copy_read_gid"):
                    arrivals.command(self.settings, self.policy, run=True)
        self.assertEqual(list(self.library.iterdir()), [])

    def test_busy_or_incomplete_delivery_blocks_even_another_finished_job(self):
        self.finish()
        with arrivals._exclusive(self.folder) as acquired:
            self.assertTrue(acquired)
            self.assertIn("busy", self.invoke("--send", code=2))
        self.sql("INSERT INTO jobs VALUES('other','other','transferring','{}')")
        self.assertIn("interrupted", self.invoke("--send", code=2))
        self.send.assert_not_called()

    def test_job_binding_and_phase_must_agree(self):
        self.finish()
        original = json.loads(self.sql("SELECT body FROM jobs")[0][0])
        for field, value in (
            ("id", "7" * 64),
            ("phase", "removing"),
            ("group", "unrelated"),
            ("root", str(self.base)),
            ("destination", [123, 123]),
        ):
            with self.subTest(field=field):
                self.sql("UPDATE jobs SET body=?", json.dumps({**original, field: value}))
                self.assertIn("receipt", self.invoke("--send", code=2))
        self.sql("UPDATE jobs SET body=?", json.dumps(original))
        self.sql("UPDATE control SET binding='another'")
        self.assertIn("changed", self.invoke("--send", code=2))
        self.send.assert_not_called()

    def test_moved_target_or_symlinked_db_rejected(self):
        self.finish()
        self.library.rename(self.library.with_name("away"))
        self.library.mkdir()
        self.assertIn("changed", self.invoke("--send", code=2))
        backup = self.db.rename(self.db.with_name("away.sqlite"))
        self.db.symlink_to(backup)
        self.assertIn("unsafe", self.invoke("--send", code=2))
        self.send.assert_not_called()

    def test_does_not_create_a_queue_or_notification_table_on_preview(self):
        self.finish()
        before = snapshot(self.folder)
        response = self.invoke()
        self.assertTrue(response["preview"])
        self.assertEqual(response["servers"][0]["scope"], "section/7")
        self.assertEqual(response["servers"][0]["state"], "pending")
        self.assertEqual(before, snapshot(self.folder))
        self.db.rename(self.db.with_name("away.sqlite"))
        self.assertIn("missing", self.invoke(code=2))
        self.assertFalse(self.db.exists())
        self.send.assert_not_called()

    def test_never_sends_a_checksum_mismatch_or_changed_retry(self):
        group = self.finish()
        job = json.loads(self.sql("SELECT body FROM jobs")[0][0])
        original = job["items"][0]["sha256"]
        job["items"][0]["sha256"] = "4" * 64
        self.sql("UPDATE jobs SET body=?", json.dumps(job))
        self.assertIn("checksum", self.invoke("--send", code=2))
        self.send.assert_not_called()
        job["items"][0]["sha256"] = original
        self.sql("UPDATE jobs SET body=?", json.dumps(job))
        self.send.return_value = "failed"
        self.invoke("--send", code=1)
        path = self.library / group["items"][0]["dst"]
        path.write_bytes(b"changed")
        self.assertIn("changed", self.invoke("--retry", code=2))
        self.send.assert_called_once()

    def test_lock_and_recheck_between_targets(self):
        group = self.finish()
        self.servers.write_text(self.servers.read_text() + entry("emby", "https://example.invalid"))

        def mutate(server):
            with arrivals._exclusive(self.folder) as acquired:
                self.assertFalse(acquired)
            (self.library / group["items"][0]["dst"]).unlink()
            return "accepted"

        self.send.side_effect = mutate
        self.invoke("--send", code=2)
        self.send.assert_called_once()
        self.assertEqual(self.sql("SELECT state FROM refresh"), [("accepted",)])

    def test_retry_is_bound_to_endpoint_and_scope_not_name_or_environment(self):
        self.finish()
        self.invoke("--server", "no-such-server", "--send", code=2)
        self.invoke("--send", "--server", "plex")
        self.servers.write_text(entry("plex", "https://example.invalid", name="backup", token_env="ALT"))
        for action in ("--send", "--retry"):
            self.assertFalse(self.invoke(action)["servers"][0]["attempted"])
        self.servers.write_text(entry("plex", "https://example.invalid", section=8))
        self.assertEqual(self.invoke("--retry", code=1)["servers"][0]["state"], "pending")
        self.send.assert_called_once()
        self.invoke("--send")
        self.assertEqual(self.send.call_count, 2)

    def test_unknown_outcome_on_crash_requires_explicit_retry(self):
        self.finish()
        self.send.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.invoke("--send")
        self.send.side_effect = None
        response = self.invoke("--send", code=1)["servers"][0]
        self.assertEqual((response["attempts"], response["state"]), (1, "unknown"))
        self.send.assert_called_once()
        self.assertEqual(self.invoke("--retry")["servers"][0]["attempts"], 2)
        self.assertEqual(self.send.call_count, 2)

    def test_review_only_receipt_cannot_trigger_a_scan(self):
        self.finish()
        job = json.loads(self.sql("SELECT body FROM jobs")[0][0])
        for item in job["items"]:
            item["dst"] = "_Review/Duplicates/" + item["dst"]
        self.sql("UPDATE jobs SET body=?", json.dumps(job))
        self.assertIn("no library", self.invoke("--send", code=2))
        self.send.assert_not_called()

    def service(self, kind, status):
        http = self.enterContext(HTTPServer(("127.0.0.1", 0), Handler))
        http.reply = status, b""
        http.requests = []
        thread = Thread(target=http.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(http.shutdown)
        return http, entry(kind, f"http://127.0.0.1:{http.server_port}")

    def test_empty_emby_204_is_a_receipt_not_an_invitation_to_retry(self):
        self.finish()
        server, config = self.service("emby", 204)
        self.servers.write_text(config)
        self.send.side_effect = self.real_send
        with patch.dict(os.environ, RN_FAKE="synthetic-only"):
            self.assertEqual(self.invoke("--send")["servers"][0]["state"], "accepted")
            for flag in ("--retry", "--send"):
                self.assertFalse(self.invoke(flag)["servers"][0]["attempted"])
        self.assertEqual([r[0] for r in server.requests], ["/emby/Library/Refresh"])

    def test_real_cli_one_failure_and_one_acceptance_do_not_repeat_file_changes(self):
        self.finish()
        roots = [self.library, self.base / "intake"]
        before = [snapshot(root) for root in roots]
        jobs = self.sql("SELECT * FROM jobs")
        plex, left = self.service("plex", 200)
        jellyfin, right = self.service("jellyfin", 401)
        self.servers.write_text(left + right)
        self.send.side_effect = self.real_send
        with (
            patch.dict(os.environ, RN_FAKE="synthetic-only"),
            patch.object(arrivals, "command", side_effect=AssertionError("transfer rerun")),
        ):
            self.invoke()
            self.assertEqual(plex.requests + jellyfin.requests, [])
            result = self.invoke("--send", code=1)
            self.assertEqual([s["state"] for s in result["servers"]], ["accepted", "failed"])
            self.invoke("--send", code=1)
            self.assertEqual([len(plex.requests), len(jellyfin.requests)], [1, 1])
            jellyfin.reply = 204, b""
            result = self.invoke("--retry")
            self.assertEqual([s["attempts"] for s in result["servers"]], [1, 2])
            self.invoke("--retry")
            self.invoke("--send")
        self.assertEqual([r[0] for r in plex.requests], ["/library/sections/7/refresh"])
        self.assertEqual([r[0] for r in jellyfin.requests], ["/Library/Refresh"] * 2)
        self.assertEqual(jobs, self.sql("SELECT * FROM jobs"))
        self.assertEqual(before, [snapshot(root) for root in roots])
        for value in ("RN_FAKE", "synthetic-only", "127.0.0.1"):
            self.assertNotIn(value, str(result))
            self.assertNotIn(value.encode(), self.db.read_bytes())
