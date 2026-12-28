"""离线批量复核验收与浏览器演示。仅在新的本地目录中生成合成样例。"""

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import tomllib
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import cli, demo
from reelnester.config import configure
from reelnester.io import read, write, write_text
from reelnester.providers import cache_name
from reelnester.tree import require
from tests.arrivals_acceptance import snapshot
from tests.benchmark import ROOT, confidence, display, rate
from tests.media_samples import render_versions

PRIMARY = "_Incoming/Night.Ferry.S01E01.mkv"
SUBTITLE = "_Incoming/Night.Ferry.S01E01.en.srt"
COPIES = ("_Incoming/A/Night.Ferry.S01E01.mkv", "_Incoming/B/Night.Ferry.S01E01.mkv")
NEXT = "_Incoming/Night.Ferry.S01E02.mkv"
PENDING = "_Incoming/Night.Ferry.S01E03.mkv"
NFO = "_Incoming/Night.Ferry.S01E03.nfo"
MOVIE = "_Incoming/Blue.Observatory.2020.mkv"


def prepare(base: Path):
    """只生成配置、媒体与离线元数据。调用 all 后再运行 batch-review。"""
    base = base.resolve()
    require(not base.exists() or not any(base.iterdir()), "use a new or empty output directory")
    cache = base / "state/cache"
    cache.parent.mkdir(parents=True)
    with TemporaryDirectory(dir=base) as tmp:
        (demo.prepare(Path(tmp)).state / "cache").rename(cache)
    series = cache / cache_name(("detail", "tv", 901))
    data = read(series)
    data["value"]["seasons"]["1"] = 3
    write(series, data)
    season = cache / cache_name(("season", 901, 1))
    episodes = read(season)
    for number, title in ((2, "Shore"), (3, "Harbour")):
        episodes["value"].append(
            dict(episodes["value"][0], episode=number, id=902 + number, name=title, en=title)
        )
    write(season, episodes)
    movie = cache / cache_name(("detail", "movie", 902))
    data = read(movie)
    data["value"]["runtime"] = 40
    write(movie, data)
    root = base / "library"
    for path in COPIES:
        (root / path).parent.mkdir(parents=True)
    render_versions(root, PRIMARY, COPIES[0])
    (root / SUBTITLE).write_text("1\n00:00:03,000 --> 00:00:05,000\nNight Ferry\n", encoding="utf-8")
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-n",
            "-v",
            "error",
            "-i",
            root / PRIMARY,
            "-i",
            root / SUBTITLE,
            "-vf",
            "scale=224:126",
            "-c:v",
            "ffv1",
            "-c:a",
            "copy",
            "-c:s",
            "srt",
            "-metadata:s:s:0",
            "language=eng",
            "-metadata:s:a:0",
            "language=zho",
            "-threads",
            "1",
            root / COPIES[1],
        ],
        check=True,
        timeout=30,
    )
    for path in (NEXT, MOVIE, PENDING):
        shutil.copyfile(root / PRIMARY, root / path)
    (root / NFO).write_text(
        "<episodedetails><showtitle>Night Ferry</showtitle><season>1</season>"
        "<episode>2</episode><tmdbid>904</tmdbid></episodedetails>",
        encoding="utf-8",
    )
    config = base / "library.toml"
    config.write_text('state="state"\nroot="library"\nbest_version=true\n', encoding="utf-8")
    return configure(config), config


# 这些标签独立于分组、路径分配和版本选择实现。每版算一个逻辑对象，附件随所属视频计分。
SHOW = "TV Shows/Night Ferry (2019)/Season 01/Night Ferry (2019) - S01E0"
TARGETS = {
    PRIMARY: SHOW + "1.mkv",
    SUBTITLE: SHOW + "1.en.srt",
    COPIES[0]: "_Review/Duplicates/" + SHOW + "1 [copy-8ba80e6927].mkv",
    COPIES[1]: "_Review/Duplicates/" + SHOW + "1 [copy-413875a433].mkv",
    NEXT: SHOW + "2.mkv",
    MOVIE: "Movies/Blue Observatory (2020)/Blue Observatory (2020).mkv",
    PENDING: "_Review/NeedsIdentification/" + PENDING,
    NFO: "_Review/NeedsIdentification/" + NFO,
}
HELD = {PRIMARY, SUBTITLE, *COPIES}


def score(plan):
    """人工确认、暂缓及未决均不算自动命中。误收第 3 集时计入自动归档分母。"""
    entries, rows = plan["entries"], []
    movie = dict(kind="movie", id=902, name="Blue Observatory", year="2020", season=None, episode=None)
    show = dict(kind="tv", id=901, name="Night Ferry", year="2019", season=1)
    sub = entries[SUBTITLE]
    for path in (PRIMARY, *COPIES, NEXT, MOVIE, PENDING):
        item = entries[path]
        if item.get("review_action") or item["status"] == "review":
            continue
        n = 2 if path == NEXT else 1
        work = movie if path == MOVIE else dict(show, episode=n, episode_id=902 + n)
        correct = (
            path != PENDING
            and dict(work, version="").items() <= (item.get("media") or {}).items()
            and item["status"] == ("duplicate" if path in COPIES else "move")
            and item.get("winner") == (PRIMARY if path in COPIES else None)
            and item["target"] == TARGETS[path]
        )
        if path == PRIMARY:
            correct = (
                correct
                and sub.get("related") == path
                and sub["status"] == "move"
                and sub["target"] == TARGETS[SUBTITLE]
            )
        proof = {
            "文件名 " + Path(path).name,
            f"TMDB {work['kind']}/{work['id']} · {work['name']} ({work['year']})",
        }
        if path != MOVIE:
            proof.add(f"S01E0{n}，分集 ID {902 + n}，全季 3 集")
        reason = "作品与元数据一致"
        if path in HELD:
            proof.add("实测画面像素优先")
            reason = (
                "保留副本，主版按实测画面像素优先" if path in COPIES else "保留主版，实测画面像素优先"
            )
        explained = correct and item["reason"] == reason and proof <= set(item.get("evidence", []))
        if path == PRIMARY:
            explained = explained and sub["reason"] == "关联同名视频" and bool(sub.get("evidence"))
        row = dict(id=path, automatic=True, supported=path != PENDING, error=False)
        rows.append(dict(row, correct=correct, explained=explained))
    return dict(M1=rate(rows, "correct", ci=True), M9=rate(rows, "explained"))


def _cli(config, command, *args, reject=None):
    output, errors = StringIO(), StringIO()
    with redirect_stdout(output), redirect_stderr(errors):
        code = cli.main([command, "--config", str(config), *args])
    if reject:
        require(code == 2 and reject in errors.getvalue(), "expected decision rejection")
        return
    require(code == 0, f"{command} failed ({code})")
    return json.loads(output.getvalue())


def _page(config, plan, decisions=None):
    args = ("--decisions", str(decisions)) if decisions else ()
    report = _cli(config, "batch-review", *args)
    path = config.parent / "state/batch.html"
    require(report["ok"] and not report["invalidated"] and Path(report["report"]) == path, "wrong page")
    match = re.search(
        r'<script\b[^>]*\bid="data"[^>]*>(.*?)</script>', path.read_text(encoding="utf-8"), re.S
    )
    require(match, "missing page data")
    data = json.loads(match[1])
    current = read(path.parent / "plan.json")
    require(data["plan_id"] == report["plan_id"] == current["plan_id"], "stale report")
    actions = read(decisions)["actions"] if decisions else {}
    require(
        data["actions"] == actions
        and len(data["groups"]) == report["groups"] == 4
        and report["confirmed"] == list(actions.values()).count("confirm")
        and report["held"] == list(actions.values()).count("hold"),
        "page does not reflect choices",
    )
    if not decisions:
        require(current == plan, "opening the review changed the plan")
    return current, data["groups"]


def _choices(groups):
    # 从实际报告读取组标识，避免测试替页面计算标识。
    by_set = {frozenset(m["source"] for m in g["members"]): g for g in groups}
    versions = by_set[frozenset(HELD)]
    conflict = by_set[frozenset((PENDING, NFO))]
    members = {m["source"]: m for group in groups for m in group["members"]}
    for p, width in ((PRIMARY, 320), (COPIES[0], 160), (COPIES[1], 224)):
        probe = members[p]["probe"]
        require(
            probe["width"] == width
            and probe["seconds"] == 2400
            and probe["codec"] == "ffv1"
            and probe["audio"][0]["codec"] == "flac",
            "missing measured video or audio",
        )
    require(
        set(members) == set(TARGETS)
        and sum(len(g["members"]) for g in groups) == len(TARGETS)
        and all(members[p]["target"] == dst for p, dst in TARGETS.items())
        and versions["primary"] == PRIMARY
        and members[PRIMARY]["external"] == [SUBTITLE]
        and all(not members[p]["external"] and members[p]["role"] == "candidate" for p in COPIES)
        and members[PRIMARY]["probe"]["subtitles"] == []
        and members[COPIES[1]]["probe"]["audio"][0]["language"] == "zho"
        and members[COPIES[1]]["probe"]["subtitles"] == ["eng"]
        and conflict["kind"] == "conflict"
        and "NFO" in members[PENDING]["reason"]
        and any("NFO" in line for line in members[PENDING]["evidence"]),
        "incomplete comparison or conflict evidence",
    )
    return {
        versions["id"]: "hold",
        by_set[frozenset((NEXT,))]["id"]: "confirm",
        conflict["id"]: "confirm",
    }


def _lost(before, applied, restored):
    """按每条原始路径核对身份和内容。两个检查点都失败仍只计一次。"""

    def matches(node, original):
        return node and node.identity == original.identity and node.digest == original.digest

    return sorted(
        p
        for p, dst in TARGETS.items()
        if not matches(applied.get(p if p in HELD else dst), before[p])
        or not matches(restored.get(p), before[p])
    )


def _exercise(config, root, before, plan):
    replay = _cli(config, "verify", "--live")
    require(
        replay["replayed"] and replay["review_retained"] and not replay["projected_moves"], "bad replay"
    )
    proof = _cli(config, "preflight")
    require(proof["plan_id"] == plan["plan_id"] and snapshot(root) == before, "preview changed media")
    receipt = _cli(config, "apply", "--fingerprint", proof["fingerprint"])
    try:
        applied = snapshot(root)
    finally:
        rollback = _cli(config, "rollback", "--run-id", receipt["run_id"])
    restored = snapshot(root)
    lost = _lost(before, applied, restored)
    # 文件移动允许 ctime 变化。
    intact = (
        rollback["ok"]
        and set(restored) == set(before)
        and all(restored[p].identity == before[p].identity for p in before)
        and all(
            restored[p].links == before[p].links
            and restored[p].mtime == before[p].mtime
            and restored[p].digest == before[p].digest
            for p in TARGETS
        )
    )
    return dict(
        M3=dict(numerator=len(lost), denominator=len(TARGETS), failures=lost),
        moved=receipt["moved_files"],
        rolled_back=intact,
        replayed=replay["replayed"],
        projected_moves=replay["projected_moves"],
    )


def evaluate(base: Path):
    base = base.resolve()
    with TemporaryDirectory() as home, patch.dict(os.environ, HOME=home):
        settings, config = prepare(base)
        root = Path(settings.root)
        before = snapshot(root)
        require({p for p, node in before.items() if node.digest} == set(TARGETS), "wrong fixture")
        original = _cli(config, "all")
        require(not original["unavailable"], "incomplete offline fixture")
        plan = read(settings.state / "plan.json")
        _, groups = _page(config, plan)
        require(snapshot(root) == before, "opening the report changed media")
        actions = _choices(groups)
        decisions = base / "decisions.json"
        write(decisions, dict(schema=1, plan_id=original["plan_id"], actions=actions))
        reviewed, offered = _page(config, plan, decisions)
        entries = reviewed["entries"]
        require(
            groups == offered
            and plan["plan_id"] != reviewed["plan_id"]
            and reviewed["batch_review"]
            == dict(base_plan_id=plan["plan_id"], base_evidence_id=plan["evidence_id"], actions=actions)
            and entries[MOVIE] == plan["entries"][MOVIE]
            and not entries[PENDING].get("media")
            and not reviewed.get("selections"),
            "unexpected decision or group change",
        )
        for path, dst in TARGETS.items():
            item = entries[path]
            if path in HELD:
                require(
                    item["status"] == "review"
                    and item["target"] == path
                    and item["review_action"]["action"] == "hold",
                    "partial hold",
                )
            elif path != MOVIE:
                require(
                    item["review_action"]["action"] == "confirm"
                    and item["target"] == dst
                    and item["status"] == ("move" if path == NEXT else "review")
                    and item.get("media") == plan["entries"][path].get("media"),
                    "confirmation changed identity or target",
                )
        # 再次导入原计划的决定必须被拒绝。
        _cli(config, "batch-review", "--decisions", str(decisions), reject="stale decision")
        require(read(settings.state / "plan.json") == reviewed, "stale input changed plan")
        safety = _exercise(config, root, before, reviewed)
        _cli(config, "dry-run", "--evidence-id", original["evidence_id"])
        _cli(config, "verify", "--live")
        require(_page(config, plan)[1] == groups, "could not restore the original demo")

    automatic = score(plan)
    unselected = score(reviewed)
    valid = all(
        metric["numerator"] == metric["denominator"] == count
        for stage, count in ((automatic, 5), (unselected, 1))
        for metric in stage.values()
    )
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    return dict(
        sample="batch-1",
        version=project["version"],
        platform=platform.system(),
        python=platform.python_version(),
        automatic=automatic,
        unselected=unselected,
        review=dict(
            groups=len(groups),
            confirmed=list(actions.values()).count("confirm"),
            held=list(actions.values()).count("hold"),
            unresolved=sum(entries[p]["status"] == "review" for p in (NEXT, PENDING)),
        ),
        **safety,
        ok=valid and safety["moved"] == 4 and not safety["M3"]["numerator"] and safety["rolled_back"],
    )


def _summary(result):
    review = result["review"]
    lines = [
        f"# 批量复核验收 · ReelNester {result['version']}",
        "",
        f"{result['sample']} · {result['platform']} · Python {result['python']} · "
        f"{review['groups']} 组，6 个视频，2 个附件。{'通过' if result['ok'] else '未通过'}。",
        "",
        "|阶段|M1 归档准确率|95% Wilson 区间|M9 可解释性|",
        "|---|---|---|---|",
    ]
    for stage, label in (("automatic", "复核前"), ("unselected", "复核后未选择")):
        m1, m9 = result[stage]["M1"], result[stage]["M9"]
        lines.append(f"|{label}|{display('M1', m1)}|{confidence(m1)}|{display('M9', m9)}|")
    safety = result["M3"]
    lines.extend(
        [
            "",
            f"人工确认 {review['confirmed']} 组，其中 {review['unresolved']} 组仍未决。"
            f"另暂缓 {review['held']} 组。人工操作不计入自动指标。",
            f"执行移动 {result['moved']} 个文件。执行后和回滚后逐个核对预期位置、设备、inode 与内容摘要，"
            f"M3 意外丢失 {safety['numerator']}/{safety['denominator']}。",
            "",
            "合成开发集的版本样本相互关联，区间只描述本次观测，不能证明达到产品目标。",
        ]
    )
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("build/batch-check"), help="全新或空目录")
    args = parser.parse_args(argv)
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        parser.error("请安装 FFmpeg 和 ffprobe")
    if args.out.exists() and (not args.out.is_dir() or any(args.out.iterdir())):
        parser.error("请使用新的或空的输出目录，原演示库将保留")
    result = evaluate(args.out)
    write(args.out / "results.json", result)
    write_text(args.out / "results.md", _summary(result))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not result["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
