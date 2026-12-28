"""在新的本地目录离线生成三份健康报告，独立核对标注和只读边界。"""

import argparse
import hashlib
import json
import platform
import shutil
import subprocess
import tomllib
from collections import Counter
from pathlib import Path

from reelnester import pipeline
from reelnester.config import Settings, configure
from reelnester.io import read, write, write_text
from reelnester.tree import require
from tests import audit_acceptance as audit
from tests.benchmark import ROOT, confidence, display, rate

HIGH = audit.GOOD[:-4] + " [1080p].mkv"
LOW = audit.GOOD.replace("E01", "E02")
SHARED = "_Review/Duplicates/shared.mkv"
COPY = "_Review/Duplicates/copy.mkv"
INCOMING = "_Incoming/Copper.Reef.2019.mkv"
PENDING = "_Review/NeedsIdentification-2/_Incoming/Opal Orchard/Season 02/Opal.Orchard.S01E01.mkv"
SUB = PENDING[:-4] + ".en.srt"
ARCHIVE = (audit.GOOD, HIGH, LOW, audit.BAD, audit.SHORT, audit.FRAME)
REVIEW = (SHARED, COPY, PENDING, SUB)

# 正反标签先于扫描固定。第四集尚未首播，第五集日期未知，均不应计为缺集。
DUPLICATE = ("duplicate", COPY, None, None)
STABLE = (*audit.NOTICES, DUPLICATE)
REPAIRED = (("missing_episode", audit.FIRST, 1, 3), ("unreadable", audit.BAD, None, None))
NEW = ("unreadable", audit.SHORT, None, None)
DEEP = ("decode_error", audit.FRAME, None, None)
TREND_KEYS = ("new", "fixed", "persistent", "first_seen", "unverified")
TRENDS = {
    "initial": {},
    "changed": dict(new=[NEW], fixed=REPAIRED, persistent=STABLE, first_seen=[DEEP]),
    "refreshed": dict(persistent=(*STABLE, NEW), unverified=[DEEP]),
}
FINDINGS = {
    "initial": (*STABLE, *REPAIRED),
    "changed": (*STABLE, NEW, DEEP),
    "refreshed": (*STABLE, NEW),
}
UPGRADES = {
    "initial": (LOW, audit.SHORT, audit.FRAME),
    "changed": (LOW, audit.MISSING, audit.BAD),
    # 前一轮已知坏帧，退回快速扫描不能证明恢复，也不能重新推荐这一组。
    "refreshed": (LOW, audit.MISSING, audit.BAD),
}


def prepare(base):
    require(not base.exists() or not any(base.iterdir()), "use a new or empty output directory")
    root = base / "library"
    audit._seed(base / "state/cache")
    for path in (*ARCHIVE, *REVIEW, INCOMING):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
    for path, seconds in ((audit.GOOD, 60), (LOW, 59), (audit.SHORT, 58), (PENDING, 57)):
        audit._render(root / path, seconds)
    # 同一集已有 1080p 版本，不能再推荐低清版升级。
    source = ["-f", "lavfi", "-i", "color=size=1920x1080:rate=1/10"]
    encode = ["-t", "60", "-c:v", "ffv1", "-threads", "1"]
    subprocess.run(
        ["ffmpeg", "-nostdin", "-n", "-v", "error", *source, *encode, root / HIGH],
        check=True,
        timeout=30,
    )
    good = root / audit.GOOD
    (root / audit.FRAME).write_bytes(audit._damage_frame(good, good.read_bytes()))
    (root / audit.BAD).write_bytes(b"not a movie")
    (root / SHARED).hardlink_to(root / LOW)
    # 一份同字节独立副本，另一个同内容的待整理输入在统计区外。
    for path in (COPY, INCOMING):
        shutil.copyfile(root / LOW, root / path)
    write_text(root / SUB, "1\n00:00:02,000 --> 00:00:04,000\nA\n")
    return root


def _plan(base):
    # 只在合成库固定当前归档基线，让错季剧集和新增电影成为两项增量输入。
    cfg = Settings(root=str(base / "library"), state=base / "state")
    sid = pipeline.run("scan", cfg)["scan_id"]
    path = base / "library.toml"
    write_text(path, f'state="state"\nroot="library"\nbaseline_scan="{sid}"\n')
    cfg = configure(path)
    check = pipeline.run("all", cfg)["verification"]
    require(
        check["ok"] and not check["unavailable"] and not check["projected_unavailable"], "offline plan"
    )
    return cfg


def score(plan):
    """两项都在支持范围。复核不计自动命中，误收仍计自动决策分母。"""
    entries = plan["entries"]
    movie = entries.get(INCOMING, {})
    media = movie.get("media") or {}
    expected = dict(
        kind="movie", id=703, name="Copper Reef", year="2019", season=None, episode=None, version=""
    )
    correct = (
        movie.get("status") == "move"
        and movie.get("target") == "Movies/Copper Reef (2019)/Copper Reef (2019).mkv"
        and expected.items() <= media.items()
        and not media.get("edition")
    )
    proof = {
        "文件名 Copper.Reef.2019.mkv",
        "精确片名或已核实别名 Copper Reef",
        "TMDB movie/703 · Copper Reef (2019)",
    }
    explained = (
        correct and movie.get("reason") == "作品与元数据一致" and proof <= set(movie.get("evidence", ()))
    )
    rows = []
    for label, path in (("movie", INCOMING), ("wrong-season", PENDING)):
        item = entries.get(path, {})
        automatic = item.get("status") in {"move", "keep", "duplicate"} and not item.get("review_action")
        row = dict(id=label, supported=True, automatic=automatic, error=not item)
        rows.append(
            dict(row, correct=path == INCOMING and correct, explained=path == INCOMING and explained)
        )
    return dict(
        M2=rate(rows, "correct", ci=True),
        strata={r["id"]: rate([r], "correct", ci=True) for r in rows},
        M9=rate([r for r in rows if r["automatic"]], "explained"),
    )


def _storage(root, storage, paths):
    # 物理容量以本轮文件系统实测为准，预期路径归组不读取被测清单。
    stats = {p: (root / p).stat() for p in paths if p != SHARED}
    size = stats[LOW].st_size
    expected = dict(
        bytes=sum(s.st_size for s in stats.values()),
        allocated=sum(s.st_blocks * 512 for s in stats.values()),
        quarantine_bytes=size,
        shared_bytes=size,
        pending_bytes=stats[PENDING].st_size + stats[SUB].st_size,
        theoretical_bytes=size,
        released_bytes=0,
        period_released_bytes=None,
    )
    totals = dict(
        expected,
        files=len(stats),
        paths=len(paths),
        duplicate_groups=1,
        hash_status="complete",
        hash_candidates=4,
        hashed_files=4,
    )
    require(totals.items() <= storage["summary"].items(), "incorrect storage totals")
    files = storage["files"]
    actual = Counter((r["device"], r["inode"], r["size"], tuple(sorted(r["paths"]))) for r in files)
    wanted = Counter(
        (s.st_dev, s.st_ino, s.st_size, tuple(sorted([p, SHARED])) if p == LOW else (p,))
        for p, s in stats.items()
    )
    require(actual == wanted, "hard link counted twice or file missing")
    hashes = {
        p: hashlib.sha256((root / p).read_bytes()).hexdigest()
        for p in (LOW, COPY, audit.GOOD, audit.FRAME)
    }
    require(
        {
            p: r["sha256"]
            for r in files
            if r["hash_status"] == "verified"
            for p in r["paths"]
            if p != SHARED
        }
        == hashes,
        "missing or incorrect content checks",
    )
    (group,) = storage["duplicates"]
    digest = hashes[LOW]
    require(
        sorted(group["paths"]) == sorted((LOW, SHARED, COPY))
        and group["sha256"] == digest
        and group["files"] == 2
        and group["bytes"] == size,
        "incorrect duplicate group",
    )
    require(
        stats[audit.FRAME].st_size == stats[audit.GOOD].st_size
        and hashes[audit.FRAME] != hashes[audit.GOOD],
        "missing equal-size negative control",
    )
    return expected


def _labels(items):
    result = []
    for item in items:
        require(
            item["evidence"] and item["advice"] and item["risk"] in {"P0", "P1", "P2"}, "no evidence"
        )
        path = item["path"]
        if item["code"] == "duplicate" and path in {LOW, SHARED, COPY}:
            path = COPY
        result.append((item["code"], path, item.get("season"), item.get("episode")))
    return Counter(result)


def _details(report, stage):
    episodes = {1: [audit.GOOD, HIGH], 2: [LOW]}
    if stage != "initial":
        episodes[3] = [audit.MISSING]
    works = {
        "tv/701": [path for paths in episodes.values() for path in paths],
        "movie/704": [audit.BAD],
        "movie/705": [audit.SHORT],
        "movie/707": [audit.FRAME],
    }
    require(
        sorted((r["work"], sorted(r["paths"])) for r in report["works"])
        == sorted((key, sorted(paths)) for key, paths in works.items()),
        "work attribution",
    )
    require(
        sorted((r["work"], r["season"], r["episode"], sorted(r["paths"])) for r in report["episodes"])
        == [("tv/701", 1, n, sorted(paths)) for n, paths in episodes.items()],
        "episode attribution",
    )
    expected_checks = {
        p: ("failed" if stage == "changed" and p == audit.FRAME else "not_requested")
        for paths in works.values()
        for p in paths
    }
    require({p: c["deep"] for p, c in report["checks"].items()} == expected_checks, "wrong decode scope")
    upgrades = report["upgrades"]
    require(Counter(u["path"] for u in upgrades) == Counter(UPGRADES[stage]), "wrong upgrade list")
    for item in upgrades:
        require(
            (item["width"], item["height"]) == (160, 90) and item["evidence"] and item["advice"],
            "upgrade evidence",
        )
    if stage == "refreshed":
        blocked = report["assessment"]["not_measured"]
        require(
            any(item["path"] == audit.FRAME and "重新解码" in item["reason"] for item in blocked),
            "missing recheck advice",
        )
    groups = report["review"]["groups"]
    if stage == "changed":
        require(not groups and report["review"]["reason"], "stale plan counted as current")
    else:
        (group,) = groups
        require(
            group["title"] and group["label"] and all(m["reason"] for m in group["members"]),
            "review evidence",
        )
        require(
            sorted((m["source"], m["status"]) for m in group["members"])
            == [(SUB, "review"), (PENDING, "review")],
            "review members",
        )
    require(_labels(report["findings"]) == Counter(FINDINGS[stage]), "finding mismatch")
    for key in TREND_KEYS:
        items = report["trend"][key]
        require(
            _labels(items) == Counter(TRENDS[stage].get(key, ())) and all(x["reason"] for x in items),
            f"{stage} {key}",
        )
    return dict(
        works=len(works),
        unresolved=0,
        episodes=len(episodes),
        videos=sum(map(len, works.values())),
        review_groups=None if stage == "changed" else 1,
        duplicates=1,
        findings=len(FINDINGS[stage]),
        upgrades=len(UPGRADES[stage]),
    )


def _unchanged(before, after):
    """M3 按每个原始路径检查设备、inode 与内容，另行阻断建目录和元数据变更。"""
    files = {p: node for p, node in before.items() if node[-1] is not None}
    lost = sum(
        p not in after or after[p][:2] != node[:2] or after[p][-1] != node[-1]
        for p, node in files.items()
    )
    require(not lost, f"M3 {lost}/{len(files)}")
    require(before == after, "unexpected filesystem write")
    return lost, len(files)


def _scan(cfg, stage, prior=None):
    from reelnester import health

    root, out = Path(cfg.root), cfg.state / "health"
    paths = (*ARCHIVE, *REVIEW) + (() if stage == "initial" else (audit.MISSING,))
    media, state = audit._snapshot(root), audit._snapshot(cfg.state, out)
    history = {d: audit._snapshot(d) for d in out.glob("*/") if d.is_dir()}
    files = {str(p) for p, value in media.items() if value[-1] is not None}
    require(files == {*paths, INCOMING}, "wrong M3 denominator")
    result = health.command(
        cfg,
        as_of=audit.AS_OF.isoformat(),
        deep=(audit.FRAME,) if stage == "changed" else (),
        hash_duplicates=True,
        target_height=1080,
        redact=True,
    )
    lost, count = _unchanged(media, audit._snapshot(root))
    require(state == audit._snapshot(cfg.state, out), "unexpected plan write")
    require(all(audit._snapshot(d) == old for d, old in history.items()), "older report changed")
    path = cfg.state / result["report"]
    page = cfg.state / result["page"]
    redacted = cfg.state / result["redacted"]
    require(
        path.parent.parent == out
        and read(out / "latest.json") == dict(schema=1, id=path.parent.name)
        and path.name == "report.json"
        and page == path.with_name("index.html")
        and redacted == path.with_name("redacted.json")
        and page.stat().st_size,
        "missing report artifacts",
    )
    report = read(path)
    require(report["previous"] == (prior[0] if prior else None), "incorrect predecessor")
    storage = _storage(root, report["storage"], paths)
    totals = dict(_details(report, stage), files=len(paths) - 1, paths=len(paths))
    require(
        report["summary"] == totals == result["summary"]
        and result["ok"]
        and result["mode"] == "read-only",
        "wrong summary",
    )
    trend = report["trend"]
    require(trend["baseline"] == (not prior) and trend["released_bytes"] is None, "release inferred")
    changes = {key: len(TRENDS[stage].get(key, ())) for key in TREND_KEYS}
    observed = dict(totals, allocated=storage["allocated"])
    delta = {
        k: (v - prior[1][k] if prior and k != "review_groups" else None) for k, v in observed.items()
    }
    require(trend["delta"] == delta, "incorrect delta")
    expected = dict(
        schema=1,
        summary=totals,
        storage=storage,
        trend=dict(baseline=not prior, delta=delta, **changes),
        partial=True,
        target_height=1080,
        hash_duplicates=True,
    )
    require(read(redacted) == expected, "redaction mismatch")
    return (path.parent.name, observed), dict(**totals, **changes, M3=count, lost=lost, storage=storage)


def evaluate(base):
    base = base.resolve()
    root = prepare(base)
    cfg = _plan(base)
    stages, prior = {}, None
    for stage in TRENDS:
        if stage == "changed":
            audit._render(root / audit.MISSING, 56)
            shutil.copyfile(root / audit.SHORT, root / audit.BAD)
            (root / audit.SHORT).write_bytes(b"new failure")
        if stage == "refreshed":
            cfg = _plan(base)
        prior, stages[stage] = _scan(cfg, stage, prior)
    metrics = score(read(cfg.state / "plan.json"))
    lost = sum(s["lost"] for s in stages.values())
    checked = sum(s["M3"] for s in stages.values())
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    return dict(
        sample="health-1",
        as_of=audit.AS_OF.isoformat(),
        version=version,
        platform=platform.system(),
        python=platform.python_version(),
        stages=stages,
        **metrics,
        M3=dict(numerator=lost, denominator=checked, value=lost, failures=[]),
        ok=metrics["M2"]["failures"] == ["wrong-season"] and metrics["M9"]["value"] == 1,
    )


def _summary(result):
    lines = [
        f"# ReelNester {result['version']} · {result['sample']} · {result['platform']} · Python {result['python']}",
        "",
        "|轮次|作品|分集|物理文件|路径|复核组|重复组|升级|新增|修复|首次发现|待核实|M3 核对路径|",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    columns = "works episodes files paths review_groups duplicates upgrades new fixed first_seen unverified M3".split()
    for stage, values in result["stages"].items():
        row = [str(values[k]) if values[k] is not None else "未测" for k in columns]
        lines.append("|" + "|".join([stage, *row]) + "|")
    space = result["stages"]["refreshed"]["storage"]
    lines.extend(
        [
            "",
            f"复扫按字节统计，理论可节省 {space['theoretical_bytes']}，隔离区独占 {space['quarantine_bytes']}，跨区共享 {space['shared_bytes']}。检查释放 {space['released_bytes']}，两轮间实际释放量未知。",
            "第二轮外部补集、修复旧损坏、引入新损坏并首次点名解码。第三轮更新预览，未再深查的帧错误仍待核实，该版本组继续暂缓升级。",
            f"M3 核对原始路径 {result['M3']['denominator']} 次，意外丢失 {result['M3']['numerator']} 次。每轮逐路径比对文件身份及内容，含硬链接别名和待整理输入。",
            f"最后一次预览 M2 {display('M2', result['M2'])}，95% Wilson 区间 {confidence(result['M2'])}。M9 {display('M9', result['M9'])}。",
            "电影自动识别，错季剧集和字幕合计一个复核对象。健康检查自身不归档。仅限离线合成样本，不能外推产品达标率。",
        ]
    )
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path, help="新目录或空目录")
    out = parser.parse_args(argv).out
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        parser.error("请使用新的或空的输出目录")
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        parser.error("请安装包含 FFV1 和 FLAC 的 FFmpeg 及 ffprobe")
    result = evaluate(out)
    write(out / "results.json", result)
    write_text(out / "results.md", _summary(result))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not result["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
