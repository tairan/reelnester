"""Exercise candidate, explicit activation, offline replay and reversion using disposable libraries."""

import argparse
import hashlib
import json
import os
import platform
import tomllib
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from reelnester import cli
from reelnester.io import read, write, write_text
from reelnester.providers import cache_name
from reelnester.tree import require
from tests.benchmark import ROOT, confidence, display
from tests.feedback_cases import ADVERSARIAL, COHORTS, SERIES, corpus, metrics, scenario, score


def invoke(config, command, *args, expected=(0,)):
    stdout, stderr = StringIO(), StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = cli.main([command, "--config", str(config), *map(str, args)])
    require(code in expected, f"{command} returned {code}, expected {expected}")
    return code, json.loads(stdout.getvalue()) if code != 2 else {}


def seed(base, case):
    """Only canned offline records. The alias has no provider match except in the competing hit test."""
    cache = base / "state/cache"

    def store(key, value):
        write(cache / cache_name(key), dict(key=key, value=value))

    lookup = {}
    for ident, (name, year) in SERIES.items():
        hit = dict(id=ident, name=name, original=name, kind="tv", year=year)
        lookup[ident] = hit
        store(("search", "tv", name, "", 1), dict(pages=1, items=[hit]))
        store(
            ("detail", "tv", ident),
            dict(
                hit,
                aliases=[name],
                en=name,
                imdb="",
                language="en",
                seasons={"1": 16, "2": 16},
                runtime=39,
            ),
        )
        for season in (1, 2):
            episodes = [
                dict(
                    id=ident * 1000 + season * 100 + n,
                    season=season,
                    episode=n,
                    en=f"Reed {n}",
                    name=f"Reed {n}",
                    runtime=39,
                    air_date=f"{year}-10-{n:02}",
                    year=year,
                )
                for n in range(1, 17)
            ]
            store(("season", ident, season), episodes)
    alias = case["alias"].split(".")[0]
    items = [lookup[case["search_hit"]]] if case["search_hit"] else []
    for term in (alias, alias + "山", "山"):
        store(("search", "tv", term, "", 1), dict(pages=len(items), items=items))


def prepare(base, name):
    case = scenario(name)
    seed(base, case)
    config = base / "library.toml"
    write_text(config, 'root = "library"\nstate = "state"\ncorrections = "notes.json"\n')
    rows = case["rows"]
    for row in rows.values():
        file = base / "library" / row["path"]
        file.parent.mkdir(parents=True, exist_ok=True)
        if "link" in row:
            os.link(base / "library" / row["link"], file)
        else:
            file.write_text(row["path"], encoding="utf-8")
        if row.get("sidecar") == ".en.srt":
            write_text(file.with_suffix(".en.srt"), "1\n00:00:01,000 --> 00:00:02,000\nRushes.\n")
        elif row.get("sidecar") == ".nfo":
            write_text(
                file.with_suffix(".nfo"),
                "<episodedetails><season>1</season><episode>10</episode>"
                "<tmdbid>99137110</tmdbid></episodedetails>",
            )
    write(base / "notes.json", {})
    invoke(config, "all")
    review = read(base / "state/review.json")["items"]
    notes = {
        row["path"]: dict(row["vote"], fingerprint=review[row["path"]]["fingerprint"])
        for row in rows.values()
        if "vote" in row
    }
    write(base / "notes.json", notes)
    _, summary = invoke(config, "all")
    require(summary["unavailable"] == 0 and summary["verification"]["ok"], "incomplete offline baseline")
    return config, read(base / "state/plan.json")


def arguments(base, name, original, stage):
    case = scenario(name)
    rows = case["rows"]
    labels = {rows[k]["path"]: ref for k, ref in case["labels"].items()}
    truth = base / "labels.json"
    args = ["--example", rows["a"]["path"], "--truth", truth]
    if stage == "diagnostic":
        labels[rows["impostor"]["path"]] = rows["impostor"]["truth"]
    if stage == "excepted" and "impostor" in rows:
        args += ["--exclude", rows["impostor"]["path"], "独立复核为另一部同名剧"]
    write(truth, dict(schema=1, plans={original["plan_id"]: labels}))
    return args


def snapshot(folder):
    return {
        p.relative_to(folder).as_posix(): (
            p.stat().st_ino,
            p.stat().st_mtime_ns,
            p.stat().st_nlink,
            hashlib.sha256(p.read_bytes()).hexdigest(),
        )
        for p in folder.rglob("*")
        if p.is_file()
    }


def confirmations(paths):
    return [item for p in paths for item in ("--confirm", p)]


def rejected(base, name, original, stage):
    """Even full confirmation cannot promote a blocked rule or replace the old preflight."""
    config = base / "library.toml"
    state = base / "state"
    _, prior = invoke(config, "preflight")
    args = arguments(base, name, original, stage)
    code, response = invoke(config, "feedback", *args, expected=(1,))
    report = read(Path(response["report"]))
    unchanged = read(state / "plan.json") == original and read(state / "preflight.json") == prior
    retry, approval = invoke(
        config,
        "feedback",
        *args,
        "--enable",
        response["fingerprint"],
        *confirmations(report["confirmation_required"]),
        expected=(1,),
    )
    _, verified = invoke(config, "verify")
    unchanged &= (
        read(state / "plan.json") == original
        and verified["plan_id"] == original["plan_id"]
        and read(state / "preflight.json") == prior
    )
    labels = {p: v["category"] for p, v in report["labels"].items()}
    blockers = report["blockers"]
    blocked = bool(blockers) and not response["enabled"] and not approval["enabled"]
    if name == "known_candidate":
        p = scenario(name)["rows"]["positive"]["path"]
        blocked &= p not in report["changes"] and p not in report["rule"]["matches"]
    if stage == "diagnostic":
        path = scenario(name)["rows"]["impostor"]["path"]
        blocked &= labels.get(path) == "new_error" and any(
            b["source"] == path and b["code"] == "truth" for b in blockers
        )
    return dict(
        ok=blocked and unchanged,
        code=code,
        retry=retry,
        unchanged=unchanged,
        labels=labels,
        blockers=[b["code"] for b in blockers],
    )


def challenge(config, args, paths, selected, original, prior, check):
    """Invalid confirmation lists must leave both the preview and the preflight intact."""
    state = config.parent / "state"
    invalid = {
        "missing": [],
        "duplicate": [*selected, selected[0]],
        "extra": [*selected, paths["outside"]],
        "labelled": [*selected, paths["positive"]],
        "attachment": [*selected, paths["regular"][:-4] + ".en.srt"],
    }
    if len(selected) > 1:
        invalid["partial"] = selected[:1]
        invalid["substitute"] = [paths["outside"], *selected[1:]]
    for reason, paths_to_confirm in invalid.items():
        invoke(config, "feedback", *args, *confirmations(paths_to_confirm), expected=(2,))
        check(
            "declined_" + reason,
            read(state / "plan.json") == original and read(state / "preflight.json") == prior,
        )
    _, verified = invoke(config, "verify")
    check("declined_replay", verified["ok"] and verified["plan_id"] == original["plan_id"])
    return read(state / "repeat/plan.json")


def activate(base, name, original, stage, checks):
    config = base / "library.toml"
    state = base / "state"
    paths = {k: r["path"] for k, r in scenario(name)["rows"].items()}

    def check(key, value):
        checks[f"{name}/{stage}/{key}"] = bool(value)

    args = arguments(base, name, original, stage)
    _, prior = invoke(config, "preflight")
    _, trial = invoke(config, "feedback", *args)
    report = read(Path(trial["report"]))
    page = Path(trial["page"])
    fingerprint = trial["fingerprint"]
    check(
        "preview",
        not trial["enabled"]
        and trial["ok"]
        and not trial["blocked"]
        and trial["plan_id"] == original["plan_id"]
        and page.stat().st_size > 0
        and read(state / "plan.json") == original
        and read(state / "preflight.json") == prior,
    )
    check(
        "labels",
        report["labels"][paths["positive"]]["category"] == "new_correct"
        and report["labels"][paths["outside"]]["category"] == "counterexample",
    )
    # Freeze the paths independently. Do not copy an approval list from the candidate.
    selected = [paths["blind"]]
    if stage == "misconfirmed" and "impostor" in paths:
        selected.append(paths["impostor"])
    unlabelled = set(selected)
    check("required", sorted(report.get("confirmation_required", [])) == sorted(selected))
    check("version", report["rule"]["version"] == "tv-alias-v2")
    check("unlabelled", set(report["unlabelled"]) == unlabelled)
    check(
        "origin",
        all(
            p in report["rule"]["sources"]
            and row["vote"]["source"] in json.dumps(report["rule"]["sources"][p], ensure_ascii=False)
            for row in scenario(name)["rows"].values()
            if "vote" in row
            for p in [row["path"]]
        ),
    )
    check("scope", set(report["changes"]) == unlabelled | {paths["positive"]})
    check("nfo", paths["nfo"] not in report["rule"]["matches"] and paths["nfo"] not in report["changes"])
    if "impostor" in paths and stage == "excepted":
        check("exception", paths["impostor"] in report["rule"]["exceptions"])
    invoke(config, "feedback", *args, "--confirm", selected[0], expected=(2,))
    check(
        "confirm_without_enable",
        read(state / "plan.json") == original and read(state / "preflight.json") == prior,
    )
    approval = [*args, "--enable", fingerprint]
    replay = challenge(config, approval, paths, selected, original, prior, check)
    unconfirmed = score(name, "unconfirmed", read(state / "plan.json"), replay)
    confirm = confirmations(reversed(selected))
    if stage == "misconfirmed":
        invoke(config, "feedback", *args, "--enable", "0" * 64, *confirm, expected=(2,))
        old = page.read_bytes()
        page.write_bytes(old + b" ")
        invoke(config, "feedback", *approval, *confirm, expected=(2,))
        page.write_bytes(old)
        check("stale", read(state / "plan.json") == original and read(state / "preflight.json") == prior)
    _, enabled = invoke(config, "feedback", *approval, *confirm)
    current = read(state / "plan.json")
    active = current["plan_id"]
    check(
        "activated",
        enabled["enabled"]
        and enabled["ok"]
        and active == enabled["plan_id"] == trial["candidate_id"]
        and active != original["plan_id"]
        and read(state / "preflight.json") == dict(status="superseded", fingerprint=None),
    )
    check(
        "persisted",
        all(
            current["entries"][p] == old
            for p, old in original["entries"].items()
            if p not in report["changes"]
        )
        and all(
            pair["after"]["target"] == current["entries"][p]["target"]
            and pair["before"]["target"] == original["entries"][p]["target"]
            for p, pair in report["changes"].items()
        ),
    )
    # Offline replay must use the frozen evidence even when the source tree is unavailable.
    (base / "library").rename(base / "offline")
    try:
        _, verification = invoke(config, "verify")
    finally:
        (base / "offline").rename(base / "library")
    check(
        "offline",
        verification["ok"]
        and verification["replayed"]
        and verification["plan_id"] == active
        and not verification["projected_moves"]
        and not verification["unavailable"],
    )
    rows = score(name, stage, current, read(state / "repeat/plan.json"), report, selected)
    _, proof = invoke(config, "preflight")
    check("preflight", proof["plan_id"] == active and proof["fingerprint"] != prior["fingerprint"])
    invoke(config, "feedback", "--revert", original["plan_id"], expected=(1, 2))
    check("wrong_id", read(state / "plan.json") == current)
    invoke(config, "feedback", "--revert", active)
    check(
        "revert",
        read(state / "plan.json") == original
        and read(state / "preflight.json") == dict(status="superseded", fingerprint=None),
    )
    _, restored = invoke(config, "preflight")
    check("restored", restored == prior)
    if stage == "excepted":
        invoke(config, "feedback", *args)
        invoke(config, "feedback", *approval, *confirm)
        check("second_activation", read(state / "plan.json") == current)
    return unconfirmed, rows


def measure():
    stages = {k: [] for k in ("base", "unconfirmed", "misconfirmed", "excepted")}
    checks = {}
    negative = {}
    for name in (*COHORTS, *ADVERSARIAL):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            config, original = prepare(base, name)
            initial = snapshot(base / "library")
            if name in COHORTS:
                stages["base"] += score(name, "base", original, read(base / "state/repeat/plan.json"))
                declined, accepted = activate(base, name, original, "misconfirmed", checks)
                stages["unconfirmed"] += declined
                stages["misconfirmed"] += accepted
                if name == "birch":
                    negative["revealed_error"] = rejected(base, name, original, "diagnostic")
                declined_again, excepted = activate(base, name, original, "excepted", checks)
                checks[name + "/declined_again"] = declined == declined_again
                stages["excepted"] += excepted
                _, fresh = invoke(config, "all")
                checks[name + "/unbound"] = fresh["plan_id"] == original["plan_id"] and (
                    read(base / "state/plan.json") == original
                )
                invoke(config, "feedback", "--revert", original["plan_id"], expected=(1, 2))
            else:
                negative[name] = rejected(base, name, original, "negative")
            checks[name + "/media"] = snapshot(base / "library") == initial
    checks.update({f"reject/{k}": v["ok"] for k, v in negative.items()})
    reports = {}
    for stage, rows in stages.items():
        summary = metrics(rows)
        for key in ("M1", "M2", "M8", "M9"):
            m = summary[key]
            ref = reports["base"]["metrics"][key]["value"] if reports else m["value"]
            m["delta"] = m["value"] - ref if ref is not None and m["value"] is not None else None
        strata = {
            role: metrics([r for r in rows if r["role"] == role])
            for role in sorted({r["role"] for r in rows})
        }
        reports[stage] = dict(metrics=summary, strata=strata, rows=rows)
        checks[stage + "/replay"] = all(r["repeat"] and not r["error"] for r in rows)
        checks[stage + "/decisions"] = all(
            r["correct"]
            or (
                stage == "misconfirmed"
                and r["role"] == "indistinguishable"
                and r["action"] == "confirm"
                and r["manual_wrong"]
            )
            for r in rows
        )
        checks[stage + "/trace"] = all(
            r["explained"] for r in rows if r["automatic"] or r["manual_correct"] or r["manual_wrong"]
        )
    checks["manual_negative_control"] = reports["misconfirmed"]["metrics"]["mismatches"] == [
        "birch/impostor"
    ]
    return dict(
        stages=reports,
        checks=checks,
        rejections=negative,
        misassignment_free={k: not v["metrics"]["mismatches"] for k, v in reports.items()},
    )


def render(result):
    lines = [
        f"# 复核规则留出集 · {result['version']} · {result['platform']} · Python {result['python']}",
        "",
        "训练样本不计。所有待复核项留在 M2 分母。逐项标注、显式确认和例外都不计入自动归档。",
        "M8 要求符合独立真值且可重放。误确认负控刻意确认同名异作，单列潜在误配。",
        "每项视频含其附件。各阶段重复使用同一批对象，样本量不叠加。小样本 Wilson 区间不能证明总体达标。",
        "未逐项确认时须拒绝整批。排除异作后仍需逐项确认其余未标注的归档对象。",
        "",
        "|阶段|M1|95% 区间|严格 M2|95% 区间|M8|M9|人工正确归档|人工误配|待复核|",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for title, report in zip(
        ("原计划", "未逐项确认", "误确认负控", "排除后确认"), result["stages"].values(), strict=True
    ):
        data = report["metrics"]
        values = [title]
        for k in ("M1", "M2", "M8", "M9"):
            values.append(display(k, data[k]))
            if "ci95" in data[k]:
                values.append(confidence(data[k]))
        values.extend(str(data["counts"][k]) for k in ("manual_correct", "manual_wrong", "review"))
        lines.append("|" + "|".join(values) + "|")
    lines += ["", "## 独立真值与未标注命中", ""]
    lines.append("同名异作于误确认负控中获得人工批准。下方按独立真值核对实际去向。")
    lines.append("")
    for stage, report in result["stages"].items():
        for row in report["rows"]:
            if row["role"] in ("unlabelled", "indistinguishable") or not row["correct"]:
                lines.append(f"- {stage} · {row['id']} · {row['actual']} · 预期 {row['expected']}")
    lines += [
        "",
        "## 拒绝与回退",
        "",
        "每轮检查漏选、重复、多选、已标注路径和附件。拒绝后复验原计划和旧预检。",
        "下列场景先回测，再带回测指纹及全部必需确认重试，两个步骤均须被拒绝。",
        "",
    ]
    for key, item in result["rejections"].items():
        lines.append(
            f"- {key} · 退出 {item['code']}/{item['retry']} · {'已阻断且计划未变' if item['ok'] else '检查失败'}"
        )
    failures = [key for key, ok in result["checks"].items() if not ok]
    lines += [
        "",
        f"检查失败 {', '.join(failures) or '0'}。逐项证据、分层和基线差值见 results.json。",
        "仅验证本地合成预览、审批和计划回退。未移动文件，未测真实媒体、远端或其他平台。",
    ]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out
    require(not out.exists() or not any(out.iterdir()), "use a new or empty output directory")
    write(out / "manifest.json", corpus())
    manifest = hashlib.sha256((out / "manifest.json").read_bytes()).hexdigest()
    require(
        manifest == "241f72799a6c297dd0dd25ab6237de534f772242fb88ff0ce56dafda913b9352",
        "the original feedback holdout changed",
    )
    result = dict(
        version=tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
            "version"
        ],
        platform=platform.system(),
        python=platform.python_version(),
        manifest=manifest,
        source=hashlib.sha256(
            "".join(
                f"{p.name} {hashlib.sha256(p.read_bytes()).hexdigest()}\n"
                for p in sorted((ROOT / "reelnester").glob("*.py"))
            ).encode()
        ).hexdigest(),
        **measure(),
    )
    write(out / "results.json", result)
    write_text(out / "results.md", render(result))
    return int(not all(result["checks"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
