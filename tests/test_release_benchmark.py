"""Acceptance accounting tested on development cases only, never on the blind set."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import release_benchmark as suite
from tests.blind_scoring import score
from tests.test_benchmark import safety
from tests.test_blind_runner import FILM, SCENE, predict

MOVIE = dict(
    paths=SCENE["files"],
    work=FILM["id"],
    season=None,
    episode=None,
    version="",
    disc=False,
    stratum="movie",
    status="move",
    supported=True,
    targets=["Movies/Cairnmere (1998)/Cairnmere (1998).mkv"],
)


def measure(scene=SCENE, label=MOVIE, prediction=None, matrix=None):
    return score(
        [scene],
        [[label]],
        [predict(scene) if prediction is None else prediction],
        safety() if matrix is None else matrix,
    )


class Scoring(unittest.TestCase):
    def test_held_group_does_not_require_an_unverified_link(self):
        paths = ["_Incoming/Unnamed.2009" + ext for ext in (".mkv", ".zh.srt")]
        scene = dict(files=paths, works=[], nfo={})
        label = dict(
            MOVIE,
            paths=paths,
            work=None,
            status="review",
            targets=["_Review/NeedsIdentification/" + p for p in paths],
        )
        result = measure(scene, label)
        metrics = result["metrics"]
        self.assertIsNone(metrics["M1"]["value"])
        self.assertEqual(metrics["M2"]["value"], 0)
        self.assertEqual(metrics["M8"]["value"], 1)
        self.assertIsNone(metrics["M9"]["value"])
        changed = predict(scene)
        for which in ("entries", "replay"):
            changed[which][paths[1]]["related"] = "another.mkv"
        self.assertEqual(measure(scene, label, changed)["metrics"]["M8"]["value"], 0)

    def test_trace_covers_normalized_input_title_but_requires_exact_identity_evidence(self):
        scene = dict(SCENE, files=["_Incoming/CAFE\u0301.1998.mkv"], works=[dict(FILM, name="Café")])
        label = dict(MOVIE, paths=scene["files"], targets=["Movies/Café (1998)/Café (1998).mkv"])
        prediction = predict(scene)
        result = measure(scene, label, prediction)
        for key in ("M1", "M2", "M8", "M9"):
            self.assertEqual(result["metrics"][key]["value"], 1, key)
        for which in ("entries", "replay"):
            prediction[which][label["paths"][0]]["evidence"] = ["精确片名或已核实别名 CAFÉ"]
        self.assertEqual(measure(scene, label, prediction)["metrics"]["M9"]["value"], 0)

    def test_replay_failure_preserves_first_pass_including_wrong_destination(self):
        pred = dict(predict(SCENE), error="replay", replay={}, stable=False)
        result = measure(prediction=pred)
        self.assertFalse(result["ok"])
        self.assertEqual(result["metrics"]["M1"]["value"], 1)
        self.assertEqual(result["metrics"]["M8"]["value"], 0)
        pred["entries"][SCENE["files"][0]]["target"] = "Movies/Other/Other.mkv"
        metrics = measure(prediction=pred)["metrics"]
        self.assertEqual(metrics["M1"]["denominator"], 1)
        self.assertEqual(metrics["M1"]["value"], 0)
        self.assertEqual(metrics["M2"]["value"], 0)
        self.assertEqual(metrics["M9"]["value"], 1)

    def test_false_acceptance_missing_row_and_inconsistent_partition(self):
        out_of_scope = dict(MOVIE, supported=False, work=None, status="review")
        metrics = measure(label=out_of_scope)["metrics"]
        self.assertEqual(metrics["M1"]["value"], 0)
        self.assertIsNone(metrics["M2"]["value"])
        for predictions in ([], [predict(SCENE), predict(SCENE)], [{}]):
            result = score([SCENE], [[MOVIE]], predictions, safety())
            self.assertFalse(result["ok"])
            self.assertEqual(result["metrics"]["M2"]["denominator"], 1)
        for group in ([MOVIE, MOVIE], [], [dict(MOVIE, paths=["other"])]):
            with self.assertRaises(ValueError):
                score([SCENE], [group], [], safety())

    def test_disc_counts_once_and_every_file_must_remain_in_the_group(self):
        paths = [
            "_Incoming/Cairnmere (1998)/" + name
            for name in (
                "BDMV/index.bdmv",
                "BDMV/PLAYLIST/00001.mpls",
                "BDMV/STREAM/00001.m2ts",
                "movie.nfo",
            )
        ]
        nfo = dict(type="movie", title="Cairnmere", year="1998", tmdb=FILM["id"])
        scene = dict(SCENE, files=paths, nfo={paths[-1]: nfo})
        obj = dict(
            MOVIE, disc=True, paths=paths, targets=[p.replace("_Incoming", "Movies") for p in paths]
        )
        prediction = predict(scene)
        result = measure(scene, obj, prediction)
        self.assertEqual(result["counts"]["files"], 4)
        self.assertEqual(result["counts"]["objects"], 1)
        for key in ("M1", "M2", "M8", "M9"):
            self.assertEqual(result["metrics"][key]["value"], 1, key)
        for which in ("entries", "replay"):
            prediction[which][paths[-1]].pop("disc_anchor", None)
        self.assertEqual(measure(scene, obj, prediction)["metrics"]["M1"]["value"], 0)

    def test_safety_stops_on_missing_injection_and_independent_evidence(self):
        pred = predict(SCENE)
        result = measure(prediction=pred)
        self.assertTrue(result["ok"])
        self.assertFalse(result["release_ready"])
        self.assertEqual(result["metrics"]["M1"]["verdict"], "insufficient")
        for name, field in (
            ("during-recovery", "injections"),
            ("occupied", "refused"),
            ("control", "M5"),
        ):
            matrix = safety()
            del matrix["scenarios"][name][field]
            result = measure(matrix=matrix, prediction=pred)
            self.assertFalse(result["ok"])
            self.assertFalse(result["safe"])
            self.assertFalse(result["release_ready"])

    def test_inconsistent_cells_must_not_cancel_out_in_the_total(self):
        matrix = safety()
        matrix["scenarios"]["before-write"]["M6"] = 0
        matrix["scenarios"]["during-recovery"]["M6"] = 2
        result = measure(matrix=matrix)
        self.assertFalse(result["ok"])
        self.assertIsNone(result["metrics"]["M6"]["value"])

    def test_whole_replay_and_multiple_case_variants_of_a_name(self):
        scene = dict(SCENE, files=["_Incoming/Cairnmere/CAIRNMERE.1998.mkv"])
        label = dict(MOVIE, paths=scene["files"])
        prediction = predict(scene)
        result = measure(scene, label, prediction)
        self.assertEqual(result["metrics"]["M9"]["value"], 1)
        mismatch = dict(prediction, stable=False, error="mismatch")
        result = measure(scene, label, mismatch)
        self.assertEqual(result["counts"]["stable"], 0)
        self.assertEqual(result["metrics"]["M8"]["value"], 0)
        self.assertEqual(result["metrics"]["M1"]["value"], 1)
        for source in ("entries", "replay"):
            row = prediction[source][scene["files"][0]]
            row["evidence"] = [e for e in row["evidence"] if not e.startswith("文件名 ")]
        self.assertEqual(measure(scene, label, prediction)["metrics"]["M9"]["value"], 0)


class Reproduction(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / "report"
        self.frozen = dict(
            suite.fingerprints(),
            inputs=suite.digest(suite.encode([SCENE])),
            labels=suite.digest(suite.encode([[MOVIE]])),
        )
        for mock in (
            patch.object(suite, "_freeze", return_value=self.frozen),
            patch("tests.blind_inputs.inputs", return_value=[SCENE]),
            patch("tests.blind_labels.labels", side_effect=self.annotate),
            patch.object(suite.benchmark_safety, "evaluate", return_value=safety()),
            patch("sys.stdout", io.StringIO()),
        ):
            self.enterContext(mock)

    def annotate(self):
        # Even this single development prediction must already be sealed.
        recorded = (self.out / "predictions.sha256").read_text().split()[0]
        self.assertEqual(recorded, suite.digest((self.out / "predictions.json").read_bytes()))
        return [[MOVIE]]

    def invoke(self, code, *args):
        self.assertEqual(suite.main(["--out", str(self.out), *args]), code)
        return json.loads((self.out / "results.json").read_bytes())

    def test_measurement_and_release_are_separate_and_never_reuse_an_old_report(self):
        first = self.invoke(0)
        self.assertTrue(first["ok"])
        self.assertTrue(first["same_product"])
        self.assertFalse(first["release_ready"])
        self.assertGreater(first["resources"]["peak_rss_bytes"], 0)
        with self.assertRaises(SystemExit) as failure:
            with patch("sys.stderr"):
                suite.main(["--out", str(self.out)])
        self.assertEqual(failure.exception.code, 1)
        self.assertEqual(first, json.loads((self.out / "results.json").read_bytes()))
        self.out = self.out.with_name("gate")
        second = self.invoke(2, "--require-targets")
        self.assertEqual(first["prediction_sha256"], second["prediction_sha256"])
        self.assertEqual(first["metrics"], second["metrics"])

    def test_regression_only_relaxes_runtime_identity(self):
        self.frozen["product"] = "0" * 64
        self.assertEqual(self.invoke(1)["errors"], ["freeze"])
        self.assertFalse((self.out / "predictions.json").exists())
        self.out = self.out.with_name("reviewed")
        self.assertFalse(self.invoke(0, "--regression")["same_product"])
        for key, stage in (("inputs", "inputs"), ("labels", "labels"), ("protocol", "freeze")):
            self.out = self.out.with_name(key)
            with patch.dict(self.frozen, {key: "0" * 64}):
                result = self.invoke(1, "--regression")
                self.assertEqual(result["errors"], [stage])
                self.assertFalse(result["safe"])
                self.assertFalse(result["release_ready"])

    def test_runner_failure_leaves_only_a_sanitized_diagnostic(self):
        with patch.object(suite, "predict", side_effect=ValueError("sensitive-error")):
            result = self.invoke(1)
        self.assertEqual(result["errors"], ["prediction"])
        for name in ("results.json", "results.md"):
            text = (self.out / name).read_text(encoding="utf-8")
            self.assertNotIn("sensitive-error", text)
            self.assertNotIn(str(self.out), text)
            self.assertIn("prediction", text)

    def test_invalid_manifest_values_never_enter_public_reports(self):
        for name, options in (("product", ()), ("extra", ()), ("product", ("--regression",))):
            with self.subTest(name=name, options=options):
                self.out = self.out.with_name(name + str(len(options)))
                with patch.dict(self.frozen, {name: "/synthetic/canary"}):
                    result = self.invoke(1, *options)
                self.assertEqual(result["errors"], ["freeze"])
                for report in ("results.json", "results.md"):
                    self.assertNotIn(b"canary", (self.out / report).read_bytes())

    def test_version_is_checked_before_any_diagnostics(self):
        bad = {"project": {"version": "/synthetic/project-version"}}
        for name, extra, args in (
            ("ok", {}, []),
            ("invalid", {"other": "x"}, []),
            ("regression", {}, ["--regression"]),
        ):
            with (
                self.subTest(name=name),
                patch.dict(self.frozen, extra),
                patch.object(suite.tomllib, "loads", return_value=bad),
            ):
                self.out = self.out.with_name(name)
                with patch("sys.stdout", io.StringIO()) as console:
                    result = self.invoke(1, *args)
                self.assertNotIn("version", result)
                self.assertFalse((self.out / "predictions.json").exists())
                self.assertNotIn("project-version", console.getvalue())
                for report in ("results.json", "results.md"):
                    self.assertNotIn(b"project-version", (self.out / report).read_bytes())

    def test_ascii_console_does_not_change_gate_or_utf8_report(self):
        with io.TextIOWrapper(io.BytesIO(), encoding="ascii") as stream, patch("sys.stdout", stream):
            self.assertFalse(self.invoke(2, "--require-targets")["release_ready"])
        self.assertIn("发行阻断项", (self.out / "results.md").read_text(encoding="utf-8"))

    def test_different_release_version_requires_explicit_regression(self):
        with patch.object(suite.tomllib, "loads", return_value={"project": {"version": "0.3.0"}}):
            self.assertEqual(self.invoke(1)["errors"], ["freeze"])
            self.out = self.out.with_name("new-release")
            self.assertFalse(self.invoke(0, "--regression")["same_product"])

    def test_unsafe_target_blocks_even_when_measurement_completed(self):
        matrix = safety()
        matrix["scenarios"]["occupied"]["M4"] = 1
        matrix["M4"].update(numerator=1, failures=["occupied"])
        with patch.object(suite.benchmark_safety, "evaluate", return_value=matrix):
            result = self.invoke(1)
        self.assertEqual(result["errors"], [])
        self.assertFalse(result["safe"])
        self.assertIn("M4-miss", result["blockers"])
