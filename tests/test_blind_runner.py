"""Adapter checks with small, independent examples. No evaluation corpus required."""

import hashlib
import json
import subprocess
import sys
import unittest
from dataclasses import replace
from unittest.mock import patch

from reelnester import pipeline
from reelnester.providers import Store
from tests.blind_runner import predict

FILM = dict(id=711433, kind="movie", name="Cairnmere", year="1998", seasons={})
SCENE = dict(files=["_Incoming/Cairnmere.1998.mkv"], works=[FILM], nfo={})


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


class BlindRunner(unittest.TestCase):
    def checked(self, scene):
        result = predict(scene)
        self.assertEqual(result.keys(), {"entries", "replay", "stable", "evidence", "error"})
        self.assertEqual(result["error"], "")
        self.assertTrue(result["stable"])
        self.assertEqual(result["entries"], result["replay"])
        self.assertEqual(result["entries"].keys(), set(scene["files"]))
        self.assertRegex(result["evidence"], r"^[0-9a-f]{64}$")
        return result

    def test_all_namesakes_returned_for_each_year_and_miss_is_successful(self):
        old = "Movies/Cairnmere (1998)/Cairnmere (1998).mkv"
        new = "_Incoming/CAIRNMERE.2018.mkv"
        miss = "_Incoming/Unlisted.2018.mkv"
        works = [dict(FILM, id=711434, year="2018"), FILM]
        scene = dict(files=[old, new, miss], works=works, nfo={})
        with (
            patch.object(pipeline, "calculate", wraps=pipeline.calculate) as calculate,
            patch.object(Store, "_credential") as credential,
            patch.object(Store, "_request") as network,
            patch.object(pipeline.probe, "measure") as probe,
        ):
            result = self.checked(scene)
        for forbidden in (credential, network, probe):
            forbidden.assert_not_called()
        index, bundle = calculate.call_args_list[0].args
        self.assertEqual(result["evidence"], hashlib.sha256(encoded([index, bundle])).hexdigest())
        self.assertFalse(bundle["aliases"] or bundle["facts"]["corrections"] or bundle["streams"])
        self.assertFalse({"naming", "quality", "policy"} & bundle.keys())
        hits = sorted(
            [item["id"] for item in s["results"]] for s in bundle["facts"]["subjects"].values()
        )
        self.assertEqual(hits, [[], [711433, 711434], [711433, 711434]])
        entries = result["entries"]
        self.assertEqual((entries[old]["status"], entries[old]["media"]["id"]), ("keep", 711433))
        self.assertEqual(entries[new]["target"], "Movies/Cairnmere (2018)/Cairnmere (2018).mkv")
        self.assertEqual(entries[miss]["status"], "review")
        self.assertIn("检索成功，无候选", entries[miss]["evidence"])
        self.assertEqual(result, self.checked(dict(scene, files=[miss, new, old], works=works[::-1])))

    def test_canonical_unicode_matches_without_rewriting_the_source_path(self):
        path = "_Incoming/CAFE\u0301.1998.mkv"
        scene = dict(SCENE, files=[path], works=[dict(FILM, name="Café")])
        entry = self.checked(scene)["entries"][path]
        self.assertEqual(entry["target"], "Movies/Café (1998)/Café (1998).mkv")

    def test_series_and_companion(self):
        main = "_Incoming/霁桥.S02E03.mkv"
        sub = "_Incoming/霁桥.S02E03.en.sdh.ass"
        work = dict(id=731422, kind="tv", name="霁桥", year="2018", seasons={"1": 3, "2": 6})
        entries = self.checked(dict(files=[sub, main], works=[work], nfo={}))["entries"]
        self.assertEqual(entries[main]["media"]["episode_id"], 731422203)
        self.assertIn("731422203", " ".join(entries[main]["evidence"]))
        self.assertEqual(entries[sub]["related"], main)
        self.assertEqual(
            entries[sub]["target"], "TV Shows/霁桥 (2018)/Season 02/霁桥 (2018) - S02E03.en.sdh.ass"
        )

    def test_disc_membership_and_nfo_are_preserved(self):
        root = "_Incoming/Cairnmere (1998)/"
        files = [
            root + p
            for p in (
                "BDMV/index.bdmv",
                "BDMV/STREAM/00001.m2ts",
                "BDMV/PLAYLIST/00001.mpls",
                "movie.nfo",
            )
        ]
        fields = dict(type="movie", title="Cairnmere", year="1998", tmdb=711433)
        scene = dict(files=files, works=[FILM], nfo={files[-1]: fields})
        result = self.checked(scene)
        entries = result["entries"]
        self.assertEqual(entries[files[0]]["disc"]["members"].keys(), set(files))
        self.assertEqual(entries[files[0]]["media"]["id"], FILM["id"])
        self.assertTrue(
            all(e["disc_anchor"] == files[0] and e["status"] == "move" for e in entries.values())
        )
        partial = self.checked(dict(scene, files=files[:2], nfo={}))
        self.assertNotEqual(partial["evidence"], result["evidence"])
        self.assertTrue(
            all(e["target"] == p and e["status"] == "review" for p, e in partial["entries"].items())
        )

    def test_failure_stage_only_and_original_entries_survive_replay_error(self):
        first = self.checked(SCENE)
        for invalid in (
            dict(SCENE, corrections={}),
            dict(SCENE, works=[dict(FILM, path=SCENE["files"][0])]),
        ):
            self.assertEqual(predict(invalid)["error"], "input")
        for method, stage in (("collect", "acquire"), ("calculate", "plan"), ("_replay", "replay")):
            with patch.object(pipeline, method, side_effect=RuntimeError("private-data")):
                result = predict(SCENE)
            self.assertNotIn(b"private-data", encoded(result))
            self.assertEqual(result["error"], stage)
            self.assertFalse(result["stable"])
            self.assertEqual(result["entries"], first["entries"] if stage == "replay" else {})
            self.assertEqual(result["replay"], {})
        self.assertEqual(result["evidence"], first["evidence"])

    def test_other_replay_differences_count_even_if_entries_are_identical(self):
        replay = pipeline._replay
        with patch.object(pipeline, "_replay", lambda *args: replace(replay(*args), review={})):
            result = predict(SCENE)
        self.assertEqual(result["entries"], result["replay"])
        self.assertFalse(result["stable"])
        self.assertEqual(result["error"], "mismatch")

    def test_stdin_batch_is_canonical_and_scenes_do_not_share_cache(self):
        scenes = [SCENE, dict(SCENE, works=[]), SCENE]
        results = [self.checked(scene) for scene in scenes]
        self.assertEqual(results[0], results[2])
        self.assertNotEqual(results[0]["evidence"], results[1]["evidence"])
        self.assertEqual(results[1]["entries"][SCENE["files"][0]]["status"], "review")
        output = subprocess.check_output(
            [sys.executable, "-B", "-m", "tests.blind_runner"], input=encoded(scenes)
        )
        self.assertEqual(output, encoded(results))
