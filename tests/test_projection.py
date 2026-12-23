"""Dry-run projection tests using only in-memory trees."""

import unittest
from copy import deepcopy
from pathlib import PurePosixPath

from reelnester.projection import project, validate
from reelnester.tree import digest

AREA = "_Review/NeedsIdentification"


def package(*paths):
    """Seed a complete tree, treating names ending with '/' as directories."""
    rows = {}
    for path in paths:
        for d in reversed(PurePosixPath(path).parents[:-1]):
            rows[str(d)] = {"kind": "dir", "change": "unchanged"}
        rows[path.rstrip("/")] = {
            "kind": "dir" if path.endswith("/") else "file",
            "change": "new",
            "inode": len(rows) + 100,
            "size": 123,
            "mtime": 900,
        }
    entries = {p: {"status": "keep", "kind": r["kind"], "target": p} for p, r in rows.items()}
    return {"rows": rows}, {"entries": entries, "create_dirs": []}


def route(plan, src, dst, status="move"):
    e = plan["entries"]
    e[src].update(target=dst, status=status, reason="fixture")
    parents = {str(d) for v in e.values() for d in PurePosixPath(v["target"]).parents[:-1]}
    plan["create_dirs"] = sorted(parents - {k for k, v in e.items() if v["kind"] == "dir"})


class ProjectionTests(unittest.TestCase):
    def reject(self, index, plan):
        for operation in (validate, project):
            with self.assertRaises(ValueError):
                operation(index, plan)

    def test_deep_copy_and_file_identity(self):
        src = "incoming/leaf/a.mp4"
        dst = "TV Shows/Series/Season 03/a.MP4"
        index, plan = package("empty/", "TV Shows/", src, "source.srt")
        index["rows"][src]["nfo"] = {"stream": {"width": "1200"}}
        route(plan, src, dst)
        route(plan, "source.srt", AREA + "/source.srt", "review")
        before = deepcopy((index, plan))
        result = project(index, plan)
        self.assertEqual(before, (index, plan))
        self.assertEqual(result, project(index, plan))
        self.assertEqual(result.pop("scan_id"), digest(result))
        rows = result["rows"]
        self.assertNotIn(src, rows)
        self.assertEqual(
            set(rows),
            (set(index["rows"]) - {src, "source.srt"})
            | {dst, AREA + "/source.srt"}
            | set(plan["create_dirs"]),
        )
        for p, entry in plan["entries"].items():
            row = rows[entry["target"]]
            self.assertEqual((row["previous"], row["change"]), (p, "unchanged"))
            for k in ("kind", "size", "inode", "mtime", "nfo"):
                self.assertEqual(row.get(k), index["rows"][p].get(k))
        self.assertEqual(rows["TV Shows/Series"]["kind"], "dir")
        self.assertIsNone(rows["TV Shows/Series"]["previous"])
        rows[dst]["nfo"]["stream"].clear()
        self.assertEqual(before, (index, plan))

    def test_normalization_and_parent_collisions(self):
        for a, b in (
            ("Movies/A.mp4", "Movies/A.mp4"),
            ("Movies/Café.mp4", "Movies/CAFE\u0301.mp4"),
            ("Movies/Straße/a.mp4", "Movies/STRASSE/b.mp4"),
            ("Movies/A.mp4", "Movies/A.mp4/b.mp4"),
            ("Movies/A.mp4", "Movies/a.MP4/b.mp4"),
        ):
            with self.subTest(a=a, b=b):
                index, plan = package("a.mp4", "b.mp4")
                route(plan, "a.mp4", a)
                route(plan, "b.mp4", b)
                self.reject(index, plan)
        self.reject(*package("A.mp4", "a.mp4"))

    def test_existing_source_never_available_for_overwrite(self):
        for target in ("Movies/a.mp4", "Movies/A.mp4", "Movies/a.mp4/child.mp4"):
            with self.subTest(target=target):
                index, plan = package("Movies/a.mp4", "Movies/b.mp4")
                route(plan, "Movies/a.mp4", "Movies/b.mp4")
                route(plan, "Movies/b.mp4", target)
                self.reject(index, plan)
        index, plan = package("Movies/a.mp4", "b.mp4")
        route(plan, "Movies/a.mp4", "Movies/Elsewhere.mp4")
        route(plan, "b.mp4", "Movies/a.mp4/b.mp4")
        self.reject(index, plan)

    def test_existing_file_or_special_is_not_a_directory(self):
        for k in ("file", "special"):
            index, plan = package("Movies", "file.mp4")
            index["rows"]["Movies"]["kind"] = plan["entries"]["Movies"]["kind"] = k
            route(plan, "file.mp4", "Movies/Film/file.mp4")
            self.reject(index, plan)

    def test_exact_missing_directories(self):
        index, plan = package("a.mp4", "Movies/")
        route(plan, "a.mp4", "Movies/Film/Version/a.mp4")
        validate(index, plan)
        for dirs in (
            [],
            ["Movies/Film"],
            ["Movies/Film", "Movies/Film/Version", "extra"],
            plan["create_dirs"] * 2,
            [*plan["create_dirs"], "Movies"],
        ):
            self.reject(index, dict(plan, create_dirs=dirs))

    def test_unsafe_target(self):
        for dst in (
            "",
            ".",
            "..",
            "/Movies/a.mp4",
            "Movies//a.mp4",
            "Movies/./a.mp4",
            "Movies/../a.mp4",
            "Movies/a.mp4/",
            "Movies/a\x00.mp4",
            "Movies/..\\a.mp4",
            "Movies/a\n.mp4",
            "Movies/" + "汉" * 84 + ".mp4",
            "Movies/\udc80.mp4",
        ):
            with self.subTest(dst=dst):
                index, plan = package("a.mp4")
                route(plan, "a.mp4", dst)
                self.reject(index, plan)
        validate(*package("Existing/'A? (1080p) <cut> : 1 | * \\!'.mp4"))

    def test_unsafe_source(self):
        for src in ("/root.mp4", "../file.mp4", "bad//file.mp4", "a\x00.mp4"):
            self.reject(
                {"rows": {src: {"kind": "file", "change": "new"}}},
                {"entries": {src: {"kind": "file", "status": "keep", "target": src}}, "create_dirs": []},
            )

    def test_protected_resources(self):
        for p in (
            "Books/book.mp4",
            "X-Art/film.mp4",
            "_Review/Incomplete/f.mp4",
            "_Review/Duplicates/f.mp4",
            "_Review/Unclassified/f.mp4",
            ".hidden/a.mp4",
            "#recycle/a.mp4",
            "x/@EADIR/a.mp4",
            "._cache.mp4",
        ):
            with self.subTest(path=p):
                index, plan = package(p)
                route(plan, p, "Movies/A.mp4")
                self.reject(index, plan)
        index, plan = package("TV Shows/a.mp4")
        index["rows"]["TV Shows/a.mp4"]["change"] = "unchanged"
        route(plan, "TV Shows/a.mp4", "Movies/a.mp4")
        self.reject(index, plan)

    def test_system_state_preserved(self):
        index, plan = package("@eaDir/x.mp4")
        for p, row in index["rows"].items():
            row["change"] = plan["entries"][p]["status"] = "system"
        self.assertTrue(all(r["change"] == "system" for r in project(index, plan)["rows"].values()))
        for status in ("keep", "review", "move", "system"):
            broken = deepcopy(plan)
            route(broken, "@eaDir/x.mp4", "Movies/x.mp4", status)
            self.reject(index, broken)
        for dst in ("Movies/.DS_Store/a.mp4", "Movies/@eaDIR/a.mp4", "Movies/#Recycle/a.mp4"):
            index, plan = package("a.mp4")
            route(plan, "a.mp4", dst)
            self.reject(index, plan)

    def test_directories_and_special_nodes_are_stationary(self):
        for kind in ("dir", "special"):
            index, plan = package("entry")
            index["rows"]["entry"]["kind"] = plan["entries"]["entry"]["kind"] = kind
            validate(index, plan)
            route(plan, "entry", "Movies/entry")
            self.reject(index, plan)

    def test_review_and_move_constraints(self):
        src = AREA + "/old.mp4"
        index, plan = package(src)
        route(plan, src, src, "review")
        validate(index, plan)
        route(plan, src, AREA + "/new.mp4", "review")
        self.reject(index, plan)
        route(plan, src, "Movies/A.mp4")
        validate(index, plan)
        for status, dst in (
            ("move", "a.mp4"),
            ("move", AREA + "/A.mp4"),
            ("review", "Movies/a.mp4"),
            ("review", AREA + "-other/a.mp4"),
            ("move", "Movies/a.txt"),
            ("keep", "Movies/a.mp4"),
            ("system", "a.mp4"),
            ("invalid", "a.mp4"),
        ):
            index, plan = package("a.mp4")
            route(plan, "a.mp4", dst, status)
            self.reject(index, plan)

    def test_review_videos_need_explicit_disposition(self):
        for src in (AREA + "/old.MKV", AREA + "-2/Series/S01E01.mp4"):
            index, plan = package(src)
            self.reject(index, plan)
            route(plan, src, src, "review")
            validate(index, plan)
            plan["entries"][src].pop("reason")
            self.reject(index, plan)
        validate(*package("Movies/A/A.mp4", AREA + "/cover.jpg", AREA + "/.hidden/a.mp4"))

    def test_exact_parent_chain_and_scan(self):
        index, plan = package("Movies/record.mp4")
        self.reject(dict(index, scan_id="observed"), dict(plan, scan_id="unrelated"))
        index["rows"]["Movies"]["kind"] = plan["entries"]["Movies"]["kind"] = "special"
        self.reject(index, plan)
        del index["rows"]["Movies"], plan["entries"]["Movies"]
        self.reject(index, plan)

    def test_bad_shape_and_missing_coverage(self):
        index, plan = package("a.mp4")
        for bad in (
            None,
            {},
            dict(plan, create_dirs=None),
            dict(plan, create_dirs=[123]),
            dict(plan, entries={}),
            dict(plan, entries={"a.mp4": []}),
            dict(plan, entries={"a.mp4": {}, "extra": {}}),
        ):
            self.reject(index, bad)
        for changes in ({"kind": "dir"}, {"target": None}, {"reason": ""}, {"status": []}):
            index, plan = package("a.mp4")
            route(plan, "a.mp4", "Movies/a.mp4")
            plan["entries"]["a.mp4"].update(changes)
            self.reject(index, plan)
