"""Paired offline auxiliary identification benchmark. See docs/clues-blind.md."""

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from .clues_cases import CASES, CATALOG, FONT, VERSION, VOICE, WORKS, files, key, prepare, save

ROOT = Path(__file__).resolve().parents[1]
ARMS = ("off", "on")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def software(data):
    def version(tool):
        output = subprocess.check_output([tool, "-version" if tool != "tesseract" else "--version"])
        return output.decode().splitlines()[0]

    def tree(paths):
        return hashlib.sha256(
            "".join(f"{p.name} {digest(p)}\n" for p in sorted(paths)).encode()
        ).hexdigest()

    try:
        speech = importlib.metadata.version("pocketsphinx")
    except importlib.metadata.PackageNotFoundError:
        speech = None
    return dict(
        platform=platform.system(),
        release=platform.release(),
        machine=platform.machine(),
        python=platform.python_version(),
        ffmpeg=version("ffmpeg"),
        ffprobe=version("ffprobe"),
        tesseract=version("tesseract") if shutil.which("tesseract") else None,
        voice=VOICE,
        font=digest(FONT),
        pocketsphinx=speech,
        ocr_lang="eng",
        ocr_data=digest(data / "eng.traineddata") if (data / "eng.traineddata").is_file() else None,
        product=tree((ROOT / "reelnester").glob("*.py")),
        benchmark=tree([Path(__file__), Path(__file__).with_name("clues_cases.py")]),
    )


def cli(tmp, action, *args, replay=False):
    """Use wait4 for this child, not a cumulative high-water mark for all previous runs."""
    config = tmp / ("replay.toml" if replay else "library.toml")
    cmd = [sys.executable, "-B", "-m", "reelnester", action, "--config", config, *args]
    env = dict(PATH=os.environ["PATH"], HOME=str(tmp), TMPDIR=str(tmp), PYTHONDONTWRITEBYTECODE="1")
    with tempfile.TemporaryFile() as out:
        start = time.perf_counter()
        with subprocess.Popen(cmd, env=env, cwd=ROOT, stdout=out, stdin=subprocess.DEVNULL) as child:
            _, status, usage = os.wait4(child.pid, 0)
            elapsed = time.perf_counter() - start
            child.returncode = os.waitstatus_to_exitcode(status)
            if child.returncode:
                raise RuntimeError(f"{action} failed, exit {child.returncode}")
        out.seek(0)
        result = json.load(out)
    return result, dict(
        wall_s=elapsed,
        cpu_user_s=usage.ru_utime,
        cpu_system_s=usage.ru_stime,
        peak_rss_bytes=usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024),
        ru_inblock=usage.ru_inblock,
        sample_bytes=0,
    )


def prior(item):
    ids = set()
    for line in item["evidence"]:
        if match := re.fullmatch(r"(片名候选 )?TMDB ((?:movie|tv)/[0-9]+) · .+ \([0-9]{4}\)", line):
            if match[1] or item["reason"] == "多个候选均符合，需确认版本或年份":
                ids.add(match[2])
    return sorted(ids)


def decision(case, entry, attachment):
    """No inferred label from the preview. Review and its sidecar must retain their paths together."""
    status, target = entry.get("status"), entry.get("target", "")
    media = entry.get("media", {})
    auto = bool(status in ("move", "duplicate") or media or target.startswith(("Movies/", "TV Shows/")))
    if case.caption and not case.embedded:
        auto |= attachment.get("status") == "move"
    if case.auto:
        w = WORKS[case.expected]
        label = f"{w['name']} ({w['year']})"
        dst = f"Movies/{label}/{label}"
        expected = dict(
            kind=w["kind"],
            id=w["id"],
            name=w["name"],
            year=str(w["year"]),
            season=None,
            episode=None,
            version="",
        )
        ok = status == "move" and expected.items() <= media.items() and not media.get("edition")
        ok = ok and target == dst + ".mkv"
        if case.caption:
            ok = (
                ok
                and attachment.get("status") == "move"
                and attachment.get("related") == case.path
                and attachment.get("target") == dst + ".en.srt"
            )
    else:
        ok = status == "review" and not auto and target == "_Review/NeedsIdentification/" + case.path
        if case.caption and not case.embedded:
            ok = (
                ok
                and attachment.get("status") == "review"
                and not attachment.get("related")
                and attachment.get("target") == "_Review/NeedsIdentification/" + case.srt
            )
    evidence = entry.get("evidence", [])
    explained = bool(
        entry.get("reason")
        and target
        and f"文件名 {Path(case.path).name}" in evidence
        and any(t.startswith("精确片名或已核实别名 ") for t in evidence)
        and media
        and f"TMDB {key(media)} · {media['name']} ({media['year']})" in evidence
    )
    if case.caption and not case.embedded:
        explained = bool(
            explained
            and attachment.get("reason")
            and attachment.get("evidence")
            and attachment.get("target")
            and attachment.get("related") == case.path
        )
    return dict(auto=auto, correct=bool(ok), explained=explained, status=status, target=target)


def archive(state):
    plan, repeat = (read(folder / "plan.json") for folder in (state, state / "repeat"))
    review, rerun = (read(folder / "review.json") for folder in (state, state / "repeat"))
    verification = read(state / "verification.json")
    rows = {}
    for c in CASES:
        entries = plan["entries"]
        item = decision(c, entries.get(c.path, {}), entries.get(c.srt, {}))
        paths = [c.path] + ([c.srt] if c.caption and not c.embedded else [])
        replay = all(
            entries.get(p) == repeat["entries"].get(p)
            and review["items"].get(p) == rerun["items"].get(p)
            for p in paths
        )
        replay = replay and verification["ok"] and verification["replayed"]
        rows[c.path] = dict(item, replay=replay, m8=item["correct"] and replay)
    return rows, review["items"]


def score(case, ids, error=False):
    truth = case.expected.split()
    if error:
        return "E"
    if len(truth) == 1:
        if len(ids) != 1:
            return "U"
        return "W" if ids == truth else "L"
    if not ids:
        return "abstain"
    if len(ids) == 1:
        return "wrong_unique"
    return "expected_set" if sorted(truth) == ids else "wrong_set"


def observations(case, item):
    candidates = item.get("candidates", [])
    ids = sorted(key(c) for c in candidates)
    sources = [
        {k: s.get(k) for k in ("source", "status", "sample_bytes")} for s in item.get("sources", [])
    ]
    bad = {s["source"] for s in sources} != set(case.requested) or any(
        s["status"] not in ("ok", "empty") or type(s["sample_bytes"]) is not int or s["sample_bytes"] < 0
        for s in sources
    )
    bad |= any(
        key(c) not in WORKS
        or WORKS[key(c)]["name"] != c["name"]
        or str(WORKS[key(c)]["year"]) != str(c["year"])
        for c in candidates
    )
    status = "none" if not ids else "unique" if len(ids) == 1 else "ambiguous"
    bad |= item.get("status") != status or len(ids) != len(set(ids))
    return dict(candidates=ids, score=score(case, ids, bad), status=item.get("status"), sources=sources)


def ratio(n, d):
    if not d:
        return dict(n=n, d=d, value=None, wilson95=None)
    z, p = 1.959963984540054, n / d
    a = p + z * z / (2 * d)
    b = z * math.sqrt((p * (1 - p) + z * z / (4 * d)) / d)
    return dict(
        n=n,
        d=d,
        value=p,
        wilson95=[max(0, (a - b) / (1 + z * z / d)), min(1, (a + b) / (1 + z * z / d))],
    )


def summary(rows, arm):
    archive = [r["archive"][arm] for r in rows]
    auto = [a for a in archive if a["auto"]]
    correct = sum(a["correct"] for a in auto)
    n = [r for r in rows if r["layer"] != "auto" and len(r["truth"]) == 1]
    r = [r for r in rows if len(r["truth"]) != 1]
    hits = Counter(row[arm]["score"] for row in n)
    negatives = Counter(row[arm]["score"] for row in r)
    unique = hits["W"] + hits["L"]
    all_unique = unique + negatives["wrong_unique"]
    return dict(
        M1=ratio(correct, len(auto)),
        M2=ratio(correct, len(archive)),
        M8=ratio(sum(a["m8"] for a in archive), len(archive)),
        M9=ratio(sum(a["explained"] for a in auto), len(auto)),
        review=sum(a["status"] == "review" for a in archive),
        N=len(n),
        hits={k: hits[k] for k in ("W", "L", "U", "E")},
        hit=ratio(hits["W"], len(n)),
        coverage=ratio(unique, len(n)),
        accuracy=ratio(hits["W"], unique),
        R=len(r),
        controls={
            k: negatives[k] for k in ("abstain", "expected_set", "wrong_unique", "wrong_set", "E")
        },
        all_accuracy=ratio(hits["W"], all_unique),
        all_coverage=ratio(all_unique, len(n) + len(r)),
    )


def paired(rows):
    result = {arm: summary(rows, arm) for arm in ARMS}
    result["delta_pp"] = {}
    for k in ("M1", "M2", "M8", "M9", "hit", "coverage", "accuracy", "all_accuracy", "all_coverage"):
        a, b = (result[arm][k]["value"] for arm in ARMS)
        result["delta_pp"][k] = None if a is None or b is None else (b - a) * 100
    return result


def experiment(tmp, data):
    state = tmp / "state"
    media = tmp / "media"
    inventory = prepare(tmp)
    manifest = dict(
        version=VERSION,
        catalog=CATALOG,
        cases=[asdict(c) for c in CASES],
        media=inventory,
        targets=digest(tmp / "targets.json"),
        cache=files(state / "cache"),
    )
    _, off = cli(tmp, "all")
    before, review = archive(state)
    first, _ = cli(tmp, "preflight")
    snapshot = files(state)
    paths = {c.path for c in CASES if not c.auto}
    response, cost = cli(
        tmp, "clues", "--targets", tmp / "targets.json", "--ocr-data", data, "--ocr-lang", "eng"
    )
    current = files(state)
    tests = dict(
        snapshot_unchanged=all(current.get(k) == v for k, v in snapshot.items()),
        media_unchanged=inventory == files(media),
        preview_review=paths <= review.keys(),
        fixed_inputs=manifest["targets"] == digest(tmp / "targets.json"),
    )
    report = read(state / response["report"])
    tests["report"] = report["items"] == response["items"] and (state / response["page"]).is_file()
    second, _ = cli(tmp, "preflight")
    tests["authorization_unchanged"] = first == second and bool(first["fingerprint"])
    after, _ = archive(state)
    tests["same_decisions"] = before == after
    # Replay without the library or original request. The ID and state are the only inputs.
    files_before_replay = files(state)
    media.rename(tmp / "detached")
    (tmp / "targets.json").unlink()
    replay, _ = cli(tmp, "clues", "--replay", response["id"], replay=True)
    replayed_state = files(state)
    tests["replay_read_only"] = all(replayed_state.get(k) == v for k, v in files_before_replay.items())
    tests["replay"] = response["id"] == replay["id"] and response["items"] == replay["items"]
    observed = {it["path"]: it for it in response["items"]}
    tests["complete"] = observed.keys() == paths and len(observed) == len(response["items"])
    rows = []
    for case in CASES:
        path = case.path
        row = dict(
            path=path,
            layer=case.layer,
            truth=case.expected.split(),
            archive=dict(off=before[path], on=after[path]),
        )
        if not case.auto:
            ids = prior(review[path]) if path in review else []
            row["off"] = dict(candidates=ids, score=score(case, ids, error=path not in review))
            row["on"] = observations(case, observed.get(path, {}))
            cost["sample_bytes"] += sum(
                s["sample_bytes"]
                for s in row["on"]["sources"]
                if type(s["sample_bytes"]) is int and s["sample_bytes"] >= 0
            )
        rows.append(row)
    tests["engines"] = all(row["on"]["score"] != "E" for row in rows if "on" in row)
    tests["expected_decisions"] = all(
        a["m8"] and (not a["auto"] or a["explained"]) for r in rows for a in r["archive"].values()
    )
    total = {k: max(v, cost[k]) if k == "peak_rss_bytes" else v + cost[k] for k, v in off.items()}
    sizes = {
        ext: sum((tmp / "detached" / p).stat().st_size for p in inventory if p.endswith(ext))
        for ext in (".mkv", ".srt")
    }
    layers = {
        layer: paired([r for r in rows if r["layer"] == layer])
        for layer in sorted({r["layer"] for r in rows})
    }
    return dict(
        manifest=manifest,
        checks=tests,
        summary=paired(rows),
        layers=layers,
        rows=rows,
        resources=dict(input_bytes=sizes, off=off, clues=cost, on=total),
    )


def markdown(result):
    lines = [
        f"# 本地识别盲测 {VERSION}",
        "",
        "## 自动归档与候选",
        "",
        "|分层|线索|M1|M2|M8|M9|N|W/L/U/E|唯一命中|唯一覆盖|唯一准确|R|暂留/歧义/误选/误提示/失败|",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]

    def pct(s, k):
        v = s[k]
        return f"{v['n']}/{v['d']} ({v['value']:.1%})" if v["d"] else "未测"

    for name, group in {"全部": result["summary"], **result["layers"]}.items():
        for arm in ARMS:
            s = group[arm]

            marks = "/".join(map(str, s["hits"].values()))
            control = "/".join(map(str, s["controls"].values()))
            lines.append(
                f"|{name}|{arm}|{pct(s, 'M1')}|{pct(s, 'M2')}|{pct(s, 'M8')}|{pct(s, 'M9')}|{s['N']}|{marks}|"
                f"{pct(s, 'hit')}|{pct(s, 'coverage')}|{pct(s, 'accuracy')}|{s['R']}|{control}|"
            )
    lines += [
        "",
        "复核仍计入 M2 分母。N 为能从内容确认唯一作品的样本，R 为应保留复核的歧义及负例。"
        "W、L、U、E 分别表示唯一正确、唯一误选、未决、执行或协议失败。"
        "分母为零时未测。Wilson 95% 区间和两臂百分点变化见 JSON。合成样本不证明产品总体达标。",
        "",
        "## 全部复核视频（含 R）",
        "",
        "|线索|唯一覆盖|唯一准确|",
        "|---|---|---|",
    ]
    for arm in ARMS:
        s = result["summary"][arm]
        lines.append(f"|{arm}|{pct(s, 'all_coverage')}|{pct(s, 'all_accuracy')}|")
    lines += [
        "",
        "## 资源",
        "",
        f"输入规模为 {sum(result['resources']['input_bytes'].values())} 字节，含视频及外挂字幕。",
        "",
        "|阶段|墙钟秒|用户 CPU 秒|内核 CPU 秒|峰值 RSS 字节|ru_inblock|抽样字节|",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for k in ("off", "clues", "on"):
        r = result["resources"][k]
        lines.append(
            f"|{k}|{r['wall_s']:.3f}|{r['cpu_user_s']:.3f}|{r['cpu_system_s']:.3f}|"
            f"{r['peak_rss_bytes']}|{r['ru_inblock']}|{r['sample_bytes']}|"
        )
    lines += [
        "",
        "off 为共用离线预览，clues 为额外进程，on 为两者顺序运行。"
        "RSS 取 wait4 单进程峰值中的最大值。ru_inblock 为系统报告的输入操作，可能受缓存影响。"
        "抽样字节取引擎报告，不能换算磁盘读取。制样、另行预检和脱媒重放不计入。",
        "",
        "## 逐例结果",
        "",
        "|视频|分层|真值|关闭|启用|开启后候选|",
        "|---|---|---|---|---|---|",
    ]
    for row in result["rows"]:
        a, b = (row.get(arm, {}).get("score", row["archive"][arm]["status"]) for arm in ARMS)
        ids = " ".join(row.get("on", {}).get("candidates", []))
        lines.append(f"|{row['path']}|{row['layer']}|{' '.join(row['truth']) or '无'}|{a}|{b}|{ids}|")
    lines += ["", "## 完整性", ""] + [
        f"- {k} {'通过' if v else '失败'}" for k, v in result["checks"].items()
    ]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--ocr-data", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists() and any(args.out.iterdir()):
        parser.error("choose an empty output directory")
    args.out.mkdir(parents=True, exist_ok=True)
    data = args.ocr_data.resolve()
    versions = software(data)
    with tempfile.TemporaryDirectory() as folder:
        result = experiment(Path(folder).resolve(), data)
    result["versions"] = versions
    save(args.out / "report.json", result)
    (args.out / "report.md").write_text(markdown(result), encoding="utf-8")
    print(json.dumps(dict(checks=result["checks"], summary=result["summary"]), ensure_ascii=False))
    return 0 if all(result["checks"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
