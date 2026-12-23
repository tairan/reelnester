"""Local-only regression tests. No NAS, credentials or external network required."""

import json
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

from reelnester.providers import NoRedirect, ProviderError, Store, _delay, cache_name


class ProviderTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.store = Store(
            False, self.folder / "v2", legacy_dir=self.folder, sops_file=self.folder / "test.yaml"
        )
        self.legacy = self.folder / cache_name(["tv", "Film"])
        env = patch.dict("os.environ", {"TMDB_ACCESS_TOKEN": "FAKE_ENV"})
        env.start()
        self.addCleanup(env.stop)
        no_network = patch("reelnester.providers.request.build_opener")
        self.opener = no_network.start()
        self.addCleanup(no_network.stop)
        creds = patch("reelnester.providers.subprocess.check_output", return_value=b"FAKE_SECRET")
        self.secret = creds.start()
        self.addCleanup(creds.stop)

    @staticmethod
    def payload(value):
        return BytesIO(json.dumps(value).encode())

    def test_empty_result_replays_without_side_effects(self):
        with patch.object(
            self.store, "_json", return_value={"results": [], "page": 1, "total_pages": 0}
        ) as fetch:
            keys = [("search", "movie", "Film"), ("search", "movie", " Film ", "", 1)] * 2
            self.assertEqual(self.store.prefetch(keys), {})
            self.assertEqual(self.store.search("movie", "Film"), {"pages": 0, "items": []})
            self.assertEqual(fetch.call_count, 1)
        replay = Store(True, self.store.cache_dir)
        self.assertEqual(replay.search("movie", "Film"), {"pages": 0, "items": []})
        with self.assertRaisesRegex(ProviderError, "offline"):
            replay.search("movie", "Film", page=2)
        self.secret.assert_not_called()
        self.opener.assert_not_called()

    def test_page_language_and_year(self):
        with patch.object(
            self.store, "_json", return_value={"results": [], "page": 2, "total_pages": 3}
        ) as fetch:
            self.assertEqual(self.store.search("tv", "Film", 2024, 2)["pages"], 3)
            fetch.assert_called_once_with(
                "tmdb", "search/tv", query="Film", first_air_date_year="2024", page=2, language="zh-CN"
            )
            self.store.search("movie", "Film", "2024", 2)
            self.assertEqual(fetch.call_args.kwargs["primary_release_year"], "2024")
            with self.assertRaisesRegex(ProviderError, "page mismatch"):
                self.store.search("movie", "Film", "2024", 1)

    def test_legacy_only_first_page(self):
        old = {"key": ["tv", "Film"], "pages": 2, "items": []}
        self.legacy.write_text(json.dumps(old))
        self.assertEqual(self.store.search("tv", "Film")["pages"], 2)
        self.assertEqual(self.store.stats["legacy"], 1)
        self.assertEqual(self.legacy.read_text(), json.dumps(old))
        replay = Store(True, self.store.cache_dir)
        with self.assertRaises(ProviderError):
            replay.search("tv", "Film", "2024")
        with self.assertRaises(ProviderError):
            replay.search("tv", "Film", page=2)
        self.opener.assert_not_called()

    def test_wrong_cache_key(self):
        with patch.object(self.store, "_json", return_value=[]):
            self.store.web("Test", "tv")
        f = next(self.store.cache_dir.glob("*.json"))
        f.write_text(json.dumps({"key": ["web", "Another", "tv"], "value": []}))
        with self.assertRaisesRegex(ProviderError, "cache key mismatch"):
            Store(True, self.store.cache_dir).web("Test", "tv")

    def test_inputs_never_send_raw_paths(self):
        bad = [
            "/path/Film",
            "C:\\Archive\\Film",
            "a.mkv",
            "a.1080p.WEB-DL",
            "www.example.com",
            "bad@example.com",
            "show.S01E03",
            "",
        ]
        for title in bad:
            with self.subTest(title=title), self.assertRaises(ProviderError):
                self.store.web(title, "tv")
        self.opener.assert_not_called()
        self.secret.assert_not_called()

    def test_tmdb_auth_not_used_by_web_and_not_cached(self):
        fake = self.opener.return_value.open
        fake.side_effect = [
            self.payload(
                [
                    {
                        "show": {
                            "url": "https://www.tvmaze.com/shows/42/demo",
                            "name": "Demo",
                            "externals": {"imdb": "tt1234567"},
                        }
                    }
                ]
            ),
            self.payload(
                {
                    "metas": [
                        {"type": "movie", "name": "Demo", "imdb_id": "tt1234567", "releaseInfo": "2018"}
                    ]
                }
            ),
            self.payload(
                {
                    "movie_results": [
                        {
                            "id": 3,
                            "title": "Example",
                            "original_title": "Demo",
                            "release_date": "2018-04-01",
                        }
                    ]
                }
            ),
        ]
        a = self.store.web("Demo", "tv")
        b = self.store.web("影片", "movie")
        self.assertEqual(a[0]["imdb"], b[0]["imdb"])
        self.assertNotIn("影片", b[0]["aliases"])
        self.secret.assert_not_called()
        self.assertEqual(self.store.find("tt1234567", "movie")[0]["id"], 3)
        self.assertEqual(fake.call_count, 3)
        self.opener.assert_called_with(NoRedirect)
        for call in fake.call_args_list:
            r = call.args[0]
            is_tmdb = urlsplit(r.full_url).hostname == "api.themoviedb.org"
            self.assertEqual(r.has_header("Authorization"), is_tmdb)
            self.assertNotIn("FAKE_SECRET", r.full_url)
        for item in self.store.cache_dir.glob("*.json"):
            self.assertNotIn("FAKE_SECRET", item.read_text())

    def test_failed_key_memoized_never_cached_as_empty(self):
        key = ("detail", "movie", 444)
        self.opener.return_value.open.side_effect = HTTPError(
            "https://example.invalid/", 401, "FAKE_SECRET", {}, None
        )
        error = self.store.prefetch([key, key])
        self.assertEqual(error, {key: "tmdb HTTP 401"})
        with self.assertRaisesRegex(ProviderError, "401"):
            self.store.detail("movie", 444)
        self.assertEqual(self.opener.return_value.open.call_count, 1)
        self.assertFalse(self.store.cache_dir.exists())

    def test_rate_limit_diagnostics_and_retry_after(self):
        self.opener.return_value.open.side_effect = HTTPError(
            "https://example.invalid/", 429, "limit", {"Retry-After": "120"}, None
        )
        with self.assertRaisesRegex(ProviderError, "429"):
            self.store.web("Demo", "tv")
        with self.assertRaisesRegex(ProviderError, "paused"):
            self.store.web("Another", "tv")
        self.assertEqual(self.opener.return_value.open.call_count, 1)
        self.assertEqual(_delay("2", 0), 2)
        self.assertEqual(_delay("invalid", 1), 4)
        self.assertEqual(_delay("Mon, 22 Jan 2001 10:00:00 GMT", 0), 0)

    def test_retry_transient_503(self):
        self.opener.return_value.open.side_effect = [
            HTTPError("https://example.invalid/", 503, "down", {"Retry-After": "1"}, None),
            self.payload([]),
        ]
        with patch.object(self.store, "_gate"), patch("reelnester.providers.time.sleep") as sleep:
            self.assertEqual(self.store.web("Another", "tv"), [])
        sleep.assert_called_once_with(1)

    def test_translations_and_specials(self):
        row = {
            "id": 7,
            "name": "剧集",
            "original_name": "Original",
            "first_air_date": "2019-04-01",
            "seasons": [
                {"season_number": 0, "episode_count": 2},
                {"season_number": 1, "episode_count": 8},
            ],
            "translations": {
                "translations": [
                    {"iso_639_1": "en", "iso_3166_1": "US", "data": {"name": "Test"}},
                    {"iso_639_1": "zh", "data": {"name": "劇集"}},
                ]
            },
            "alternative_titles": {"results": [{"title": "Another", "iso_3166_1": "GB"}]},
            "external_ids": {"imdb_id": "tt9876543"},
        }
        with patch.object(self.store, "_json", return_value=row):
            data = self.store.detail("tv", 7)
            self.assertEqual(data["seasons"], {"0": 2, "1": 8})
            self.assertEqual(data["en"], "Test")
            self.assertEqual(data["imdb"], "tt9876543")
            self.assertEqual(set(data["aliases"]), {"剧集", "Original", "Test", "劇集", "Another"})
            with self.assertRaisesRegex(ProviderError, "ID mismatch"):
                self.store.detail("tv", 8)

    def test_bilingual_episode_by_id(self):
        zh = {
            "id": 1,
            "season_number": 0,
            "episodes": [
                {"id": 4, "episode_number": 1, "name": "甲", "runtime": 56, "air_date": "2023-03-01"},
                {"id": 3, "episode_number": 2, "name": "乙"},
            ],
        }
        en = {
            "id": 1,
            "season_number": 0,
            "episodes": [
                {"id": 3, "episode_number": 2, "name": "B"},
                {"id": 4, "episode_number": 1, "name": "A"},
            ],
        }
        with patch.object(self.store, "_json", side_effect=[zh, en]):
            first, second = self.store.season(7, 0)
            self.assertEqual(
                (first["name"], first["en"], first["year"], first["runtime"]), ("甲", "A", "2023", 56)
            )
            self.assertEqual((second["name"], second["en"]), ("乙", "B"))
        en["episodes"][0]["episode_number"] = 3
        with patch.object(self.store, "_json", side_effect=[zh, en]), self.assertRaises(ProviderError):
            self.store.season(8, 0)

    def test_invalid_response_not_cached(self):
        self.opener.return_value.open.return_value = self.payload(
            {"success": False, "results": [], "page": 1, "total_pages": 0}
        )
        with self.assertRaises(ProviderError):
            self.store.search("movie", "Test")
        self.assertFalse(self.store.cache_dir.exists())

    def test_malformed_web_result_must_not_hide_failure(self):
        self.opener.return_value.open.side_effect = [self.payload({}), self.payload({"metas": {}})]
        for kind in ("tv", "movie"):
            with self.subTest(kind=kind), self.assertRaises(ProviderError):
                self.store.web("Example", kind)
        self.assertFalse(self.store.cache_dir.exists())

    def test_offline_detail_rejects_unrelated_work(self):
        key = ("detail", "movie", 7)
        row = {
            "id": 8,
            "name": "Different",
            "year": "2022",
            "kind": "movie",
            "original": "Different",
            "aliases": ["Different"],
            "seasons": {},
            "runtime": 100,
            "language": "en",
            "en": "Different",
            "imdb": "tt1234567",
        }
        self.store.cache_dir.mkdir()
        filename = cache_name(key)
        (self.store.cache_dir / filename).write_text(json.dumps({"key": key, "value": row}))
        with self.assertRaisesRegex(ProviderError, "ID mismatch"):
            Store(True, self.store.cache_dir).detail("movie", 7)

    def test_query_export_and_stats_are_snapshots(self):
        empty = {"results": [], "page": 1, "total_pages": 0}
        with patch.object(self.store, "_json", return_value=empty):
            self.store.search("tv", " Film ")
        self.opener.return_value.open.side_effect = HTTPError(
            "https://test.invalid/", 403, "FAKE_SECRET", {}, None
        )
        self.store.prefetch([("detail", "movie", 7)])
        history = self.store.queries()
        self.assertEqual(
            history, {("search", "tv", "Film", "", 1): None, ("detail", "movie", 7): "tmdb HTTP 403"}
        )
        history.clear()
        self.assertEqual(len(self.store.queries()), 2)
        with self.assertRaises(TypeError):
            self.store.stats["failed"] = 0
        self.assertEqual(self.store.stats["failed"], 1)
        self.assertNotIn("FAKE_SECRET", str(self.store.queries()))
        self.assertNotIn("test.yaml", str(self.store.queries()))

    def test_environment_credential_used_only_without_sops(self):
        client = Store(False, self.store.cache_dir)
        self.opener.return_value.open.return_value = self.payload({"movie_results": []})
        self.assertEqual(client.find("tt123", "movie"), [])
        self.secret.assert_not_called()
        self.assertEqual(
            self.opener.return_value.open.call_args.args[0].get_header("Authorization"),
            "Bearer FAKE_ENV",
        )
        self.assertNotIn("FAKE_ENV", str(client.queries()))
        self.assertNotIn("FAKE_ENV", next(self.store.cache_dir.glob("*.json")).read_text())

    def test_sops_explicit_precedence_and_redaction(self):
        self.opener.return_value.open.return_value = self.payload({"tv_results": []})
        self.assertEqual(self.store.find("tt123", "tv"), [])
        self.assertEqual(
            self.opener.return_value.open.call_args.args[0].get_header("Authorization"),
            "Bearer FAKE_SECRET",
        )
        self.assertEqual(
            self.secret.call_args.args[0],
            [
                "sops",
                "decrypt",
                "--extract",
                '["themoviedb"]["access_token"]',
                str(self.store.sops_file.resolve()),
            ],
        )
        self.secret.side_effect = OSError("sensitive path")
        client = Store(False, self.store.cache_dir, sops_file=self.store.sops_file)
        with self.assertRaisesRegex(ProviderError, "TMDB credential unavailable"):
            client.detail("movie", 444)
        self.assertNotIn("sensitive path", str(client.queries()))
        self.assertEqual(self.opener.return_value.open.call_count, 1)

    def test_missing_environment_blocks_tmdb_but_not_web(self):
        client = Store(False, self.store.cache_dir)
        with (
            patch.dict("os.environ", {"TMDB_ACCESS_TOKEN": ""}),
            self.assertRaisesRegex(ProviderError, "credential unavailable"),
        ):
            client.detail("movie", 123)
        self.secret.assert_not_called()
        self.opener.assert_not_called()
        self.opener.return_value.open.return_value = self.payload([])
        self.assertEqual(client.web("Demo", "tv"), [])

    def test_offline_cache_identity_and_shape(self):
        self.store.cache_dir.mkdir()
        cases = [
            (("detail", "movie", 7), {"id": 7, "name": "film", "kind": "movie"}),
            (
                ("search", "movie", "Film", "", 1),
                {
                    "pages": 1,
                    "items": [{"name": "TV", "kind": "tv", "id": 12, "original": "TV", "year": "2020"}],
                },
            ),
            (
                ("season", 7, 0),
                [
                    {
                        "id": 8,
                        "episode": 1,
                        "season": 1,
                        "name": "A",
                        "en": "A",
                        "year": "",
                        "air_date": "",
                        "runtime": 0,
                    }
                ],
            ),
            (
                ("find", "tt123", "tv"),
                [{"id": False, "kind": "tv", "name": "X", "original": "X", "year": "2020"}],
            ),
            (
                ("web", "Film", "movie"),
                [
                    {
                        "source": "tvmaze",
                        "url": "https://www.tvmaze.com",
                        "kind": "movie",
                        "name": "X",
                        "year": "2020",
                        "aliases": [],
                        "imdb": "",
                    }
                ],
            ),
        ]
        for key, value in cases:
            (self.store.cache_dir / cache_name(key)).write_text(json.dumps({"key": key, "value": value}))
        replay = Store(True, self.store.cache_dir)
        self.assertEqual(set(replay.prefetch([k for k, v in cases])), {k for k, v in cases})
        self.assertEqual(replay.stats["hit"], 0)
        self.opener.assert_not_called()
        self.secret.assert_not_called()

    def test_bad_legacy_result_not_imported(self):
        self.legacy.write_text(
            json.dumps(
                {
                    "key": ["tv", "Film"],
                    "pages": 1,
                    "items": [
                        {"id": 2, "kind": "movie", "name": "Film", "original": "Film", "year": "2023"}
                    ],
                }
            )
        )
        with self.assertRaisesRegex(ProviderError, "kind mismatch"):
            self.store.search("tv", "Film")
        self.assertFalse(self.store.cache_dir.exists())
        self.opener.assert_not_called()
        self.secret.assert_not_called()

    def test_legacy_preserves_internal_title_spacing(self):
        old = {"key": ["movie", "Two   Words", "2024"], "pages": 0, "items": []}
        path = self.folder / cache_name(old["key"])
        path.write_text(json.dumps(old), encoding="utf-8")
        client = Store(True, self.store.cache_dir, legacy_dir=self.folder)
        self.assertEqual(client.search("movie", "Two   Words", 2024), {"pages": 0, "items": []})
        self.assertEqual(client.stats["legacy"], 1)
        self.assertFalse(self.store.cache_dir.exists())
