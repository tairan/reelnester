"""One explicit library scan per request. Only send() reads credentials."""

import json
import os
import re
import tomllib
from base64 import b64encode
from contextlib import closing
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from ipaddress import ip_address
from pathlib import Path

from .tree import digest, require

_TIMEOUT = 10
_MAX_CONFIG = 65536
_MAX_RESPONSE = 16384
_SUCCESS = {"plex": (200,), "jellyfin": (204,), "emby": (200, 204), "kodi": (200,)}
_FIELDS = {
    "plex": {"token_env", "section"},
    "jellyfin": {"token_env"},
    "emby": {"token_env"},
    "kodi": {"username", "password_env"},
}


@dataclass(frozen=True)
class Server:
    name: str
    kind: str
    origin: tuple[str, str, int] = field(repr=False)
    credential_env: str = field(repr=False)
    section: int | None = None
    username: str = field(default="", repr=False)

    @property
    def fingerprint(self) -> str:
        # A rename or credential rotation must not repeat an accepted scan.
        return digest([self.kind, self.origin, self.section])


def _origin(url):
    match = re.fullmatch(r"(https?)://(\[[0-9a-fA-F:.]+\]|[a-zA-Z0-9.-]+)(?::([0-9]{1,5}))?/?", url)
    require(match, "server URL must be an HTTP(S) origin without credentials or parameters")
    scheme, host, number = match.groups()
    port = int(number) if number else (443 if scheme == "https" else 80)
    require(0 < port <= 65535, "invalid server port")
    if host.startswith("[") or scheme == "http":
        try:
            address = ip_address(host.strip("[]"))
        except ValueError:
            raise ValueError("use a valid IP literal for IPv6 or loopback HTTP") from None
        require((address.version == 6) == host.startswith("["), "invalid IP literal")
        require(scheme == "https" or address.is_loopback, "use HTTPS outside loopback")
        host = str(address)
    else:
        require(
            len(host) <= 253
            and all(
                re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", p)
                for p in host.split(".")
            ),
            "invalid server host",
        )
    return scheme, host.lower(), port


def _server(row):
    require(isinstance(row, dict), "expected server table")
    kind = row.get("kind")
    require(isinstance(kind, str) and kind in _FIELDS, "unknown server kind")
    require(row.keys() == {"name", "kind", "url"} | _FIELDS[kind], "unexpected or missing server key")
    require(all(isinstance(v, str) for k, v in row.items() if k != "section"), "expected string")
    name = row["name"]
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", name), "invalid server name")
    env = row["password_env" if kind == "kodi" else "token_env"]
    require(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env), "invalid server environment variable name")
    section = row.get("section")
    if kind == "plex":
        require(type(section) is int and section > 0, "Plex section must be a positive integer")
    username = row.get("username", "")
    if kind == "kodi":
        require(
            username.strip() and username.isprintable() and ":" not in username, "invalid Kodi username"
        )
    return Server(name, kind, _origin(row["url"]), env, section, username)


def servers(path: Path) -> tuple[Server, ...]:
    """Validate the entire standalone configuration before selecting any destination."""
    try:
        with path.expanduser().open("rb") as stream:
            raw = stream.read(_MAX_CONFIG + 1)
        require(len(raw) <= _MAX_CONFIG, "servers file too large")
        config = tomllib.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RuntimeError):
        raise ValueError("cannot read servers TOML") from None
    rows = config.get("servers")
    require(config.keys() == {"servers"} and isinstance(rows, list) and rows, "expected [[servers]]")
    result = tuple(_server(row) for row in rows)
    require(len({s.name.lower() for s in result}) == len(result), "duplicate server name")
    require(len({s.fingerprint for s in result}) == len(result), "duplicate server destination")
    return result


def _request(server, credential):
    if server.kind == "plex":
        return f"/library/sections/{server.section}/refresh", {"X-Plex-Token": credential}, None
    if server.kind == "jellyfin":
        return "/Library/Refresh", {"Authorization": f'MediaBrowser Token="{credential}"'}, None
    if server.kind == "emby":
        return "/emby/Library/Refresh", {"X-Emby-Token": credential}, None
    basic = b64encode(f"{server.username}:{credential}".encode()).decode("ascii")
    headers = {"Authorization": "Basic " + basic, "Content-Type": "application/json"}
    rpc = dict(jsonrpc="2.0", id=1, method="VideoLibrary.Scan", params={"showdialogs": False})
    return "/jsonrpc", headers, json.dumps(rpc).encode()


def _outcome(kind, response):
    if 400 <= response.status < 500 and response.status != 408:
        return "failed"
    if response.status not in _SUCCESS[kind]:
        return "unknown"
    # http.client never reads a 204 body, even if the peer declared one.
    if response.status == 204 and (
        response.getheader("Content-Length", "0") != "0" or response.getheader("Transfer-Encoding")
    ):
        return "unknown"
    body = response.read(_MAX_RESPONSE + 1)
    if response.length or len(body) > _MAX_RESPONSE:
        return "unknown"
    if kind != "kodi":
        return "unknown" if body else "accepted"
    reply = json.loads(body.decode("utf-8"))
    if (
        not isinstance(reply, dict)
        or reply.get("jsonrpc") != "2.0"
        or type(reply.get("id")) is not int
        or reply["id"] != 1
    ):
        return "unknown"
    if "error" in reply:
        error = reply["error"]
        if (
            "result" not in reply
            and isinstance(error, dict)
            and type(error.get("code")) is int
            and isinstance(error.get("message"), str)
        ):
            return "failed"
        return "unknown"
    return "accepted" if reply.get("result") == "OK" else "unknown"


def send(server: Server) -> str:
    """Send once. A lost response is not evidence that the server rejected a scan."""
    credential = os.getenv(server.credential_env)
    if not credential or len(credential) > 4096 or not credential.isprintable():
        return "failed"
    if server.kind != "kodi" and not re.fullmatch(r"[a-zA-Z0-9._~+/=-]+", credential):
        return "failed"
    path, headers, body = _request(server, credential)
    scheme, host, port = server.origin
    # Direct connections use no proxy, redirects or automatic HTTP retries.
    connection = HTTPSConnection if scheme == "https" else HTTPConnection
    try:
        with closing(connection(host, port, timeout=_TIMEOUT)) as client:
            client.set_debuglevel(0)  # Ignore process-wide HTTP logging of raw headers.
            client.request("POST", path, body, headers)
            with client.getresponse() as response:
                return _outcome(server.kind, response)
    except (HTTPException, OSError, ValueError, RecursionError):
        # HTTP and parser exceptions may contain arbitrary server text.
        return "unknown"
