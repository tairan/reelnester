"""Language-scoped TMDB metadata and poster snapshots, also validated on import."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import subprocess
from urllib import request

from .io import write_text
from .metadata_files import regular, unique_keys
from .providers import ProviderError, Store, _require, cache_name

_MAX_RESPONSE = 4 * 1024 * 1024
_MAX_CACHE = 8 * 1024 * 1024
_VERSION = "metadata-v1"
_ENDPOINTS = {"movie": "movie", "tvshow": "tv", "season": "tv", "collection": "collection"}
_TEXT_LIMITS = {"title": 1024, "originaltitle": 1024, "plot": 64 * 1024, "year": 4}
_KEYS = {
    "kind",
    "id",
    "season",
    "language",
    "source",
    "fields",
    "members",
    "poster",
    "poster_sha256",
    "poster_path",
}
_SCAN_END = re.compile(rb"\xff(?![\x00\xd0-\xd7])")


def _id(value):
    return type(value) is int and 0 < value < 10**12


def _identity(kind, ident, season, language):
    _require(type(kind) is str and kind in _ENDPOINTS and _id(ident), "invalid metadata identity")
    _require(
        type(season) is int and 0 <= season <= 999 if kind == "season" else season is None,
        "invalid metadata season",
    )
    _require(
        type(language) is str and re.fullmatch("[a-z]{2}-[A-Z]{2}", language),
        "invalid metadata language",
    )


def _poster_path(path):
    _require(
        type(path) is str and re.fullmatch(r"/[A-Za-z0-9_-]{1,128}\.jpg", path),
        "invalid TMDB poster path",
    )


def _jpeg(data):
    """Inspect frame and scan boundaries. The exporter does the full pixel decode."""
    _require(data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"), "invalid JPEG")
    pos, end = 2, len(data) - 2
    components = scans = 0
    while pos < end:
        _require(data[pos] == 0xFF, "invalid JPEG marker")
        while pos < end and data[pos] == 0xFF:
            pos += 1
        _require(pos + 3 <= end, "short JPEG marker")
        marker = data[pos]
        length = int.from_bytes(data[pos + 1 : pos + 3], "big")
        start, pos = pos + 3, pos + 1 + length
        _require(length >= 2 and pos <= end, "invalid JPEG segment")
        if marker in (0xC0, 0xC1, 0xC2):
            _require(not components and length >= 8 and data[start] == 8, "invalid JPEG frame")
            height = int.from_bytes(data[start + 1 : start + 3], "big")
            width = int.from_bytes(data[start + 3 : start + 5], "big")
            components = data[start + 5]
            _require(components in (1, 3, 4) and length == 8 + 3 * components, "invalid JPEG components")
            _require(
                0 < width <= 8192 and 0 < height <= 8192 and width * height <= 32_000_000,
                "invalid JPEG dimensions",
            )
        elif marker == 0xDA:
            _require(
                length >= 6 and 0 < data[start] <= components and length == 6 + 2 * data[start],
                "invalid JPEG scan",
            )
            boundary = _SCAN_END.search(data, pos)
            _require(boundary and boundary.start() > pos, "empty JPEG scan")
            pos = boundary.start()
            scans += 1
        else:
            _require(
                marker in (0xC4, 0xDB, 0xDD, 0xFE) or 0xE0 <= marker <= 0xEF, "unsupported JPEG marker"
            )
    _require(scans, "missing JPEG scan")


def validate(record):
    """Accept only complete normalized snapshots, including synthetic offline input."""
    _require(type(record) is dict and record.keys() == _KEYS, "invalid metadata record")
    kind = record["kind"]
    _identity(kind, record["id"], record["season"], record["language"])
    source = record["source"]
    _require(type(source) is str and source in ("tmdb", "synthetic"), "invalid metadata source")
    fields = record["fields"]
    _require(
        type(fields) is dict and "title" in fields and fields.keys() <= _TEXT_LIMITS.keys(),
        "invalid metadata fields",
    )
    for field, value in fields.items():
        _require(
            type(value) is str
            and len(value) <= _TEXT_LIMITS[field]
            and value.strip()
            and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]|://", value),
            "invalid metadata text",
        )
    if "year" in fields:
        _require(re.fullmatch("[0-9]{4}", fields["year"]), "invalid metadata year")
    members = record["members"]
    _require(
        type(members) is list
        and len(members) <= 4096
        and bool(members) == (kind == "collection")
        and all(map(_id, members))
        and len(set(members)) == len(members),
        "invalid collection members",
    )
    encoded, digest, path = record["poster"], record["poster_sha256"], record["poster_path"]
    _require(all(type(x) is str for x in (encoded, digest, path)), "invalid poster")
    if not encoded:
        _require(not path and not digest, "incomplete poster")
        return
    if source == "tmdb":
        _poster_path(path)
    else:
        _require(not path, "unexpected synthetic poster path")
    _require(len(encoded) <= 4 * ((_MAX_RESPONSE + 2) // 3), "poster too large")
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise ProviderError("invalid poster encoding") from None
    _require(
        len(data) <= _MAX_RESPONSE and hashlib.sha256(data).hexdigest() == digest,
        "poster size or digest mismatch",
    )
    _jpeg(data)


def _bounded(response):
    data = response.read(_MAX_RESPONSE + 1)
    _require(len(data) <= _MAX_RESPONSE, "metadata response too large")
    return data


def _decode(data):
    try:
        return json.loads(data, object_pairs_hook=unique_keys)
    except RecursionError:
        raise ProviderError("invalid nested metadata") from None


class Sources(Store):
    """Use an isolated snapshot cache and the planner's per-run request policy."""

    def __init__(self, offline, cache_dir, *, sops_file=None, check_poster=None):
        super().__init__(offline, cache_dir, sops_file=sops_file)
        self._check_poster = check_poster

    def record(self, kind, ident, season, language):
        _identity(kind, ident, season, language)
        return self._get(_VERSION, kind, ident, season, language)

    def _load(self, key):
        if key[0] != _VERSION:
            return super()._load(key)
        path = self.cache_dir / cache_name(key)
        if path.is_symlink() or path.exists():
            row = _decode(regular(path, _MAX_CACHE))
            _require(
                type(row) is dict
                and row.keys() == {"key", "value"}
                and cache_name(row["key"]) == path.name,
                "metadata cache key mismatch",
            )
            record = row["value"]
            validate(record)
            _require(
                record["source"] == "tmdb"
                and tuple(record[f] for f in ("kind", "id", "season", "language")) == key[1:],
                "metadata cache identity mismatch",
            )
            with self._mutex:
                self._stats["hit"] += 1
            return record
        if self.offline:
            raise ProviderError("offline cache miss: metadata")
        record = self._fetch(*key[1:])
        validate(record)
        if record["poster"] and self._check_poster is not None:
            try:
                self._check_poster(record)
            except (OSError, ValueError, subprocess.SubprocessError):
                raise ProviderError("poster JPEG verification unavailable or failed") from None
        text = json.dumps({"key": key, "value": record}, ensure_ascii=False) + "\n"
        _require(len(text.encode()) <= _MAX_CACHE, "metadata record too large")
        write_text(path, text)
        return record

    def _fetch(self, kind, ident, season, language):
        path = f"{_ENDPOINTS[kind]}/{ident}"
        if kind == "season":
            path += f"/season/{season}"
        row = self._json(
            "tmdb", path, language=language, reader=lambda response: _decode(_bounded(response))
        )
        _require(type(row) is dict and _id(row["id"]), "invalid TMDB response")
        if kind == "season":
            # The endpoint binds the parent series. TMDB's response id is the season's own ID.
            _require(
                type(row["season_number"]) is int and row["season_number"] == season,
                "TMDB season mismatch",
            )
        else:
            _require(row["id"] == ident, "TMDB ID mismatch")
        name = "title" if kind == "movie" else "name"
        fields = {"title": row[name]}
        for field, key in (("originaltitle", "original_" + name), ("plot", "overview")):
            if row.get(key) not in (None, ""):
                fields[field] = row[key]
        date_key = {"movie": "release_date", "tvshow": "first_air_date", "season": "air_date"}.get(kind)
        if date_key and row.get(date_key) not in (None, ""):
            _require(type(row[date_key]) is str, "invalid TMDB date")
            fields["year"] = row[date_key][:4]
        members = []
        if kind == "collection":
            _require(type(row["parts"]) is list, "invalid TMDB collection")
            members = [part["id"] for part in row["parts"]]
        record = dict(
            kind=kind,
            id=ident,
            season=season,
            language=language,
            source="tmdb",
            fields=fields,
            members=members,
            poster="",
            poster_path="",
            poster_sha256="",
        )
        poster = row.get("poster_path")
        # Reject reflected credentials before contacting the separate image origin or persisting data.
        if self._token and any(type(x) is str and self._token in x for x in (*fields.values(), poster)):
            raise ProviderError("invalid TMDB response")
        if poster not in (None, ""):
            validate(record)
            _poster_path(poster)
            image = request.Request("https://image.tmdb.org/t/p/w500" + poster)
            data = self._request("tmdb", image, _bounded)
            record.update(
                poster_path=poster,
                poster=base64.b64encode(data).decode(),
                poster_sha256=hashlib.sha256(data).hexdigest(),
            )
        return record
