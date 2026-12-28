"""Reproduce the v1.0 assessment offline. A successful measurement is not a release approval."""

import argparse
import hashlib
import json
import os
import platform
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

from tests import benchmark, benchmark_safety, blind_scoring

ROOT = Path(__file__).resolve().parents[1]
CANDIDATE = "85bd52af0d22af224584c3d1bb5b93139e10294f"
CANDIDATE_VERSION = "0.2.0"
CORPUS = "release-challenge-1"
RUNNER = ("tests/__init__.py", "tests/blind_runner.py", "tests/test_planner.py")
PROTOCOL = RUNNER + (
    "tests/benchmark.py",
    "tests/benchmark_corpus.py",
    "tests/benchmark_safety.py",
    "tests/blind_scoring.py",
    "tests/release_benchmark.py",
)
VERDICTS = {"pass": "通过", "miss": "未达", "insufficient": "证据不足", "untested": "未测"}


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sources(files):
    return digest(encode({name: digest((ROOT / name).read_bytes()) for name in files}))


def product():
    return sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "reelnester").glob("*.py")) + [
        "reelnester/tmdb.svg"
    ]


def fingerprints():
    return dict(
        corpus=CORPUS,
        candidate=CANDIDATE,
        product=sources(product()),
        protocol=sources(PROTOCOL),
        fixture=sources(["tests/blind_inputs.py", "tests/blind_labels.py"]),
    )


def predict(inputs):
    """The child has only the runtime, snapshot adapter and unlabelled scenes."""
    with tempfile.TemporaryDirectory() as home:
        folder = Path(home)
        for name in [*product(), *RUNNER]:
            target = folder / name
            target.parent.mkdir(exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        return subprocess.run(
            [sys.executable, "-B", "-S", "-m", "tests.blind_runner"],
            input=inputs,
            capture_output=True,
            env=dict(PATH=os.defpath, HOME=home, TMPDIR=home, PYTHONUTF8="1"),
            cwd=home,
            timeout=600,
            check=True,
        ).stdout


def _usage():
    own = resource.getrusage(resource.RUSAGE_SELF)
    child = resource.getrusage(resource.RUSAGE_CHILDREN)
    return (
        time.perf_counter(),
        own.ru_utime + own.ru_stime + child.ru_utime + child.ru_stime,
        max(own.ru_maxrss, child.ru_maxrss) * (1 if sys.platform == "darwin" else 1024),
    )


def _freeze():
    return tomllib.loads((ROOT / "examples/release-benchmark.toml").read_text(encoding="utf-8"))


def _measure(result, out, regression):
    stage = "freeze"
    try:
        frozen = _freeze()
        version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
            "version"
        ]
        observed = fingerprints()
        same_product = frozen["product"] == observed["product"] and version == CANDIDATE_VERSION
        # Never copy unvalidated configuration into diagnostics, even for a regression run.
        if (
            set(frozen) != {*observed, "inputs", "labels"}
            or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc|\.post|\.dev)[0-9]+)*", version)
            or not re.fullmatch("[0-9a-f]{64}", frozen["product"])
            or (not regression and not same_product)
            or any(frozen[k] != v for k, v in observed.items() if k != "product")
        ):
            raise ValueError("source mismatch")

        stage = "inputs"
        from tests.blind_inputs import inputs

        scenes = inputs()
        raw = encode(scenes)
        observed["inputs"] = digest(raw)
        if observed["inputs"] != frozen["inputs"]:
            raise ValueError("input mismatch")
        (out / "inputs.json").write_bytes(raw)

        stage = "prediction"
        predictions = predict(raw)
        result["prediction_sha256"] = digest(predictions)
        (out / "predictions.json").write_bytes(predictions)
        (out / "predictions.sha256").write_text(result["prediction_sha256"] + "  predictions.json\n")

        # Only after persisting predictions, load the independently checked annotations.
        stage = "labels"
        from tests.blind_labels import labels

        truth = labels()
        raw = encode(truth)
        observed["labels"] = digest(raw)
        if observed != dict(frozen, product=observed["product"]):
            raise ValueError("label mismatch")
        result.update(version=version, frozen=frozen, observed=observed, same_product=same_product)
        (out / "labels.json").write_bytes(raw)

        stage = "safety"
        safety = benchmark_safety.evaluate()
        stage = "scoring"
        result.update(blind_scoring.score(scenes, truth, json.loads(predictions), safety))
    except Exception:
        # Module errors can include absolute paths. Preserve the failed stage, never the exception.
        result.update(ok=False, safe=False, release_ready=False, errors=[stage], blockers=["incomplete"])


def evaluate(out, regression=False):
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    start, cpu, _ = _usage()
    result = dict(
        schema=1,
        corpus=CORPUS,
        platform=platform.system(),
        machine=platform.machine(),
        python=platform.python_version(),
        regression=regression,
    )
    _measure(result, out, regression)
    finish, total_cpu, peak = _usage()
    result["resources"] = dict(
        wall_s=round(finish - start, 6), cpu_s=round(total_cpu - cpu, 6), peak_rss_bytes=peak
    )
    (out / "results.json").write_bytes(encode(result))
    (out / "results.md").write_text(render(result), encoding="utf-8")
    return result


def render(result):
    usage = result["resources"]
    lines = [
        f"# ReelNester · {CORPUS} · {result['platform']} {result['machine']} · Python {result['python']}",
        "",
        f"墙钟 {usage['wall_s']:.3f} 秒，CPU {usage['cpu_s']:.3f} 秒，"
        f"单进程最大峰值 RSS {usage['peak_rss_bytes'] / 1048576:.2f} MiB。",
    ]
    if result["errors"]:
        lines.append("评测未完成，禁止放行。请核对 " + "、".join(result["errors"]) + "。")
    if "metrics" not in result:
        return "\n".join(lines) + "\n"
    c = result["counts"]
    lines.extend(
        [
            f"产品版本 {result['version']}。程序与冻结候选"
            + ("相同。" if result["same_product"] else "不同，仅作回归。"),
            f"预测 SHA-256 为 `{result['prediction_sha256']}`。",
            f"{c['scenes']} 个场景，{c['objects']} 个对象，{c['files']} 个文件。支持 {c['supported']}，"
            f"范围外 {c['unsupported']}，自动 {c['automatic']}，复核 {c['review']}，首轮条目缺失或无效 {c['error']}。",
            f"重放一致 {c['stable']}/{c['objects']}。M8 还要求符合预标处置。",
            "M3–M7 安全矩阵" + ("通过。" if result["safe"] else "阻断。"),
            "发行阻断项 " + "、".join(result["blockers"]) + "。",
            "",
            "|指标|目标|观测|95% Wilson 区间|判定|差距或未测示例|",
            "|---|---|---|---|---|---|",
        ]
    )
    for i, name in enumerate(benchmark.NAMES, 1):
        key = f"M{i}"
        m = result["metrics"][key]
        examples = "、".join((m["failures"] + m["untested"])[:3]) or "—"
        lines.append(
            f"|{key} {name}|{m['target']}|{benchmark.display(key, m)}|{benchmark.confidence(m)}|"
            f"{VERDICTS[m['verdict']]}|{examples}|"
        )
    lines.extend(
        [
            "",
            "M3–M5 是事件数及暴露量，M6–M7 是固定场景，均无抽样区间。零分母未测。"
            "同作品内的对象可能相关。目的抽样的区间只描述本集，不能认证总体目标。"
            "本集没有同口径的早期盲测基线，不与旧语料计算百分点变化。",
            "",
            "|分层|场景|M1|95% 区间|M2|95% 区间|",
            "|---|---|---|---|---|---|",
        ]
    )
    for name, group in result["strata"].items():
        a, b = group["M1"], group["M2"]
        lines.append(
            f"|{name}|{group['scenes']}|{benchmark.display('M1', a)}|{benchmark.confidence(a)}|"
            f"{benchmark.display('M2', b)}|{benchmark.confidence(b)}|"
        )
    lines.extend(
        [
            "",
            "|安全场景|中断次数|M3 丢失|M4 覆盖|M5 重跑变更|M6 恢复|M7 回滚|",
            "|---|---|---|---|---|---|---|",
        ]
    )
    for name in benchmark_safety.CASES:
        scene = result["scenarios"].get(name, {})
        cells = [name, str(scene.get("injections", "未测"))]
        for key, cases in benchmark_safety.MATRIX.items():
            if name not in cases:
                cell = "—"
            elif name in result["metrics"][key]["untested"]:
                cell = "未测"
            elif key in {"M6", "M7"}:
                cell = "通过" if scene[key] == 1 else "失败"
            else:
                cell = str(scene[key])
            cells.append(cell)
        lines.append("|" + "|".join(cells) + "|")
    lines.extend(
        [
            "",
            "安全场景使用另一组合成文件和本地临时目录。每行核对 5 条原路径。"
            "未测实体 NAS、断电、SMB/NFS 或多人写入。",
            "示例编号的两段分别为从 1 起算的场景号和组内对象号。详见 results.json、labels.json 与 predictions.json。",
        ]
    )
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path, help="new private result directory")
    parser.add_argument("--regression", action="store_true", help="allow a different product revision")
    parser.add_argument(
        "--require-targets", action="store_true", help="also fail on unmet or unproven goals"
    )
    args = parser.parse_args(argv)
    try:
        result = evaluate(args.out, args.regression)
    except OSError:
        parser.exit(1, "Use a new, writable output directory.\n")
    try:
        print(render(result), end="")
    except UnicodeEncodeError:
        print("See results.md (UTF-8) in the selected output directory.")
    if not result["ok"]:
        return 1
    return 2 if args.require_targets and not result["release_ready"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
