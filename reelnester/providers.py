"""Read-through, replayable metadata providers for the incremental planner."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
import unicodedata
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from types import MappingProxyType
from urllib import error, parse, request

from .io import read, write

ROOTS = {
    "tmdb": "https://api.themoviedb.org/3/",
    "tvmaze": "https://api.tvmaze.com/",
    "cinemeta": "https://v3-cinemeta.strem.io/",
}
INTERVALS = {"tmdb": 0.16, "tvmaze": 0.6, "cinemeta": 0.9}


class NoRedirect(request.HTTPRedirectHandler):
    """Never forward an authenticated request to a redirect target."""

    def redirect_request(self, *args):
        return None


def cache_name(key):
    return hashlib.sha256(json.dumps(key).encode()).hexdigest() + ".json"


class ProviderError(RuntimeError):
    """A failed query is unavailable evidence, never an empty candidate list."""


def _title(title):
    text = unicodedata.normalize("NFC", title).strip()
    if (
        not text
        or len(text) > 140
        or re.search(
            r"[\\/\x00-\x1f]|://|www\.|@|\.(?:mkv|mp4|mov|avi|srt|nfo|ass|ts|m2ts|iso|webm)\b"
            r"|\b(?:720p|1080p|2160p|WEB-DL|BDRip|S\d{1,2}E\d{1,3})\b",
            text,
            re.IGNORECASE,
        )
    ):
        raise ProviderError("expected only a cleaned public title")
    # Old first-page keys preserve intentional internal spaces in a title.
    return text


def _kind(kind):
    if kind not in ("movie", "tv"):
        raise ProviderError("unknown media kind")
    return kind


def _number(n, minimum=1):
    if type(n) is not int or n < minimum:
        raise ProviderError("invalid numeric parameter")
    return n


def _array(items):
    if not isinstance(items, list):
        raise ProviderError("expected a result list")
    return items


def _year(value):
    year = str(value or "")[:4]
    return year if re.fullmatch("[0-9]{4}", year) else ""


def _require(ok, message="invalid provider data"):
    if not ok:
        raise ProviderError(message)


def _validate(key, value):
    """Check the same normalized records on the network and both cache paths."""
    op, first, second, *_ = key
    if op == "season":
        ids, numbers = set(), set()
        for item in _array(value):
            episode_id, number = _number(item["id"]), _number(item["episode"])
            _require(_number(item["season"], 0) == second, "TMDB season mismatch")
            _require(episode_id not in ids and number not in numbers, "duplicate TMDB episode")
            _require(all(isinstance(item[k], str) for k in ("name", "en", "year", "air_date")))
            _require(item["year"] == _year(item["air_date"]))
            _number(item["runtime"], 0)
            ids.add(episode_id)
            numbers.add(number)
        return

    kind = first if op in {"search", "detail"} else second
    if op == "search":
        _number(value["pages"], 0)
        items = _array(value["items"])
    elif op == "detail":
        _require(value["id"] == second, "TMDB ID mismatch")
        _require(isinstance(value["en"], str) and isinstance(value["seasons"], dict))
        _require(kind == "tv" or not value["seasons"])
        for num, count in value["seasons"].items():
            _require(re.fullmatch("[0-9]+", num))
            _number(count, 0)
        if "tvdb" in value:
            _number(value["tvdb"])
        _number(value["runtime"], 0)
        items = [value]
    else:
        items = _array(value)
    for item in items:
        _require(item["kind"] == kind, "provider media kind mismatch")
        _require(isinstance(item["name"], str) and item["name"].strip())
        _require(isinstance(item["year"], str) and item["year"] == _year(item["year"]))
        if op == "web":
            source = "tvmaze" if kind == "tv" and first.isascii() else "cinemeta"
            _require(item["source"] == source and item["url"].startswith("https://"))
        else:
            _number(item["id"])
            _require(isinstance(item["original"], str))
        if op in {"detail", "web"}:
            _require(all(isinstance(name, str) for name in _array(item["aliases"])))
            _require(re.fullmatch(r"(?:tt[0-9]+)?", item["imdb"]))


def _basic(kind, row):
    name = row.get("title") or row.get("name")
    if not name:
        raise ProviderError("TMDB item without title")
    return {
        "id": _number(row["id"]),
        "kind": kind,
        "name": name,
        "original": row.get("original_title") or row.get("original_name") or "",
        "year": _year(row.get("release_date") or row.get("first_air_date")),
    }


def _details(kind, row):
    item = _basic(kind, row)
    aliases = [item["name"], item["original"]]
    en = item["original"] if row.get("original_language") == "en" else ""
    for tr in row["translations"]["translations"]:
        data = tr["data"]
        title = data.get("name") or data.get("title")
        language = tr.get("iso_639_1")
        if title and language in {"en", "zh"}:
            aliases.append(title)
            if language == "en" and (not en or tr.get("iso_3166_1") == "US"):
                en = title
    for a in row["alternative_titles"]["titles" if kind == "movie" else "results"]:
        if a.get("title") and a.get("iso_3166_1") in {"CN", "TW", "HK", "SG", "US", "GB", "CA", "AU"}:
            aliases.append(a["title"])
    seasons = {}
    if kind == "tv":
        for season in _array(row["seasons"]):
            number = str(_number(season["season_number"], 0))
            if number in seasons:
                raise ProviderError("duplicate TMDB season")
            seasons[number] = _number(season["episode_count"], 0)
    if (tvdb := row["external_ids"].get("tvdb_id")) is not None:
        item["tvdb"] = _number(tvdb)
    return dict(
        item,
        aliases=list(dict.fromkeys(filter(None, aliases))),
        en=en,
        imdb=row["external_ids"].get("imdb_id") or row.get("imdb_id") or "",
        seasons=seasons,
        runtime=row.get("runtime") or (row.get("episode_run_time") or [0])[0],
        language=row.get("original_language") or "",
    )


def _delay(retry_after, attempt):
    try:
        if retry_after is not None:
            return max(
                0,
                int(retry_after)
                if retry_after.isdigit()
                else parsedate_to_datetime(retry_after).timestamp() - time.time(),
            )
    except (TypeError, ValueError, OverflowError):
        pass
    return 2 ** (attempt + 1)


class Store:
    """Per-run memoization. Instantiate a new store to retry failed keys."""

    def __init__(
        self,
        offline: bool,
        cache_dir: Path,
        *,
        legacy_dir: Path | None = None,
        sops_file: Path | None = None,
        replay_errors: dict | None = None,
    ):
        self.offline = offline
        self._replay_errors = dict(replay_errors or {}) if offline else {}
        self.cache_dir = Path(cache_dir)
        self.legacy_dir = Path(legacy_dir) if legacy_dir is not None else None
        self.sops_file = Path(sops_file) if sops_file is not None else None
        self._stats = Counter()
        self._mutex = threading.Lock()
        self._requests = {}
        self._next = {k: 0.0 for k in ROOTS}
        self._token = None

    @property
    def stats(self):
        """Independent snapshot of completed cache hits, requests and failures."""
        with self._mutex:
            return MappingProxyType(self._stats.copy())

    def queries(self):
        """Canonical completed requests mapped to None or a sanitized diagnostic."""
        with self._mutex:
            result = {}
            for key, future in sorted(self._requests.items()):
                if future.done():
                    error = future.exception()
                    if isinstance(error, ProviderError):
                        result[key] = str(error)
                    else:
                        result[key] = "provider interrupted" if error else None
            return result

    def _credential(self):
        with self._mutex:
            if self._token is None:
                if self.sops_file is None:
                    self._token = os.environ.get("TMDB_ACCESS_TOKEN", "").strip()
                else:
                    try:
                        self._token = (
                            subprocess.check_output(
                                [
                                    "sops",
                                    "decrypt",
                                    "--extract",
                                    '["themoviedb"]["access_token"]',
                                    str(self.sops_file.resolve()),
                                ],
                                stderr=subprocess.DEVNULL,
                            )
                            .decode()
                            .strip()
                        )
                    except (OSError, subprocess.SubprocessError, UnicodeError):
                        self._token = ""
            if (
                not self._token
                or not self._token.isascii()
                or not self._token.isprintable()
                or " " in self._token
            ):
                raise ProviderError("TMDB credential unavailable")
            return self._token

    def _gate(self, source):
        while True:
            with self._mutex:
                now = time.monotonic()
                wait = self._next[source] - now
                if wait <= 0:
                    self._next[source] = now + INTERVALS[source]
                    self._stats[source] += 1
                    return
            if wait > 60:
                raise ProviderError(source + " paused after rate limit")
            time.sleep(wait)

    def _json(self, source, path, *, reader=json.load, **params):
        # All paths are assembled here or from validated IDs, never from a response URL.
        headers = {"User-Agent": "ReelNester/0.2 (personal title reconciliation)"}
        if source == "tmdb":
            headers["Authorization"] = "Bearer " + self._credential()
        url = ROOTS[source] + path + ("?" + parse.urlencode(params) if params else "")
        return self._request(source, request.Request(url, headers=headers), reader)

    def _request(self, source, req, reader):
        """Share pacing, retry and redirect policy with unauthenticated image requests."""
        for attempt in range(3):
            self._gate(source)
            delay = 2 ** (attempt + 1)
            try:
                with request.build_opener(NoRedirect).open(req, timeout=15) as response:
                    data = reader(response)
                if isinstance(data, dict) and (data.get("success") is False or data.get("error")):
                    raise ProviderError(source + " rejected request")
                return data
            except error.HTTPError as e:
                e.close()
                if e.code != 429 and e.code < 500:
                    raise ProviderError(f"{source} HTTP {e.code}") from None
                reason = f"HTTP {e.code}"
                delay = _delay(e.headers.get("Retry-After"), attempt)
                with self._mutex:
                    self._next[source] = max(self._next[source], time.monotonic() + delay)
            except (OSError, ValueError, HTTPException) as e:
                reason = type(e).__name__
            if attempt < 2 and delay <= 60:
                time.sleep(delay)
            else:
                break
        raise ProviderError(f"{source} unavailable ({reason})")

    def _legacy(self, key):
        if self.legacy_dir is None or key[0] != "search":
            return None
        _, kind, title, year, page = key
        if page != 1 or (kind == "tv" and year):
            return None
        old = [kind, title] + ([year] if year else [])
        path = self.legacy_dir / cache_name(old)
        if path.is_file():
            raw = read(path)
            if (
                raw.get("key") == old
                and isinstance(raw.get("pages"), int)
                and isinstance(raw.get("items"), list)
            ):
                return {"items": raw["items"], "pages": raw["pages"]}
        return None

    def _load(self, key):
        if key in self._replay_errors:
            raise ProviderError(self._replay_errors[key])
        path = self.cache_dir / cache_name(key)
        if path.is_file():
            row = read(path)
            if row["key"] != list(key):
                raise ProviderError("cache key mismatch")
            _validate(key, row["value"])
            with self._mutex:
                self._stats["hit"] += 1
            return row["value"]
        value = self._legacy(key)
        if value is not None:
            _validate(key, value)
            with self._mutex:
                self._stats["legacy"] += 1
        elif self.offline:
            raise ProviderError("offline cache miss: " + key[0])
        else:
            value = getattr(self, "_" + key[0])(*key[1:])
            _validate(key, value)
        if not self.offline:
            write(path, {"key": key, "value": value})
        return value

    def _get(self, *key):
        with self._mutex:
            future = self._requests.get(key)
            if future is None:
                future = self._requests[key] = Future()
                owner = True
            else:
                owner = False
        if owner:
            try:
                future.set_result(self._load(key))
            except (ProviderError, OSError, ValueError, AttributeError, TypeError, LookupError) as e:
                with self._mutex:
                    self._stats["failed"] += 1
                future.set_exception(
                    e
                    if isinstance(e, ProviderError)
                    else ProviderError(key[0] + " invalid response or cache")
                )
            except BaseException as e:
                # Don't strand other workers waiting on the same key.
                future.set_exception(e)
                raise
        return future.result()

    def prefetch(self, keys, workers=4):
        def run(key):
            method, *args = key
            if method not in {"search", "web", "detail", "season", "find"}:
                raise ValueError("unknown request")
            try:
                getattr(self, method)(*args)
            except ProviderError as e:
                return key, str(e)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            return dict(filter(None, pool.map(run, dict.fromkeys(keys))))

    def search(self, kind, title, year="", page=1):
        year = str(year or "")
        if year and not re.fullmatch("[0-9]{4}", year):
            raise ProviderError("invalid year")
        return self._get("search", _kind(kind), _title(title), year, _number(page))

    def _search(self, kind, title, year, page):
        params = {"query": title, "language": "zh-CN", "page": page}
        if year:
            params["primary_release_year" if kind == "movie" else "first_air_date_year"] = year
        data = self._json("tmdb", "search/" + kind, **params)
        if data["page"] != page:
            raise ProviderError("TMDB page mismatch")
        return {
            "pages": _number(data["total_pages"], 0),
            "items": [_basic(kind, r) for r in _array(data["results"])],
        }

    def detail(self, kind, id):
        return self._get("detail", _kind(kind), _number(id))

    def _detail(self, kind, ident):
        row = self._json(
            "tmdb",
            f"{kind}/{ident}",
            language="zh-CN",
            append_to_response="alternative_titles,external_ids,translations",
        )
        if row["id"] != ident:
            raise ProviderError("TMDB ID mismatch")
        return _details(kind, row)

    def find(self, imdb, kind):
        if not re.fullmatch(r"tt[0-9]+", imdb):
            raise ProviderError("invalid IMDb ID")
        return self._get("find", imdb, _kind(kind))

    def _find(self, imdb, kind):
        data = self._json("tmdb", "find/" + imdb, external_source="imdb_id", language="zh-CN")
        return [_basic(kind, r) for r in _array(data[kind + "_results"])]

    def season(self, id, number):
        return self._get("season", _number(id), _number(number, 0))

    def _season(self, ident, number):
        path = f"tv/{ident}/season/{number}"
        zh, en = [self._json("tmdb", path, language=lang) for lang in ("zh-CN", "en-US")]
        if zh["season_number"] != number or en["season_number"] != number or zh["id"] != en["id"]:
            raise ProviderError("TMDB season mismatch")

        def order(season):
            entries = _array(season["episodes"])
            numbers = {i["id"]: i["episode_number"] for i in entries}
            if len(numbers) != len(entries) or len(set(numbers.values())) != len(entries):
                raise ProviderError("duplicate TMDB episode")
            return numbers

        if order(zh) != order(en):
            raise ProviderError("TMDB episode mismatch")
        names = {i["id"]: i["name"] for i in en["episodes"]}
        return [
            {
                "id": i["id"],
                "season": number,
                "episode": i["episode_number"],
                "name": i["name"],
                "en": names[i["id"]],
                "air_date": i.get("air_date") or "",
                "year": _year(i.get("air_date")),
                "runtime": i.get("runtime") or 0,
            }
            for i in zh["episodes"]
        ]

    def web(self, title, kind):
        return self._get("web", _title(title), _kind(kind))

    def _web(self, title, kind):
        if kind == "tv" and title.isascii():
            hits = _array(self._json("tvmaze", "search/shows", q=title))
            return [
                {
                    "source": "tvmaze",
                    "url": s["url"],
                    "kind": kind,
                    "name": s["name"],
                    "year": _year(s.get("premiered")),
                    "aliases": [],
                    "imdb": (s.get("externals") or {}).get("imdb") or "",
                    "tmdb": None,
                }
                for s in (hit["show"] for hit in hits)
            ]
        catalog = "series" if kind == "tv" else "movie"
        path = f"catalog/{catalog}/top/search={parse.quote(title, safe='')}.json"
        hits = _array(self._json("cinemeta", path)["metas"])
        return [
            {
                "source": "cinemeta",
                "url": ROOTS["cinemeta"] + path,
                "kind": kind,
                "name": s["name"],
                "year": _year(s.get("releaseInfo")),
                "aliases": [],
                "imdb": s.get("imdb_id") or "",
                "tmdb": None,
            }
            for s in hits
            if s["type"] == catalog
        ]
