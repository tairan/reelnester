"""NFO candidates built solely from synthetic records and local byte strings."""

import unittest
from xml.etree import ElementTree as ET

from reelnester.metadata_xml import render

FIELDS = {"title": "潮汐 & <风>", "originaltitle": "Tide", "plot": "A\nB", "year": "2021"}


def movie(existing=None, locked=None, fields=FIELDS):
    return render("movie", 91, None, fields, [], [] if locked is None else locked, existing)


class MetadataXML(unittest.TestCase):
    def test_new_candidates_and_replay(self):
        for kind, tag, season, members in (
            ("movie", "movie", None, []),
            ("tvshow", "tvshow", None, []),
            ("season", "season", 0, []),
            ("collection", "set", None, [7, 4]),
        ):
            with self.subTest(kind=kind):
                args = (kind, 91, season, FIELDS, members, [])
                data, changes = render(*args, None)
                self.assertEqual((data, changes), render(*args, None))
                root = ET.fromstring(data)
                self.assertEqual(root.tag, tag)
                for key, value in FIELDS.items():
                    self.assertEqual(root.findtext(key), value)
                    self.assertEqual(changes[key], {"before": "", "after": value, "action": "add"})
                self.assertEqual(changes["id"]["after"], "91")
                if kind == "season":
                    self.assertEqual(root.findtext("seasonnumber"), "0")
                    self.assertEqual(root.findtext("showtmdbid"), "91")
                    self.assertIsNone(root.find("uniqueid"))
                    self.assertEqual(changes["season"]["after"], "0")
                else:
                    self.assertEqual(root.findtext("uniqueid[@type='tmdb']"), "91")
                if members:
                    ids = root.findall("movie/uniqueid[@type='tmdb']")
                    self.assertEqual([int(i.text) for i in ids], members)
                    self.assertEqual(changes["members"]["action"], "add")
                replay, review = render(*args, data)
                self.assertIsNone(replay)
                self.assertTrue(all(item["action"] == "same" for item in review.values()))

    def test_merge_preserves_edits_locks_extensions_and_nested_ids(self):
        raw = b"""<movie custom="yes"><tmdbid>91</tmdbid><uniqueid type="TMDB">91</uniqueid>
            <uniqueid type="imdb">tt41</uniqueid><actor><tmdbid>8</tmdbid></actor>
            <title>My title</title><plot locked="true"/><year source="local" />
            <!--retained--><extra><user>Mine</user></extra></movie>"""
        data, changes = movie(raw, ["originaltitle"])
        root = ET.fromstring(data)
        self.assertEqual(root.get("custom"), "yes")
        self.assertEqual(root.findtext("extra/user"), "Mine")
        self.assertEqual(root.findtext("actor/tmdbid"), "8")
        self.assertEqual(root.findtext("uniqueid[@type='imdb']"), "tt41")
        self.assertIn(b"<!--retained-->", data)
        self.assertEqual(changes["title"], {"before": "My title", "after": "My title", "action": "keep"})
        self.assertEqual(root.findtext("title"), "My title")
        self.assertEqual(changes["plot"]["action"], "locked")
        self.assertEqual(root.findtext("plot"), "")
        self.assertEqual(changes["originaltitle"]["action"], "locked")
        self.assertIsNone(root.find("originaltitle"))
        self.assertEqual(root.find("year").get("source"), "local")
        self.assertEqual(root.findtext("year"), "2021")
        self.assertIsNone(movie(data, ["originaltitle"])[0])

    def test_no_addition_never_reformats_bytes_and_whole_lock_is_visible(self):
        raw = b"<movie>\r\n <tmdbid>91</tmdbid><title>Mine</title></movie>"
        self.assertIsNone(movie(raw, fields={"title": "New"})[0])
        data, changes = movie(raw.replace(b"<movie>", b"<movie><lockdata>True</lockdata>"))
        self.assertIsNone(data)
        self.assertEqual(changes["lockdata"], {"before": "true", "after": "true", "action": "locked"})
        self.assertEqual(changes["plot"]["action"], "locked")
        self.assertEqual(changes["title"]["after"], "Mine")

    def test_locked_characters_and_preview_agree_after_an_addition(self):
        raw = b'<movie><tmdbid> 91 </tmdbid><title locked="true">  Tide&#13;flow  </title></movie>'
        original = ET.fromstring(raw).findtext("title")
        data, changes = movie(raw)
        self.assertEqual(changes["title"], {"before": original, "after": original, "action": "locked"})
        self.assertEqual(ET.fromstring(data).findtext("title"), original)
        self.assertIsNone(movie(data)[0])

    def test_locks_cover_absent_fields(self):
        data, _ = movie(locked=["plot"])
        self.assertIsNone(ET.fromstring(data).find("plot"))
        with self.assertRaises(ValueError):
            movie(locked=["title"])

    def test_missing_or_conflicting_identity_never_silently_rebinds(self):
        for raw in (
            b"<tvshow><tmdbid>91</tmdbid></tvshow>",
            b"<movie><actor><tmdbid>91</tmdbid></actor></movie>",
            b"<movie><tmdbid>91</tmdbid><tmdbid>92</tmdbid></movie>",
            b'<movie><uniqueid type="tmdb">91</uniqueid><uniqueid type="TMDB">92</uniqueid></movie>',
            b'<movie><tmdbid>91</tmdbid><uniqueid type="tmdb">92</uniqueid></movie>',
            b"<movie><tmdbid>91</tmdbid><tmdbid/></movie>",
            b"<movie><tmdbid>91</tmdbid><title>Mine</title><title>Other</title></movie>",
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                movie(raw)

    def test_season_uses_parent_identity_and_checks_every_number(self):
        def season(raw):
            return render("season", 91, 1, FIELDS, [], [], b"<season>" + raw + b"</season>")

        number = b"<season>S01</season><seasonnumber>1</seasonnumber>"
        parent = b"<showtmdbid>91</showtmdbid>"
        own = b'<uniqueid type="tmdb">9001</uniqueid>'
        data, _ = season(number + parent + own)
        self.assertEqual(ET.fromstring(data).findtext("uniqueid"), "9001")
        for raw in (
            number + own,
            number + b"<tmdbid>91</tmdbid>",
            parent + own,
            number + parent + b"<seasonnumber>2</seasonnumber>",
            number + parent + b"<showtmdbid>92</showtmdbid>",
            number + parent + own + b"<tmdbid>9002</tmdbid>",
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                season(raw)

    def test_existing_collection_members_are_preserved_as_a_group(self):
        def collection(raw):
            return render(
                "collection", 91, None, FIELDS, [9, 8], [], b"<set><tmdbid>91</tmdbid>" + raw + b"</set>"
            )

        data, changes = collection(b"")
        self.assertEqual(changes["members"], {"before": "", "after": "9,8", "action": "add"})
        self.assertEqual(
            [node.text for node in ET.fromstring(data).findall("movie/uniqueid")], ["9", "8"]
        )
        member = b"<movie><tmdbid>7</tmdbid><title>Mine</title></movie>"
        data, changes = collection(member)
        root = ET.fromstring(data)
        self.assertEqual(len(root.findall("movie")), 1)
        self.assertEqual(root.findtext("movie/title"), "Mine")
        self.assertEqual(changes["members"], {"before": "7", "after": "7", "action": "keep"})
        for raw in (b"<movie/>", member * 2, b"<movie><tmdbid>1</tmdbid><tmdbid>2</tmdbid></movie>"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                collection(raw)

    def test_unsafe_xml_and_oversize_inputs_and_outputs_are_rejected(self):
        dtd = '<!DOCTYPE movie [<!ENTITY x "Tide">]><movie><tmdbid>91</tmdbid><title>&x;</title></movie>'
        limit = b"<movie><tmdbid>91</tmdbid><title>Mine</title></movie>".ljust(1 << 20)
        self.assertIsNone(movie(limit, fields={"title": "New"})[0])
        for raw in (dtd.encode(), dtd.encode("utf-16"), b"<movie>", limit + b" "):
            with self.assertRaises(ValueError):
                movie(raw)
        for title in ("bad\0value", "&" * 220_000, "\ud800"):
            with self.assertRaises(ValueError):
                movie(fields={"title": title})

    def test_inputs_are_strict(self):
        for offset, bad in (
            (0, "episode"),
            (1, True),
            (1, 0),
            (1, 10**12),
            (2, 0),
            (3, {"title": "A", "year": 2021}),
            (3, {"title": "A", "other": "x"}),
            (3, {}),
            (4, [9]),
            (5, ["id"]),
            (5, "year"),
            (6, "<movie/>"),
        ):
            args = ["movie", 91, None, FIELDS, [], [], None]
            args[offset] = bad
            with self.subTest(offset=offset, bad=bad), self.assertRaises(ValueError):
                render(*args)
        for invalid in (True, -1, 1000, None):
            with self.assertRaises(ValueError):
                render("season", 91, invalid, FIELDS, [], [], None)
        for invalid in ([True], [1, 1], [0], []):
            with self.assertRaises(ValueError):
                render("collection", 91, None, FIELDS, invalid, [], None)
