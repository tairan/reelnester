"""Versioned naming must not change identity, selection or replay semantics."""

import os
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import arrivals, demo, execution, pipeline
from reelnester.catalog import Catalog, check_references, existing, fingerprint
from reelnester.config import configure
from reelnester.io import read, write
from reelnester.layout import archived_edition
from reelnester.planner import plan_library
from reelnester.projection import project, validate
from reelnester.resolve import Decision
from reelnester.signals import extract
from reelnester.tree import digest
from tests.test_disc_planner import disc
from tests.test_planner import snapshot
from tests.test_selection import probe

# Work tags belong to the series, never to a single episode.
FORMATS = {
    "plex-v1": ("{tmdb-42}", " {edition-Extended} [1080p]", " [1080p]"),
    "jellyfin-v1": ("[tmdbid-42]", " - 1080p Extended", " - 1080p"),
    "emby-v1": ("[tmdbid=42]", " - 1080p Extended", " - 1080p"),
    "kodi-v1": ("{tmdb=42}", " [1080p Extended]", " [1080p]"),
}
MOVIE = "_Incoming/Aurora.2020.Extended.mkv"
TV = "_Incoming/Aurora.S00E02.mkv"
FEATURE = dict(kind="movie", id=42, name="Aurora", year="2020", season=None, episode=None)
SPECIAL = dict(FEATURE, kind="tv", season=0, episode=2)


def compile_plan(index, naming, decisions, *, catalog=None, probes=None, best=False):
    return plan_library(
        index,
        extract(index["rows"], probes or {}),
        {p: Decision("verified", media) for p, media in decisions.items()},
        catalog or Catalog(),
        naming=naming,
        quality={"probes": probes or {}} if best else None,
    )[0]


class NamingTests(unittest.TestCase):
    def test_optical_disc_members_keep_the_whole_original_layout(self):
        index = disc()
        historical = compile_plan(index, "", {})
        for naming in FORMATS:
            with self.subTest(naming=naming):
                plan = compile_plan(index, naming, {})
                self.assertEqual(plan["entries"], historical["entries"])
                self.assertEqual(plan["disc_dirs"], historical["disc_dirs"])

    def test_plex_edition_limits_and_multiple_markers(self):
        index = snapshot(MOVIE)
        source = dict(
            kind="movie",
            id=42,
            source="review",
            minutes=100,
            fingerprint=fingerprint(index["rows"][MOVIE]),
        )
        for cut in ("A" * 32, "HDR", "特别放映版"):
            check_references({}, {MOVIE: dict(source, edition=cut)}, index["rows"])
            plan = compile_plan(index, "plex-v1", {MOVIE: dict(FEATURE, edition=cut)})
            item = plan["entries"][MOVIE]
            self.assertIn(f"{{edition-{cut}}}", item["target"])
            self.assertEqual(archived_edition(item["target"], "plex-v1"), cut.casefold())
        for cut in ("A" * 33, "{Extended}", "Uncut} {edition-Theatrical"):
            with self.assertRaisesRegex(ValueError, "edition"):
                check_references({}, {MOVIE: dict(source, edition=cut)}, index["rows"])
        combined = MOVIE.replace("Extended", "Extended.Uncut")
        item = compile_plan(snapshot(combined), "plex-v1", {combined: FEATURE})["entries"][combined]
        self.assertIn("{edition-Extended Uncut}", item["target"])
        self.assertEqual(archived_edition(item["target"], "plex-v1"), "extended uncut")
        too_long = MOVIE.replace("Extended", "Extended.Uncut.Directors.Cut.Theatrical.Final.Cut")
        item = compile_plan(snapshot(too_long), "plex-v1", {too_long: FEATURE})["entries"][too_long]
        self.assertEqual(item["status"], "review")

    def test_profile_paths_versions_companions_and_specials(self):
        plain = "_Incoming/Aurora.2020.mkv"
        for naming, (tag, cut, version) in FORMATS.items():
            title = f"Aurora (2020) {tag}"
            for path, media, target in (
                (plain, FEATURE, f"Movies/{title}/{title}"),
                (MOVIE, FEATURE, f"Movies/{title}/{title}{cut}"),
                (TV, SPECIAL, f"TV Shows/{title}/Season 00/Aurora (2020) - S00E02{version}"),
                (
                    "Anime & Variety/Aurora.S00E02.mkv",
                    SPECIAL,
                    f"Anime & Variety/{title}/Season 00/Aurora (2020) - S00E02{version}",
                ),
            ):
                with self.subTest(naming=naming, path=path):
                    sides = [".en.forced.srt", "-thumb.jpg"]
                    index = snapshot(path, *(path[:-4] + ext for ext in sides))
                    probes = {} if path == plain else {path: probe()}
                    plan = compile_plan(index, naming, {path: media}, probes=probes)
                    entries = plan["entries"]
                    self.assertEqual(entries[path]["target"], target + ".mkv")
                    for ext in sides:
                        side = entries[path[:-4] + ext]
                        self.assertEqual((side["related"], side["target"]), (path, target + ext))
                    after = project(index, plan)
                    again = compile_plan(after, naming, {})
                    self.assertEqual(again["stats"]["proposed_moves"], 0)
                    self.assertFalse(again["create_dirs"])

    def test_same_cut_upgrade_keeps_both_files_but_never_displaces_a_different_cut(self):
        ordinary = "_Incoming/Aurora.2020.mkv"
        for naming, (tag, _, _) in FORMATS.items():
            with self.subTest(naming=naming):
                cat = Catalog()
                cat.add(FEATURE, f"Movies/Aurora (2020) {tag}")
                initial = compile_plan(
                    snapshot(MOVIE), naming, {MOVIE: FEATURE}, probes={MOVIE: probe()}
                )
                old = initial["entries"][MOVIE]["target"]
                different = compile_plan(
                    snapshot(ordinary, existing=[old]),
                    naming,
                    {ordinary: FEATURE},
                    probes={ordinary: probe(3840), old: probe()},
                    catalog=cat,
                    best=True,
                )
                self.assertFalse(different["selections"])
                self.assertEqual(different["entries"][old]["target"], old)
                self.assertEqual(different["entries"][ordinary]["status"], "move")
                for _ in range(2):
                    index = snapshot(MOVIE, existing=[old])
                    upgrade = compile_plan(
                        index,
                        naming,
                        {MOVIE: FEATURE},
                        probes={MOVIE: probe(rate=9000000), old: probe()},
                        catalog=cat,
                        best=True,
                    )
                    self.assertEqual(upgrade["selections"][MOVIE]["edition"], "extended")
                    self.assertEqual(upgrade["entries"][old]["status"], "duplicate")
                    self.assertNotEqual(upgrade["entries"][MOVIE]["target"], old)
                    forged = deepcopy(upgrade)
                    forged["selections"][MOVIE]["edition"] = ""
                    with self.assertRaisesRegex(ValueError, "different cut"):
                        validate(index, forged)
                    old = upgrade["entries"][MOVIE]["target"]

    def test_reviewed_cut_supersedes_a_conflicting_source_marker(self):
        for naming in FORMATS:
            with self.subTest(naming=naming):
                reviewed = dict(FEATURE, edition="Festival")
                plan = compile_plan(snapshot(MOVIE), naming, {MOVIE: reviewed})
                target = plan["entries"][MOVIE]["target"]
                self.assertNotIn("Extended", target)
                self.assertEqual(archived_edition(target, naming), "festival")

    def test_noncanonical_incumbent_or_untrusted_root_blocks_replacement(self):
        for naming, (tag, _, _) in FORMATS.items():
            title = f"Aurora (2020) {tag}"
            root = f"Movies/{title}"
            for tail in (
                " - trailer",
                " - 1080p - extras",
                " - 1080p 720p",
                " [Edition=]",
                " {edition-Extended} [1080p Uncut]",
                " {edition-Extended} {edition-Uncut}",
            ):
                old = f"{root}/{title}{tail}.mkv"
                cat = Catalog()
                cat.add(FEATURE, root)
                incoming = "_Incoming/Aurora.2020.mkv"
                for catalog in (cat, Catalog()):
                    with self.subTest(naming=naming, tail=tail):
                        plan = compile_plan(
                            snapshot(incoming, existing=[old]),
                            naming,
                            {incoming: FEATURE},
                            probes={incoming: probe(3840), old: probe()},
                            catalog=catalog,
                            best=True,
                        )
                        self.assertFalse(plan["selections"])
                        self.assertEqual(plan["entries"][old]["target"], old)
                        self.assertEqual(plan["entries"][incoming]["status"], "review")

    def test_unrepresentable_cut_cannot_leave_a_truncated_primary_or_a_lone_duplicate(self):
        other = "_Incoming/other/Aurora.2020.mkv"
        media = dict(FEATURE, name="超" * 120, edition="特别加长" * 8)
        for naming in FORMATS:
            with self.subTest(naming=naming):
                plan = compile_plan(
                    snapshot(MOVIE, other),
                    naming,
                    {MOVIE: media, other: media},
                    probes={MOVIE: probe(3840), other: probe()},
                    best=True,
                )
                self.assertFalse(plan["selections"])
                self.assertEqual(plan["stats"]["files_by_status"], {"review": 2})
                self.assertFalse(any(p.startswith("Movies/") for p in plan["create_dirs"]))

    def test_existing_verified_work_root_and_independent_versions(self):
        other = "_Incoming/other/Aurora.2020.mkv"
        root = "Movies/Aurora (2020)"
        catalog = Catalog()
        catalog.add(FEATURE, root)
        for naming, (_, _, version) in FORMATS.items():
            with self.subTest(naming=naming):
                path = f"{root}/Aurora (2020){version}.mp4"
                index = snapshot(other, existing=[path])
                for width, status in ((1280, "move"), (1920, "review")):
                    plan = compile_plan(
                        index,
                        naming,
                        {other: FEATURE},
                        catalog=catalog,
                        probes={other: probe(width)},
                    )
                    self.assertEqual(plan["entries"][other]["status"], status)
                    if status == "move":
                        self.assertEqual(Path(plan["entries"][other]["target"]).parent.as_posix(), root)
                    self.assertEqual(plan["entries"][path]["target"], path)

    def test_provider_tag_is_neither_a_year_nor_an_authoritative_match(self):
        for naming, (tag, _, _) in FORMATS.items():
            with self.subTest(naming=naming):
                title = "Aurora (2020) " + tag.replace("42", "1999")
                root = "Movies/" + title
                file = f"{root}/{title}.mkv"
                nfo = root + "/movie.nfo"
                rows = snapshot(file, existing=[nfo])["rows"]
                self.assertEqual(extract(rows, {})[file].year, "2020")
                self.assertFalse(existing(rows).roots)
                rows[nfo]["nfo"] = dict(type="movie", tmdb=42, year=2020, title="Aurora")
                self.assertFalse(existing(rows).roots)
                rows[nfo]["nfo"]["tmdb"] = 1999
                self.assertEqual(existing(rows).usable_root("movie/1999"), root)


class NamingPolicyTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(self.home)))
        self.settings = demo.prepare(self.home / "state")

    def test_nfo_and_review_require_a_verified_provider_work(self):
        settings = replace(self.settings, naming="plex-v1")
        file = "_Incoming/Blue.Observatory.2020.mkv"
        nfo = file[:-4] + ".nfo"
        for source in ("correction", "nfo"):
            for ident in (902, 987):
                with self.subTest(source=source, ident=ident):
                    index = snapshot(file, nfo)
                    refs = {}
                    if source == "nfo":
                        index["rows"][nfo]["nfo"] = dict(
                            type="movie", tmdb=ident, title="Blue Observatory", year=2020
                        )
                    else:
                        refs[file] = dict(
                            source="review",
                            kind="movie",
                            id=ident,
                            fingerprint=fingerprint(index["rows"][file]),
                        )
                    bundle, _ = pipeline.collect(index, settings, inherited=refs)
                    entry = pipeline.calculate(index, bundle).plan["entries"][file]
                    if ident == 902:
                        self.assertEqual(entry["media"]["id"], ident)
                        self.assertIn("{tmdb-902}", entry["target"])
                    else:
                        self.assertEqual(entry["status"], "review")
                        self.assertNotIn("{tmdb-", entry["target"])

    def test_configuration_and_legacy_fingerprints(self):
        config = self.home / "library.toml"
        for name in ("", *FORMATS):
            config.write_text(f'state="state"\nnaming="{name}"\n')
            self.assertEqual(configure(config).naming, name)
        for bad in ("plex-v2", "../Movies", " ", True, []):
            with self.assertRaises(ValueError):
                replace(self.settings, naming=bad).check()
        # Compare against the previous public format, including the arrivals queue.
        index = snapshot("_Incoming/Night.Ferry.S01E01.mkv", "_Incoming/Night.Ferry.S01E01.en.srt")
        bundle, _ = pipeline.collect(index, self.settings)
        self.assertNotIn("naming", bundle)
        self.assertEqual(
            digest(bundle), "cafd24954febc58e3489a707d2a294015f6d0165f87dcd84fb63d244438ddf44"
        )
        legacy = pipeline.calculate(index, bundle).plan
        self.assertNotIn("naming", legacy)
        self.assertEqual(
            legacy["plan_id"], "220800401d6788e1056dad0083b047fd3e59e3ada18ca80369c9fc61b5d47a17"
        )
        self.assertEqual(
            arrivals._approval(self.settings, {}, []),
            digest([{}, False, False, False, [None, None, {}]]),
        )
        approvals = {
            arrivals._approval(replace(self.settings, naming=n), {}, []) for n in ("", *FORMATS)
        }
        self.assertEqual(len(approvals), 5)
        with self.assertRaisesRegex(ValueError, "naming"):
            pipeline.calculate(index, dict(bundle, naming="other-v1"))

    def test_frozen_replay_and_policy_drift_before_apply(self):
        settings = replace(self.settings, naming="jellyfin-v1")
        preview = pipeline.run("all", settings)
        self.assertTrue(preview["verification"]["ok"])
        state = settings.state
        for path in ("evidence.json", "plan.json", "repeat/plan.json", "projected/plan.json"):
            self.assertEqual(read(state / path)["naming"], settings.naming)
        self.assertTrue(pipeline.run("verify", self.settings)["ok"])
        proof = execution.run("preflight", settings)
        for changed in (self.settings, replace(settings, naming="kodi-v1")):
            with self.assertRaisesRegex(ValueError, "naming"):
                execution.run("apply", changed, fingerprint=proof["fingerprint"])
        self.assertFalse((Path(settings.root) / "Movies").exists())

    def test_interrupted_arrival_can_only_resume_with_the_original_preset(self):
        intake = self.home / "intake"
        target = self.home / "target"
        target.mkdir()
        group = intake / "101"
        group.mkdir(parents=True)
        source = group / "Blue.Observatory.2020.mp4"
        source.write_bytes(b"sample")
        write(group / ".ready.json", {"files": {source.name: 6}})
        policy = self.home / "arrivals.toml"
        policy.write_text('target="target"\nenabled=true\nstable_seconds=1\nstrategy="copy"\n')
        settings = replace(self.settings, root=str(intake), naming="plex-v1")
        with patch("reelnester.arrivals.time.time_ns", return_value=10**9):
            self.assertEqual(arrivals.command(settings, policy)["counts"], {"waiting": 1})
        with patch("reelnester.arrival_transfer.advance", side_effect=OSError):
            self.assertEqual(arrivals.command(settings, policy, run=True)["counts"], {"failed": 1})
        changed = replace(settings, naming="emby-v1")
        self.assertEqual(arrivals.command(changed, policy, run=True)["counts"], {"review": 1})
        self.assertFalse(list(target.iterdir()))
        result = arrivals.command(settings, policy, run=True)
        self.assertEqual(result["counts"], {"done": 1})
        dst = result["groups"][0]["items"][0]["dst"]
        self.assertIn("{tmdb-902}", dst)
        self.assertEqual((target / dst).read_bytes(), source.read_bytes())
