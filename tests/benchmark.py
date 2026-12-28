"""Run the public acceptance suite from a checkout or an exported source archive."""

import argparse
import hashlib
import json
import math
import platform
import tomllib
from pathlib import Path

from reelnester.io import write, write_text
from tests import benchmark_corpus, benchmark_safety

ROOT = Path(__file__).resolve().parents[1]
SAFETY = ("M3", "M4", "M5", "M6", "M7")
COUNTS = {"M3", "M4", "M5"}
NAMES = (
    "归档准确率",
    "自动覆盖率",
    "意外丢失",
    "未授权覆盖",
    "额外变更",
    "中断恢复",
    "回滚",
    "离线复现",
    "决策可解释",
)
TARGETS = ("≥99.99%", "≥99%", "0", "0", "0", "100%", "100%", "100%", "100%")


def interval(k, n):
    """Wilson score interval for a two-sided 95% confidence level."""
    if not n:
        return None
    z = 1.959963984540054
    p = k / n
    center = p + z * z / (2 * n)
    radius = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n)
    scale = 1 + z * z / n
    return [max(0, (center - radius) / scale), min(1, (center + radius) / scale)]


def rate(rows, field, *, ci=False):
    failures = [
        r["id"]
        for r in rows
        if r["error"] or not r[field] or (field == "correct" and not (r["automatic"] and r["supported"]))
    ]
    n = len(rows)
    k = n - len(failures)
    result = dict(numerator=k, denominator=n, value=k / n if n else None, failures=failures, untested=[])
    if ci:
        result["ci95"] = interval(k, n)
    return result


def identification(rows):
    return dict(
        M1=rate([r for r in rows if r["automatic"]], "correct", ci=True),
        M2=rate([r for r in rows if r["supported"]], "correct", ci=True),
    )


def documented(scenarios, name, key):
    case = scenarios.get(name, {})
    if key not in case:
        return False
    if key == "M6":
        return case.get("injections") == (2 if name == "during-recovery" else 1)
    if key == "M4":
        return case.get("refused") is True
    return True


def score(rows, safety):
    metrics = identification(rows)
    scenarios = safety.get("scenarios", {})
    safe = not any(s.get("error") for s in scenarios.values())
    for key in SAFETY:
        item = dict(
            safety.get(key, dict(numerator=None, denominator=0, failures=[], untested=["missing"]))
        )
        k, n = item["numerator"], item["denominator"]
        cases = benchmark_safety.MATRIX[key]
        missing = [name for name in cases if not documented(scenarios, name, key)]
        if missing:
            item["untested"] = sorted(set(item["untested"] + missing))
        unit = benchmark_safety.FILES_PER_CASE if key == "M3" else 1
        if n != unit * len(cases) or not missing and k != sum(scenarios[name][key] for name in cases):
            item["untested"] = [*item["untested"], "inconsistent-total"]
        value = None
        if not item["untested"] and type(n) is int and n > 0 and type(k) is int and k >= 0:
            value = k if key in COUNTS else k / n
        item["value"] = value
        if value != (0 if key in COUNTS else 1) or item["failures"] or item["untested"]:
            safe = False
        metrics[key] = item
    metrics["M8"] = rate(rows, "replayed")
    metrics["M9"] = rate([r for r in rows if r["automatic"]], "explained")
    for item, target in zip(metrics.values(), TARGETS, strict=True):
        item["target"] = target

    def group(field):
        return {
            key: identification([r for r in rows if r[field] == key])
            for key in sorted({r[field] for r in rows})
        }

    counts = dict(
        objects=len(rows),
        files=sum(r["files"] for r in rows),
        review=sum(r["review"] for r in rows),
        unsupported=sum(not r["supported"] for r in rows),
        error=sum(r["error"] for r in rows),
    )
    return dict(
        metrics=metrics,
        safe=safe,
        counts=counts,
        strata=group("stratum"),
        splits=group("split"),
        scenarios=safety.get("scenarios", {}),
        objects=rows,
    )


def display(key, m):
    value = m["value"]
    if value is None:
        return "未测"
    result = str(value) if key in COUNTS else f"{value:.3%}"
    return f"{result} ({m['numerator']}/{m['denominator']})"


def confidence(m):
    return " – ".join(f"{n:.2%}" for n in m["ci95"]) if m.get("ci95") else "—"


def render(result):
    counts = result["counts"]
    lines = [
        f"# ReelNester {result['version']} · {result['platform']} · Python {result['python']}",
        "",
        f"样本 {result['corpus']} · {counts['objects']} 逻辑对象，{counts['files']} 个文件。",
        f"复核 {counts['review']}，范围外 {counts['unsupported']}，处理错误 {counts['error']}。",
        "小样本区间仅描述观测，不能证明达到产品目标。M3–M5 括号内为次数/暴露量。",
        "",
        "|指标|目标|观测|95% Wilson 区间|相对基线变化|失败或未测案例|",
        "|---|---|---|---|---|---|",
    ]
    for (key, m), name in zip(result["metrics"].items(), NAMES, strict=True):
        failed = ", ".join(m["failures"] + [f"{x} (未测)" for x in m["untested"]]) or "—"
        delta = m["delta"]
        change = "—" if delta is None else (f"{delta:+g}" if key in COUNTS else f"{delta:+.3%}")
        lines.append(f"|{key} {name}|{m['target']}|{display(key, m)}|{confidence(m)}|{change}|{failed}|")
    lines.extend(["", "|分层|M1|95% 区间|M2|95% 区间|", "|---|---|---|---|---|"])
    for group in ("splits", "strata"):
        for key, data in result[group].items():
            lines.append(
                f"|{key}|{display('M1', data['M1'])}|{confidence(data['M1'])}|{display('M2', data['M2'])}|{confidence(data['M2'])}|"
            )
    lines.extend(["", "M3–M7 安全检查" + ("通过。" if result["safe"] else "阻断构建。")])
    if result.get("errors"):
        lines.append("未完成的评测模块 " + ", ".join(result["errors"]))
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("build/benchmark"))
    args = parser.parse_args(argv)
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    baseline = tomllib.loads((ROOT / "examples/benchmark.toml").read_text(encoding="utf-8"))
    manifest = benchmark_corpus.manifest()
    digest = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    errors = []
    if manifest["version"] == baseline["corpus"] and digest != baseline["sha256"]:
        errors.append("manifest")
    try:
        measured = benchmark_corpus.evaluate()
    except Exception:
        measured = []
    # Never let an omitted row silently shrink the predeclared denominators.
    results = {r["id"]: r for r in measured}
    rows = []
    for split, batch in manifest["sets"].items():
        for obj in batch["objects"]:
            row = results.pop(obj["id"], None)
            if row is None:
                row = dict(
                    automatic=False,
                    correct=False,
                    replayed=False,
                    explained=False,
                    error=True,
                    review=False,
                )
            rows.append(
                dict(
                    row,
                    id=obj["id"],
                    split=split,
                    stratum=obj["stratum"],
                    supported=obj["supported"],
                    files=len(obj["paths"]),
                )
            )
    if results or len(measured) != len(rows) or any(r["error"] for r in rows):
        errors.append("corpus")
    try:
        safety = benchmark_safety.evaluate()
    except Exception:
        errors.append("safety")
        safety = {}
    result = score(rows, safety)
    result.update(
        schema=1,
        version=project["version"],
        platform=platform.system(),
        python=platform.python_version(),
        corpus=benchmark_corpus.VERSION,
        sha256=digest,
        baseline=baseline["version"],
        errors=errors,
        ok=result["safe"] and not errors and bool(rows),
    )
    for key, m in result["metrics"].items():
        prior = baseline.get(key) if digest == baseline["sha256"] else None
        m["delta"] = m["value"] - prior if prior is not None and m["value"] is not None else None
    write(args.out / "manifest.json", manifest)
    write(args.out / "results.json", result)
    report = render(result)
    write_text(args.out / "results.md", report)
    print(report)
    return int(not result["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
