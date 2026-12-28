"""Exercise replay, locks, provenance and the read-only delivery boundary."""

import shutil
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.etree import ElementTree as ET

from reelnester import metadata
from reelnester.config import configure
from reelnester.io import read, write
from reelnester.providers import ProviderError
from tests.metadata_acceptance import (
    CONFLICT,
    MANUAL,
    MOVIE,
    ONE,
    SET,
    SHOW,
    ZERO,
    run,
    sample,
    snapshot,
)


class MetadataTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name) / "case"
        self.root = sample(self.base, artwork=False)
        self.config = configure(self.base / "config.toml")
        self.targets = self.base / "targets.json"
        self.bundle = self.base / "source.json"

    def invoke(self, fingerprint=None):
        return metadata.command(
            self.config, targets=self.targets, bundle=self.bundle, fingerprint=fingerprint
        )

    def items(self):
        report = self.invoke()
        preview = Path(report["preview"])
        data = read(preview.with_name("manifest.json"))
        return {e["directory"]: e for e in data["items"]}

    def test_exact_scope_and_field_provenance(self):
        before = snapshot(self.root)
        with patch("reelnester.providers.request.build_opener", side_effect=AssertionError):
            preview = self.invoke()
            items = self.items()
            self.assertFalse(self.invoke()["created"])
            self.assertFalse(Path(preview["preview"]).parents[1].joinpath("package").exists())
            result = self.invoke(preview["fingerprint"])
        self.assertEqual(before, snapshot(self.root))
        self.assertEqual(
            (preview["targets"], preview["add"], preview["review"], preview["conflicts"]), (7, 5, 1, 1)
        )
        self.assertEqual(items[MOVIE]["credits"]["title"]["language"], "zh-CN")
        self.assertTrue(items[MOVIE]["credits"]["plot"]["fallback"])
        self.assertEqual(items[MOVIE]["credits"]["plot"]["requested"], "en-US")
        self.assertEqual(items[SET]["members"], [301, 303])
        self.assertEqual(items[MANUAL]["nfo"]["changes"]["plot"]["action"], "locked")
        self.assertEqual(items[MANUAL]["nfo"]["changes"]["title"]["action"], "keep")
        self.assertEqual(items[MANUAL]["poster"]["action"], "keep")
        self.assertEqual(items[CONFLICT]["poster"]["action"], "hold")
        package = Path(result["package"])
        self.assertEqual(
            ET.parse(package / "deploy" / ZERO / "season.nfo").findtext("seasonnumber"), "0"
        )
        self.assertEqual(ET.parse(package / "deploy" / ONE / "season.nfo").findtext("seasonnumber"), "1")
        self.assertNotIn("Movies/", (package / "bundle.json").read_text())
        self.assertFalse((package / "deploy" / MANUAL).exists())
        self.assertFalse((package / "deploy" / CONFLICT).exists())

    @unittest.skipUnless(shutil.which("ffmpeg"), "JPEG decode needs ffmpeg")
    def test_cli_round_trip_with_artwork(self):
        result = run(self.base.parent / "art", [sys.executable, "-B", "-m", "reelnester"])
        self.assertEqual((result["restored"], result["rewrites"], result["library_changes"]), (13, 0, 0))

    def test_cache_populated_online_and_exported_offline(self):
        rows = read(self.targets)
        rows["items"] = rows["items"][:1]
        write(self.targets, rows)
        with self.assertRaisesRegex(ProviderError, "offline cache miss"):
            metadata.command(self.config, targets=self.targets)
        with patch(
            "reelnester.metadata_sources.Sources._json",
            side_effect=[
                {"id": 301, "title": "陶岸"},
                {"id": 301, "title": "Clay Shore", "overview": "Plot"},
            ],
        ) as http:
            first = metadata.command(self.config, targets=self.targets, online=True)
            self.assertEqual(http.call_count, 2)
        with patch("reelnester.providers.request.build_opener", side_effect=AssertionError):
            final = metadata.command(self.config, targets=self.targets, fingerprint=first["fingerprint"])
            self.assertEqual(final["providers"], {"hit": 2})
            credit = read(Path(final["package"]) / "manifest.json")["items"][0]["credits"]["plot"]
            self.assertEqual(
                credit, {"source": "tmdb", "language": "unknown", "requested": "en-US", "fallback": True}
            )
        with self.assertRaises(ValueError):
            metadata.command(
                self.config, targets=self.targets, fingerprint=first["fingerprint"], online=True
            )

    def test_stale_inputs_and_occupied_exports(self):
        first = self.invoke()
        fingerprint = first["fingerprint"]
        for file in (
            "POSTER.PNG",
            "poster.tbn",
            "Clay Shore (2020).tbn",
            "poster-zh.jpg",
            "Clay Shore (2020)-poster.webp",
            "folder.jpeg",
            "cover.gif",
        ):
            with self.subTest(file=file):
                artwork = self.root / MOVIE / file
                artwork.write_bytes(b"custom artwork")
                with self.assertRaisesRegex(ValueError, "preview changed"):
                    self.invoke(fingerprint)
                self.assertEqual(self.items()[MOVIE]["poster"]["action"], "keep")
                artwork.unlink()
        original = self.root / MANUAL / "movie.nfo"
        content = original.read_bytes()
        original.write_bytes(content.replace(b"42", b"43"))
        with self.assertRaisesRegex(ValueError, "preview changed"):
            self.invoke(fingerprint)
        original.write_bytes(content)
        package = Path(self.invoke(fingerprint)["package"])
        path = package / "bundle.json"
        path.write_bytes(b"local edit")
        with self.assertRaises(ValueError):
            self.invoke(fingerprint)
        self.assertEqual(path.read_bytes(), b"local edit")

    def test_existing_or_new_files_in_exports_are_never_overwritten(self):
        key = self.invoke()["fingerprint"]
        package = Path(self.invoke(key)["package"])
        initial = snapshot(package)
        self.assertFalse(self.invoke(key)["created"])
        self.assertEqual(initial, snapshot(package))
        extra = package / "private"
        extra.mkdir()
        with self.assertRaises(ValueError):
            self.invoke(key)
        extra.rmdir()
        (package / "deploy" / MOVIE / "movie.nfo").unlink()
        with self.assertRaises(ValueError):
            self.invoke(key)
        self.assertFalse((package / "deploy" / MOVIE / "movie.nfo").exists())

    def test_whole_lock_scope_and_season_poster_aliases(self):
        (self.root / MOVIE / "movie.nfo").write_text(
            "<movie><tmdbid>301</tmdbid><lockdata>true</lockdata></movie>"
        )
        (self.root / SHOW / "season-specials-poster.tbn").write_bytes(b"specials")
        (self.root / SHOW / "Season01-poster.JPG").write_bytes(b"first")
        entries = self.items()
        self.assertEqual(entries[SHOW]["poster"]["action"], "unavailable")
        self.assertEqual(entries[ZERO]["poster"]["action"], "keep")
        self.assertEqual(entries[ONE]["poster"]["action"], "keep")
        self.assertEqual(entries[MOVIE]["poster"]["action"], "locked")
        self.assertEqual(entries[MOVIE]["nfo"]["action"], "keep")
        (self.root / SHOW / "tvshow.nfo").write_text("<tvshow><tmdbid>12</tmdbid></tvshow>")
        entries = self.items()
        for directory in (SHOW, ZERO, ONE):
            self.assertIn("conflict", entries[directory])
            self.assertEqual(entries[directory]["poster"]["action"], "hold")

    def test_all_parent_series_nfos_protect_a_season_even_when_the_series_is_not_selected(self):
        doc = read(self.targets)
        show = self.root / SHOW
        (show / (show.name + ".nfo")).write_text("<tvshow><tmdbid>777</tmdbid></tvshow>")
        for include in (True, False):
            items = doc["items"] if include else [i for i in doc["items"] if i["kind"] == "season"]
            write(self.targets, dict(doc, items=items))
            normal = show / "tvshow.nfo"
            for duplicate in (True, False):
                if duplicate:
                    normal.write_text("<tvshow><tmdbid>302</tmdbid></tvshow>")
                else:
                    normal.unlink()
                entries = self.items()
                for folder in (ZERO, ONE):
                    with self.subTest(include=include, duplicate=duplicate, folder=folder):
                        self.assertEqual(entries[folder]["nfo"]["action"], "hold")
                        self.assertEqual(entries[folder]["poster"]["action"], "hold")

    def test_two_season_targets_cannot_publish_different_locks_to_a_shared_candidate(self):
        shared = self.root / SHOW / "season-specials.nfo"
        shared.write_text(
            "<season><showtmdbid>302</showtmdbid><seasonnumber>0</seasonnumber>"
            "<title>Manual</title></season>"
        )
        other = SHOW + "/Specials"
        (self.root / other).mkdir()
        doc = read(self.targets)
        first = next(i for i in doc["items"] if i["directory"] == ZERO)
        locked = dict(first, locked=["plot", "originaltitle"])
        for alias in (dict(first, directory=other), dict(first, directory=other, locked=["plot"])):
            for group in ([locked, alias], [alias, locked]):
                with self.subTest(group=group), self.assertRaisesRegex(ValueError, "multiple targets"):
                    write(self.targets, dict(doc, items=group))
                    self.invoke()

    def test_ambiguous_or_malformed_identity_blocks_whole_item(self):
        for name in ("movie.nfo", "Clay Shore (2020).nfo"):
            (self.root / MOVIE / name).write_text("<movie><tmdbid>301</tmdbid></movie>")
        (self.root / SET / "collection.nfo").write_text("not xml")
        (self.root / ONE / "season.nfo").write_text(
            "<season><showtmdbid>302</showtmdbid><season>0</season></season>"
        )
        entries = self.items()
        for directory in (MOVIE, SET, ONE):
            self.assertEqual(entries[directory]["nfo"]["action"], "hold")
            self.assertEqual(entries[directory]["poster"]["action"], "hold")
        self.assertEqual(entries[ZERO]["nfo"]["action"], "add")

    def test_foreign_work_nfo_names_block_even_if_not_the_destination_name(self):
        for folder, names in (
            (ONE, ("tvshow", "movie", "set", "collection")),
            (SET, ("tvshow", "movie")),
            (SHOW, ("collection", "set", "movie")),
        ):
            for name in names:
                path = self.root / folder / (name + ".nfo")
                tag = name if name != "collection" else "set"
                path.write_text(f"<{tag}><tmdbid>777</tmdbid></{tag}>")
                with self.subTest(folder=folder, name=name):
                    item = self.items()[folder]
                    self.assertEqual(item["nfo"]["action"], "hold")
                    self.assertEqual(item["poster"]["action"], "hold")
                path.unlink()
        (self.root / ONE / "Glass Tide S01E01.nfo").write_text("<episodedetails/>")
        self.assertEqual(self.items()[ONE]["nfo"]["action"], "add")

    def test_embedded_artwork_is_held_without_reading_its_reference(self):
        path = self.root / MOVIE / "movie.nfo"
        for tag, action in (
            ('<poster locked="true"/>', "locked"),
            ('<thumb aspect="poster" locked="true"/>', "locked"),
            ('<thumb aspect="poster">art/custom.jpg</thumb>', "keep"),
            ("<art><poster>art/favorite.png</poster></art>", "keep"),
            ('<thumb aspect="fanart">art/back.jpg</thumb>', "unavailable"),
            ("<actor><thumb>cast.jpg</thumb></actor>", "unavailable"),
        ):
            path.write_text(f"<movie><tmdbid>301</tmdbid>{tag}</movie>")
            with self.subTest(tag=tag):
                self.assertEqual(self.items()[MOVIE]["poster"]["action"], action)

    def test_distinguish_season_art_from_show_and_episode_art(self):
        for name, owner in (
            ("Glass Tide (2022)-season01-poster.jpg", ONE),
            ("Glass Tide (2022)-season-specials-poster.tbn", ZERO),
            ("Glass Tide (2022).Season.01-poster.webp", ONE),
            ("Season01-front.png", ONE),
            ("season0001-cover.jpg", ONE),
            ("season01-poster2.jpg", ONE),
            ("season01-cover.zh.jpg", ONE),
            ("season01-fanart.jpg", None),
        ):
            path = self.root / SHOW / name
            path.write_bytes(b"kept")
            items = self.items()
            with self.subTest(name=name):
                for folder in (SHOW, ZERO, ONE):
                    expected = "keep" if folder == owner else "unavailable"
                    self.assertEqual(items[folder]["poster"]["action"], expected)
            path.unlink()
        video = self.root / ONE / "Glass Tide (2022) - S01E01.mkv"
        video.touch()
        for ext in (".jpg", ".tbn", "-poster.webp", "-thumb.jpg"):
            image = video.with_name(video.stem + ext)
            image.write_bytes(b"episode art")
            with self.subTest(image=image.name):
                self.assertEqual(self.items()[ONE]["poster"]["action"], "unavailable")
            image.unlink()

    def test_episode_nfo_title_ending_in_a_season_marker_is_not_the_season_nfo(self):
        for folder in (SHOW, ONE):
            for stem in ("Rain S01E03 - Season 1", "Rain 1x02 - S01", "02 - Season 1"):
                base = self.root / folder / stem
                video = base.with_suffix(".mkv")
                nfo = base.with_suffix(".nfo")
                video.touch()
                nfo.write_text("<episodedetails><season>1</season><episode>2</episode></episodedetails>")
                with self.subTest(folder=folder, stem=stem):
                    self.assertEqual(self.items()[ONE]["nfo"]["action"], "add")
                video.unlink()
                nfo.unlink()

    def test_match_the_video_before_interpreting_art_or_season_words_in_the_episode_title(self):
        for directory in (SHOW, ONE):
            for stem in (
                "01",
                "Rain 1x02",
                "Rain S01E02 - Cover Me",
                "Rain 1x02 - Front Door",
                "Rain S01E03 - Season 1",
                "02. Front Door",
            ):
                video = self.root / directory / (stem + ".mkv")
                video.touch()
                for ext in (
                    ".jpg",
                    "-poster.jpg",
                    "-poster-zh.tbn",
                    "-thumb.jpg",
                    "-fanart.jpg",
                    "-banner.jpg",
                ):
                    with self.subTest(directory=directory, stem=stem, suffix=ext):
                        image = video.with_name(stem + ext)
                        image.touch()
                        try:
                            items = self.items()
                            for folder in (SHOW, ONE):
                                self.assertEqual(items[folder]["poster"]["action"], "unavailable")
                        finally:
                            image.unlink()
                video.unlink()

    @unittest.skipUnless(shutil.which("ffmpeg"), "JPEG decode needs ffmpeg")
    def test_series_nfo_art_is_scoped_to_one_owner_even_with_real_posters(self):
        library = sample(self.base.parent / "images")
        self.bundle = library.parent / "source.json"
        parent = self.root / SHOW / "tvshow.nfo"
        for xml, expected in (
            ('<thumb type="season" season="0" aspect="poster">x</thumb>', ("add", "keep", "add")),
            ('<art><poster season="01" locked="true"/></art>', ("add", "add", "locked")),
            ('<art><poster preview="preview.jpg"/></art>', ("keep", "add", "add")),
            ('<thumb src="custom.png"/>', ("keep", "add", "add")),
            ('<thumb locked="1"/><poster>custom.png</poster>', ("locked", "add", "add")),
            ('<poster>custom.png</poster><thumb locked="1"/>', ("locked", "add", "add")),
            ('<thumb type="banner">x</thumb>', ("add", "add", "add")),
            ('<thumb type="actor">x</thumb>', ("add", "add", "add")),
            ('<thumb type="fanart">x</thumb>', ("add", "add", "add")),
            ('<thumb type=" Banner " season="1">x</thumb>', ("add", "add", "add")),
            ('<art><thumb type="landscape" locked="1"/></art>', ("add", "add", "add")),
            ('<thumb aspect="banner">x</thumb>', ("add", "add", "add")),
            ("<actor><thumb>person.jpg</thumb></actor>", ("add", "add", "add")),
            (
                '<art><thumb type=" Season " aspect="poster" locked="true"/></art>',
                ("add", "hold", "hold"),
            ),
            ('<thumb type="season">x</thumb>', ("add", "hold", "hold")),
            ('<thumb season="?">x</thumb>', ("add", "hold", "hold")),
        ):
            parent.write_text(f"<tvshow><tmdbid>302</tmdbid>{xml}</tvshow>")
            with self.subTest(xml=xml):
                items = self.items()
                self.assertEqual(
                    tuple(items[p]["poster"]["action"] for p in (SHOW, ZERO, ONE)), expected
                )
                result = self.invoke(self.invoke()["fingerprint"])
                for folder, state in zip((SHOW, ZERO, ONE), expected, strict=True):
                    self.assertEqual(
                        (Path(result["package"]) / "deploy" / folder / "poster.jpg").exists(),
                        state == "add",
                    )

    def test_explicit_locks_and_escaping(self):
        targets = read(self.targets)
        targets["items"][0]["locked"] = ["plot", "poster"]
        write(self.targets, targets)
        data = read(self.bundle)
        data["records"][0]["fields"]["title"] = '<script>alert("x")</script>'
        write(self.bundle, data)
        key = self.invoke()["fingerprint"]
        result = self.invoke(key)
        self.assertNotIn("<script>", Path(result["preview"]).read_text())
        self.assertIn("&lt;script&gt;", Path(result["preview"]).read_text())
        xml = ET.parse(Path(result["package"]) / "deploy" / MOVIE / "movie.nfo")
        self.assertIsNone(xml.find("plot"))
        self.assertEqual(xml.findtext("title"), data["records"][0]["fields"]["title"])
        self.assertEqual(self.items()[MOVIE]["poster"]["action"], "locked")

    def test_invalid_mappings_and_duplicates(self):
        doc = read(self.targets)
        row = doc["items"][0]
        for bad in (
            "../outside",
            "/elsewhere",
            "a//b",
            "Movies/../a",
            "@eaDir/name",
            "x\\y",
            "#recycle/a",
            ".hidden",
            "a/",
        ):
            with self.subTest(directory=bad), self.assertRaises(ValueError):
                write(self.targets, dict(doc, items=[dict(row, directory=bad)]))
                self.invoke()
        for other in (
            dict(row, directory=MOVIE.upper()),
            dict(row, id=True),
            dict(row, locked=["unknown"]),
            dict(row, directory="x", season=0),
        ):
            with self.assertRaises(ValueError):
                write(self.targets, dict(doc, items=[row, other]))
                self.invoke()
        self.targets.write_text('{"version":1,"version":1}')
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.invoke()

    def test_linked_inputs_and_outputs(self):
        path = self.root / MOVIE / "poster.jpg"
        path.symlink_to(self.bundle)
        with self.assertRaises(ValueError):
            self.invoke()
        path.unlink()
        folder = self.root / MOVIE
        folder.rmdir()
        folder.symlink_to(self.base)
        with self.assertRaises(ValueError):
            self.invoke()
        folder.unlink()
        folder.mkdir()
        first = self.invoke()
        link = Path(first["preview"]).parents[1] / "package"
        link.symlink_to(self.base)
        with self.assertRaises(ValueError):
            self.invoke(first["fingerprint"])
        self.assertTrue(link.is_symlink())

    def test_bundle_and_preview_drift(self):
        original = read(self.bundle)
        key = self.invoke()["fingerprint"]
        data = read(self.bundle)
        data["records"][0]["fields"]["title"] = "new"
        write(self.bundle, data)
        with self.assertRaisesRegex(ValueError, "preview changed"):
            self.invoke(key)
        write(self.bundle, dict(data, records=[*data["records"], data["records"][0]]))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.invoke()
        write(self.bundle, original)
        path = Path(self.invoke()["preview"])
        path.write_text("edited")
        with self.assertRaises(ValueError):
            self.invoke(key)
        self.assertEqual(path.read_text(), "edited")

    def test_failed_staging_does_not_publish_a_package(self):
        preview = self.invoke()
        with patch.object(Path, "rename", side_effect=OSError("injected")):
            with self.assertRaises(OSError):
                self.invoke(preview["fingerprint"])
        self.assertFalse(Path(preview["preview"]).parents[1].joinpath("package").exists())
        self.assertTrue(self.invoke(preview["fingerprint"])["created"])
