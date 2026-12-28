"""Synthetic loopback servers. No media libraries or external accounts."""

import io
import json
import os
import ssl
import unittest
from base64 import b64encode
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import patch

from reelnester import server_protocol


def entry(kind, url, **options):
    values = dict(name=kind, kind=kind, url=url)
    if kind == "kodi":
        values.update(username="viewer", password_env="RN_FAKE")
    else:
        values.update(token_env="RN_FAKE")
    if kind == "plex":
        values.update(section=7)
    values.update(options)
    return "[[servers]]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in values.items())


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.file = Path(self.enterContext(TemporaryDirectory())) / "servers.toml"

    def parse(self, text):
        self.file.write_text(text)
        return server_protocol.servers(self.file)

    def test_static_validation_and_scope_identity(self):
        with patch("os.getenv", side_effect=AssertionError("read credentials during preview")):
            (original,) = self.parse(entry("plex", "https://Library.example:443/"))
            (rotated,) = self.parse(
                entry("plex", "https://library.example", token_env="RN_OTHER", name="main-2")
            )
            self.assertEqual(original.fingerprint, rotated.fingerprint)
            targets = self.parse(
                entry("plex", "https://library.example", section=9)
                + entry("plex", "https://library.example:8443", name="backup")
                + entry("emby", "https://library.example")
                + entry("jellyfin", "https://library.example")
                + entry("kodi", "http://[::1]:8080/")
            )
        self.assertEqual(len({s.fingerprint for s in (*targets, original)}), 6)
        self.assertNotIn("library.example", repr(targets))
        self.assertNotIn("viewer", repr(targets))
        self.assertNotIn("RN_FAKE", repr(targets))

    def test_closed_schema_and_redacted_errors(self):
        origin = "https://hidden.example"
        valid = entry("plex", origin)
        for text in (
            "",
            "servers = []",
            "servers = [1]",
            "servers = 'hidden'",
            "hidden = 1\n" + valid,
            'hidden = "hidden"\nhidden = "hidden"',
            valid + 'token = "hidden"',
            valid + 'path = "hidden"',
            valid.replace('token_env = "RN_FAKE"', ""),
            valid + entry("plex", origin, section=8),
            valid + entry("plex", origin + ":443/", name="alias"),
            entry("unknown", origin),
            entry("plex", origin, name="../hidden"),
            entry("plex", origin, token_env="hidden\nKEY"),
            entry("jellyfin", origin, section=1),
            entry("kodi", origin, username="viewer:hidden"),
            entry("kodi", origin, token_env="RN_FAKE"),
            *(entry("plex", origin, section=v) for v in (0, -1, True, "1", [])),
        ):
            with self.subTest(text=text), self.assertRaises(ValueError) as error:
                self.parse(text)
            self.assertNotIn("hidden", str(error.exception))

    def test_only_explicit_origins_and_plaintext_loopback_ips(self):
        for bad in (
            "http://library.example",
            "http://127.0.0.1.example",
            "http://192.0.2.8",
            "http://[2001:db8::1]",
            "http://127.0.0.1:0",
            "https://hidden:token@library.example",
            "https://library.example/?key=hidden",
            "https://library.example#hidden",
            "https://library.example/path",
            "https://library.example\n",
            "https://[::1]extra",
            "https://:8443",
            "https://library.example:65536",
            "ftp://library.example",
        ):
            with self.subTest(url=bad), self.assertRaises(ValueError) as error:
                self.parse(entry("emby", bad))
            self.assertNotIn("hidden", str(error.exception))

    def test_invalid_or_oversized_toml_omits_local_paths(self):
        for data in (None, b"\xff", entry("plex", "https://library.example").encode() + b" " * 65536):
            if data is not None:
                self.file.write_bytes(data)
            with self.assertRaises(ValueError) as error:
                server_protocol.servers(self.file)
            self.assertNotIn(str(self.file), str(error.exception))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.requests.append((self.path, self.headers, data))
        code, body = self.server.reply
        if code is None:
            self.server.release.wait(2)
            return
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        if code == 307:
            self.send_header("Location", "/redirected")
        self.end_headers()
        self.wfile.write(body)


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.file = Path(self.enterContext(TemporaryDirectory())) / "servers.toml"
        self.http = self.enterContext(HTTPServer(("127.0.0.1", 0), Handler))
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        self.http.requests = []
        self.http.release = Event()
        thread = Thread(target=self.http.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.http.shutdown)
        self.addCleanup(self.http.release.set)
        self.enterContext(patch.dict(os.environ, {"RN_FAKE": "sample-key"}, clear=True))

    def target(self, kind):
        self.file.write_text(entry(kind, self.url))
        return server_protocol.servers(self.file)[0]

    def test_four_protocols_without_query_data_or_proxy(self):
        os.environ["http_proxy"] = self.url
        for kind, path, header, auth, status in (
            ("plex", "/library/sections/7/refresh", "X-Plex-Token", "sample-key", 200),
            ("jellyfin", "/Library/Refresh", "Authorization", 'MediaBrowser Token="sample-key"', 204),
            ("emby", "/emby/Library/Refresh", "X-Emby-Token", "sample-key", 200),
            (
                "kodi",
                "/jsonrpc",
                "Authorization",
                "Basic " + b64encode(b"viewer:sample-key").decode(),
                200,
            ),
        ):
            with self.subTest(kind=kind):
                self.http.reply = (
                    status,
                    b'{"jsonrpc":"2.0","id":1,"result":"OK"}' if kind == "kodi" else b"",
                )
                self.assertEqual(server_protocol.send(self.target(kind)), "accepted")
                route, headers, data = self.http.requests[-1]
                self.assertEqual(route, path)
                self.assertEqual(headers[header], auth)
                if kind == "kodi":
                    self.assertEqual(headers["Content-Type"], "application/json")
                    self.assertEqual(
                        json.loads(data),
                        dict(
                            jsonrpc="2.0",
                            method="VideoLibrary.Scan",
                            params={"showdialogs": False},
                            id=1,
                        ),
                    )
                else:
                    self.assertEqual(data, b"")
        self.assertEqual(len(self.http.requests), 4)

    def test_missing_or_malformed_credentials_are_never_sent(self):
        target = self.target("jellyfin")
        del os.environ["RN_FAKE"]
        self.assertEqual(server_protocol.send(target), "failed")
        for invalid in ("", "bad\r\nheader", 'bad", Token="bad', "bad value"):
            os.environ["RN_FAKE"] = invalid
            self.assertEqual(server_protocol.send(target), "failed")
        self.assertEqual(self.http.requests, [])
        os.environ["RN_FAKE"] = "rotated"
        self.http.reply = 204, b""
        self.assertEqual(server_protocol.send(target), "accepted")
        self.assertEqual(self.http.requests[0][1]["Authorization"], 'MediaBrowser Token="rotated"')

    def test_certificate_failure_never_falls_back_to_plaintext(self):
        self.file.write_text(entry("plex", self.url.replace("http:", "https:")))
        (target,) = server_protocol.servers(self.file)
        self.http.reply = 200, b""
        with patch.object(
            server_protocol.HTTPSConnection, "connect", side_effect=ssl.SSLCertVerificationError()
        ) as connect:
            self.assertEqual(server_protocol.send(target), "unknown")
        connect.assert_called_once()
        self.assertEqual(self.http.requests, [])

    def test_no_retry_redirect_or_diagnostics_on_remote_errors(self):
        target = self.target("emby")
        for number, status in enumerate((401, 403, 404, 408, 503, 307, 202, 200), 1):
            self.http.reply = status, b"<html>sample-key</html>"
            with (
                self.subTest(status=status),
                patch.object(server_protocol.HTTPConnection, "debuglevel", 1),
                redirect_stderr(io.StringIO()) as err,
                redirect_stdout(io.StringIO()) as out,
            ):
                expected = "failed" if status in (401, 403, 404) else "unknown"
                self.assertEqual(server_protocol.send(target), expected)
                self.assertEqual(len(self.http.requests), number)
                self.assertEqual(out.getvalue() + err.getvalue(), "")

    def test_jellyfin_requires_a_no_content_receipt(self):
        target = self.target("jellyfin")
        for status, body in ((204, b"wrong endpoint"), (200, b"")):
            self.http.reply = status, body
            self.assertEqual(server_protocol.send(target), "unknown")

    def test_only_jellyfin_and_emby_accept_empty_204(self):
        for kind in ("plex", "kodi", "emby", "jellyfin"):
            with self.subTest(kind=kind):
                target = self.target(kind)
                self.http.reply = 204, b"wrong endpoint"
                self.assertEqual(server_protocol.send(target), "unknown")
                self.http.reply = 204, b""
                expected = "accepted" if kind in ("emby", "jellyfin") else "unknown"
                self.assertEqual(server_protocol.send(target), expected)

    def test_kodi_requires_matching_rpc_receipt(self):
        target = self.target("kodi")
        for body, expected in (
            (b'{"jsonrpc":"2.0","id":1,"error":{"code":-32601,"message":"missing"}}', "failed"),
            (b'{"jsonrpc":"2.0","id":2,"result":"OK"}', "unknown"),
            (b'{"jsonrpc":"2.0","id":true,"result":"OK"}', "unknown"),
            (b'{"jsonrpc":"2.0","id":1,"result":"OK","error":{}}', "unknown"),
            (b'{"jsonrpc":"2.0","id":1,"result":"OK"}' + b" " * 65536, "unknown"),
            (b'{"result":"OK"}', "unknown"),
            (b"[bad", "unknown"),
            (b"\xff", "unknown"),
        ):
            self.http.reply = 200, body
            self.assertEqual(server_protocol.send(target), expected)

    def test_disconnect_and_timeout_are_unknown_without_replay(self):
        self.http.reply = None, b""
        target = self.target("plex")
        with patch.object(server_protocol, "_TIMEOUT", 0.1):
            self.assertEqual(server_protocol.send(target), "unknown")
        self.http.release.set()
        self.assertEqual(server_protocol.send(target), "unknown")
        self.assertEqual(len(self.http.requests), 2)
