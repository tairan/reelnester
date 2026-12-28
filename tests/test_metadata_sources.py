"""Synthetic metadata, image and HTTP fixtures. No external requests or credentials."""

import base64
import hashlib
import json
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from reelnester.metadata_sources import Sources, validate
from reelnester.providers import NoRedirect, ProviderError

# A 16x24 solid teal frame encoded with FFmpeg's MJPEG encoder.
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAgAAAQABAAD/2wBDAAgEBAQEBAUFBQUFBQYGBgYGBgYGBgYGBgYHBwcICAgHBwcGBgcH"
    "CAgICAkJCQgICAgJCQoKCgwMCwsODg4RERT/xABNAAEBAAAAAAAAAAAAAAAAAAAABgEBAQEAAAAAAAAAAAAA"
    "AAAAAAUHEAEAAAAAAAAAAAAAAAAAAAAAEQEAAAAAAAAAAAAAAAAAAAAA/8AAEQgAGAAQAwEiAAIRAAMRAP/a"
    "AAwDAQACEQMRAD8AmQFVn4AD/9k="
)
MOVIE = ("movie", 7, None, "zh-CN")


def payload(**row):
    return BytesIO(json.dumps(row).encode())


def poster(data=JPEG):
    return {"poster": base64.b64encode(data).decode(), "poster_sha256": hashlib.sha256(data).hexdigest()}


def synthetic():
    return dict(
        kind="movie",
        id=7,
        season=None,
        language="zh-CN",
        source="synthetic",
        fields={"title": "试片"},
        members=[],
        poster_path="",
        **poster(),
    )


class SourcesTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.cache = Path(temp) / "cache"
        self.enterContext(patch.dict("os.environ", {"TMDB_ACCESS_TOKEN": "FAKE_ENV"}))
        self.secret = self.enterContext(
            patch("reelnester.providers.subprocess.check_output", return_value=b"FAKE_SOPS")
        )
        self.opener = self.enterContext(patch("reelnester.providers.request.build_opener"))
        self.http = self.opener.return_value.open
        self.enterContext(patch.dict("reelnester.providers.INTERVALS", {"tmdb": 0}))
        self.client = Sources(False, self.cache, sops_file=Path(temp) / "fake.yaml")

    def test_movie_and_poster_replay_as_one_record(self):
        self.http.side_effect = [
            payload(
                id=7,
                title="试片",
                original_title="Sample",
                overview="梗概",
                release_date="2026-01-02",
                poster_path="/teal.jpg",
                ignored="https://unused.invalid/",
            ),
            BytesIO(JPEG),
        ]
        record = self.client.record(*MOVIE)
        self.assertEqual(
            record,
            dict(
                synthetic(),
                source="tmdb",
                poster_path="/teal.jpg",
                fields=dict(title="试片", originaltitle="Sample", plot="梗概", year="2026"),
            ),
        )
        self.assertEqual(self.client.record(*MOVIE), record)
        self.assertEqual(self.client.stats["tmdb"], 2)
        api, image = [c.args[0] for c in self.http.call_args_list]
        self.assertEqual(api.full_url, "https://api.themoviedb.org/3/movie/7?language=zh-CN")
        self.assertEqual(api.get_header("Authorization"), "Bearer FAKE_SOPS")
        self.assertEqual(image.full_url, "https://image.tmdb.org/t/p/w500/teal.jpg")
        self.assertFalse(image.has_header("Authorization"))
        self.assertTrue(all(c.args == (NoRedirect,) for c in self.opener.call_args_list))
        (cache,) = self.cache.glob("*.json")
        self.assertNotRegex(cache.read_text(), r"FAKE_|https?://|fake\.yaml")
        offline = Sources(True, self.cache, sops_file=Path("missing.yaml"))
        self.assertEqual(offline.record(*MOVIE), record)
        self.assertEqual(offline.stats["hit"], 1)
        with self.assertRaisesRegex(ProviderError, "offline"):
            offline.record("movie", 7, None, "en-US")
        self.secret.assert_called_once()
        self.assertEqual(self.http.call_count, 2)

    def test_tv_specials_collection_and_languages(self):
        self.http.side_effect = [
            payload(id=7, name="剧", original_name="Show", first_air_date="2024-01-02"),
            payload(id=7, name="Show", overview="", poster_path=None),
            payload(id=95, name="特别篇", season_number=0, air_date="2025-01-02"),
            payload(id=7, name="合集", parts=[{"id": 3}, {"id": 1}]),
        ]
        series = self.client.record("tvshow", 7, None, "zh-CN")
        self.assertEqual(series["fields"], {"title": "剧", "originaltitle": "Show", "year": "2024"})
        english = self.client.record("tvshow", 7, None, "en-US")
        self.assertEqual(english["fields"], {"title": "Show"})
        self.assertEqual([english[k] for k in ("poster", "poster_path", "poster_sha256")], [""] * 3)
        season = self.client.record("season", 7, 0, "zh-CN")
        self.assertEqual((season["id"], season["season"], season["fields"]["year"]), (7, 0, "2025"))
        self.assertEqual(self.client.record("collection", 7, None, "zh-CN")["members"], [3, 1])
        self.assertEqual(
            [c.args[0].selector for c in self.http.call_args_list],
            [
                "/3/tv/7?language=zh-CN",
                "/3/tv/7?language=en-US",
                "/3/tv/7/season/0?language=zh-CN",
                "/3/collection/7?language=zh-CN",
            ],
        )
        self.assertEqual(len(list(self.cache.glob("*.json"))), 4)

    def test_reject_invalid_lookup_before_network(self):
        for args in (
            ("other", 7, None, "zh-CN"),
            ("movie", True, None, "zh-CN"),
            ("movie", 10**12, None, "zh-CN"),
            ("season", 7, False, "zh-CN"),
            ("season", 7, 1000, "zh-CN"),
            ("movie", 7, 0, "zh-CN"),
            ("movie", 7, None, "zh-cn"),
            ("tvshow", 7, None, "en-US&token=bad"),
        ):
            with self.subTest(args=args), self.assertRaises(ProviderError):
                self.client.record(*args)
        self.secret.assert_not_called()
        self.opener.assert_not_called()
        self.assertFalse(self.cache.exists())

    def test_reject_mismatched_responses_before_downloading_or_caching(self):
        for args, row in (
            (MOVIE, dict(id=7.0, title="Wrong type")),
            (MOVIE, dict(id=9, title="Other", poster_path="/other.jpg")),
            (MOVIE, dict(id=7, title="Empty path", poster_path=False)),
            (MOVIE, dict(id=7, title="Unsafe", poster_path="//other.invalid/file.jpg")),
            (MOVIE, dict(id=7, title="Unsafe", poster_path="/%2e%2e.jpg")),
            (MOVIE, dict(id=7, title="Unsafe", poster_path="/pic.jpg?token=bad")),
            (("season", 7, 0, "en-US"), dict(id=9, name="Other", season_number=1)),
            (("season", 7, 0, "en-US"), dict(id=9, name="Other", season_number=False)),
            (("collection", 7, None, "en-US"), dict(id=7, name="Set", parts=[{"id": 1}] * 2)),
        ):
            with self.subTest(row=row):
                self.http.return_value = payload(**row)
                self.http.reset_mock()
                with self.assertRaises(ProviderError):
                    Sources(False, self.cache).record(*args)
                self.http.assert_called_once()
                self.assertFalse(self.cache.exists())

    def test_rate_limit_and_image_retry_share_gate(self):
        self.http.side_effect = [
            HTTPError("https://example.invalid", 429, "FAKE", {"Retry-After": "0"}, None),
            payload(id=7, title="Example", poster_path="/teal.jpg"),
            HTTPError("https://example.invalid", 503, "FAKE", {"Retry-After": "0"}, None),
            BytesIO(JPEG),
        ]
        with patch("reelnester.providers.time.sleep") as sleep:
            record = self.client.record(*MOVIE)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(self.client.stats["tmdb"], 4)
        self.assertEqual(record["poster_sha256"], poster()["poster_sha256"])
        for call in self.http.call_args_list[2:]:
            self.assertFalse(call.args[0].has_header("Authorization"))

    def test_duplicate_identity_in_response_and_cache_is_rejected(self):
        self.http.side_effect = lambda *a, **k: BytesIO(b'{"id":999,"id":7,"title":"Ambiguous"}')
        with patch("reelnester.providers.time.sleep"), self.assertRaises(ProviderError):
            self.client.record(*MOVIE)
        self.assertFalse(self.cache.exists())
        self.http.side_effect = [payload(id=7, title="Example")]
        Sources(False, self.cache).record(*MOVIE)
        (cache,) = self.cache.glob("*.json")
        cache.write_text(cache.read_text().replace('"id": 7', '"id": 999, "id": 7'))
        with self.assertRaises(ProviderError):
            Sources(True, self.cache).record(*MOVIE)

    def test_denied_and_paused_requests_do_not_retry_or_cache(self):
        for code, headers in ((401, {}), (429, {"Retry-After": "120"})):
            client = Sources(False, self.cache)
            self.http.reset_mock()
            self.http.side_effect = HTTPError("https://example.invalid", code, "FAKE", headers, None)
            with patch("reelnester.providers.time.sleep") as sleep:
                with self.assertRaisesRegex(ProviderError, str(code)):
                    client.record(*MOVIE)
                if code == 429:
                    with self.assertRaisesRegex(ProviderError, "paused"):
                        client.record("movie", 10, None, "en-US")
                sleep.assert_not_called()
                self.assertEqual(self.http.call_count, 1)
                self.assertFalse(self.cache.exists())

    def test_redirect_and_exhausted_failures_leave_no_partial_record(self):
        self.http.side_effect = [
            payload(id=7, title="Example", poster_path="/teal.jpg"),
            HTTPError(
                "https://example.invalid", 302, "FAKE", {"Location": "https://other.invalid"}, None
            ),
            *[TimeoutError("FAKE") for _ in range(3)],
            payload(id=7, title="Success"),
        ]
        for _ in range(2):
            with self.assertRaisesRegex(ProviderError, "302"):
                self.client.record(*MOVIE)
        self.assertEqual(self.http.call_count, 2)
        self.assertNotIn("FAKE", str(self.client.queries()))
        with (
            patch("reelnester.providers.time.sleep") as sleep,
            self.assertRaisesRegex(ProviderError, "unavailable"),
        ):
            Sources(False, self.cache).record(*MOVIE)
        self.assertEqual([call.args for call in sleep.call_args_list], [(2,), (4,)])
        self.assertFalse(self.cache.exists())
        self.assertEqual(Sources(False, self.cache).record(*MOVIE)["fields"], {"title": "Success"})

    def test_bounded_reads_and_invalid_image_do_not_populate_cache(self):
        large = b" " * (4 * 1024 * 1024 + 1)
        for responses in (
            [BytesIO(b'{"id":7,"title":"Test"}' + large)],
            [payload(id=7, title="Example", poster_path="/teal.jpg"), BytesIO(JPEG + large)],
            [payload(id=7, title="Example", poster_path="/teal.jpg"), BytesIO(b"not an image")],
        ):
            self.http.side_effect = responses
            with self.assertRaises(ProviderError):
                Sources(False, self.cache).record(*MOVIE)
            self.assertFalse(self.cache.exists())

    def test_invalid_json_retries_without_writing_cache(self):
        self.http.side_effect = [BytesIO(b"not JSON") for _ in range(3)]
        with patch("reelnester.providers.time.sleep"), self.assertRaises(ProviderError):
            self.client.record(*MOVIE)
        self.assertEqual(self.http.call_count, 3)
        self.assertFalse(self.cache.exists())

    def test_failed_poster_check_leaves_nothing_and_next_run_retries(self):
        seen = []

        def check(record):
            seen.append(record["poster_sha256"])
            if len(seen) == 1:
                raise ValueError("decode failed")

        self.http.side_effect = [
            payload(id=7, title="Example", poster_path="/teal.jpg"),
            BytesIO(JPEG[:94] + b"\0" + JPEG[95:]),
            payload(id=7, title="Example", poster_path="/teal.jpg"),
            BytesIO(JPEG),
        ]
        with self.assertRaises(ProviderError):
            Sources(False, self.cache, check_poster=check).record(*MOVIE)
        self.assertFalse(self.cache.exists())
        saved = Sources(False, self.cache, check_poster=check).record(*MOVIE)
        self.assertEqual(Sources(True, self.cache, check_poster=check).record(*MOVIE), saved)
        self.assertEqual(len(seen), 2)
        self.assertNotEqual(*seen)
        self.assertEqual(self.http.call_count, 4)

    def test_tmdb_cache_rejects_synthetic_origin_and_links(self):
        self.http.return_value = payload(id=7, title="Example")
        self.client.record(*MOVIE)
        (cache,) = self.cache.glob("*.json")
        original = cache.read_text()
        cache.write_text(original.replace('"tmdb"', '"synthetic"'))
        with self.assertRaises(ProviderError):
            Sources(True, self.cache).record(*MOVIE)
        displaced = cache.with_suffix(".other")
        cache.rename(displaced)
        displaced.write_text(original)
        cache.symlink_to(displaced)
        with self.assertRaises(ProviderError):
            Sources(True, self.cache).record(*MOVIE)
        displaced.unlink()
        with self.assertRaises(ProviderError):
            Sources(False, self.cache).record(*MOVIE)
        self.assertTrue(cache.is_symlink())
        self.http.assert_called_once()

    def test_recheck_identity_and_digest_on_disk(self):
        self.http.side_effect = [payload(id=7, title="Test", poster_path="/teal.jpg"), BytesIO(JPEG)]
        self.client.record(*MOVIE)
        (cache,) = self.cache.glob("*.json")
        original = json.loads(cache.read_text())
        for changes in (
            {"id": 8},
            {"language": "en-US"},
            {"kind": "tvshow"},
            {"poster_sha256": "a" * 64},
        ):
            cache.write_text(json.dumps(dict(original, value=dict(original["value"], **changes))))
            with self.subTest(changes=changes), self.assertRaises(ProviderError):
                Sources(True, self.cache).record(*MOVIE)
        original["key"][2] = 7.0
        cache.write_text(json.dumps(original))
        with self.assertRaises(ProviderError):
            Sources(True, self.cache).record(*MOVIE)
        self.assertEqual(self.http.call_count, 2)

    def test_credential_echo_must_not_be_cached_or_sent_to_image_origin(self):
        for row in (
            dict(id=7, title="FAKE_SOPS"),
            dict(id=7, title="Example", poster_path="/FAKE_SOPS.jpg"),
        ):
            self.http.return_value = payload(**row)
            self.http.reset_mock()
            with self.assertRaises(ProviderError):
                Sources(False, self.cache, sops_file=Path("fake.yaml")).record(*MOVIE)
            self.http.assert_called_once()
            self.assertFalse(self.cache.exists())


class ImportTests(unittest.TestCase):
    def test_strict_record_and_fields(self):
        valid = synthetic()
        validate(valid)
        validate(dict(valid, kind="collection", members=[1, 2]))
        for changes in (
            {"source": "other"},
            {"extra": True},
            {"id": True},
            {"id": 10**12},
            {"kind": "season"},
            {"season": 0},
            {"language": "EN-us"},
            {"fields": {}},
            {"fields": {"title": " "}},
            {"fields": {"title": "A", "plot": "\0"}},
            {"fields": {"title": "A", "extra": "bad"}},
            {"fields": {"title": "A", "year": 2024}},
            {"fields": {"title": "A", "year": "202"}},
            {"fields": {"title": "A", "plot": ""}},
            {"members": [1]},
            {"kind": "collection"},
            {"kind": "collection", "members": [1, 1]},
            {"kind": "collection", "members": [True]},
            {"kind": "collection", "members": [{}]},
            {"poster_path": "/teal.jpg"},
            {"source": "tmdb"},
            {"poster": ""},
            {"poster_sha256": ""},
            {"poster": "%%%"},
            {"poster_sha256": 123},
        ):
            with self.subTest(changes=changes), self.assertRaises(ProviderError):
                validate(dict(valid, **changes))

    def test_text_and_member_bounds(self):
        fields = {"title": "T" * 1024, "originaltitle": "O" * 1024, "plot": "P" * 65536}
        validate(dict(synthetic(), fields=fields))
        for field in fields:
            with self.subTest(field=field), self.assertRaises(ProviderError):
                validate(dict(synthetic(), fields={**fields, field: fields[field] + "!"}))
        validate(dict(synthetic(), kind="collection", members=list(range(1, 4097))))
        with self.assertRaises(ProviderError):
            validate(dict(synthetic(), kind="collection", members=list(range(1, 4098))))

    def test_sane_jpeg_required_even_when_hash_matches(self):
        for image in (
            b"\xff\xd8\xff\xd9",
            JPEG[:-3],
            JPEG + b"trailer",
            JPEG.replace(b"\xff\xc0\x00\x11\x08\x00\x18", b"\xff\xc0\x00\x11\x08\x00\x00"),
            JPEG.replace(b"\xff\xc0\x00\x11\x08\x00\x18", b"\xff\xc0\x00\x11\x08\xff\xff"),
            JPEG[: JPEG.index(b"\xff\xda")] + b"\xff\xd9",
            JPEG[: JPEG.index(b"\xff\xda") + 14] + b"\xff\xd9",
        ):
            with self.assertRaises(ProviderError):
                validate(dict(synthetic(), **poster(image)))
