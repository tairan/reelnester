"""用临时合成片源离线验收五种版本偏好、策略回退和文件回滚。"""

import argparse
import json
import os
import platform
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

PICTURE, LANGUAGE, SPACE, COMPATIBLE = (f"_Incoming/{d}/Night.Ferry.S01E01.mkv" for d in "ABCD")
SUB = LANGUAGE[:-4] + ".zh.srt"
MOVIE = "_Incoming/Blue.Observatory.2020.mkv"
CAPTION = MOVIE[:-4] + ".en.srt"
DISC = "_Incoming/Blue Observatory (2020)"
FILES = ("BDMV/index.bdmv", "BDMV/PLAYLIST/00001.mpls", "BDMV/STREAM/00001.m2ts", "movie.nfo")
ANCHOR = f"{DISC}/{FILES[0]}"
EMPTY = "CERTIFICATE/BACKUP"
DEST = "Movies/Blue Observatory (2020)"
VERSIONS = {
    PICTURE: ("320x180", "ffv1", "flac", "mono", "eng"),
    LANGUAGE: ("224x126", "ffv1", "flac", "mono", "zho"),
    SPACE: ("160x90", "libx264", "aac", "mono", "eng"),
    COMPATIBLE: ("192x108", "libx264", "aac", "stereo", "eng"),
}
WINNERS = dict(
    picture=PICTURE, language=LANGUAGE, space=SPACE, compatibility=COMPATIBLE, original=PICTURE
)


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-n", "-v", "error", *args], check=True, timeout=60)


def prepare(base: Path):
    """只建离线缓存、四版剧集和一条外置字幕。由调用方冻结各轮快照。"""
    base = base.resolve()
    require(not base.exists() or not any(base.iterdir()), "use a new or empty output directory")
    cache = base / "state/cache"
    cache.parent.mkdir(parents=True)
    with TemporaryDirectory(dir=base) as tmp:
        (demo.prepare(Path(tmp)).state / "cache").rename(cache)
    movie = cache / cache_name(("detail", "movie", 902))
    detail = read(movie)
    detail["value"]["runtime"] = 40
    write(movie, detail)
    root = base / "library"
    for path, (size, video, audio, channels, lang) in VERSIONS.items():
        (root / path).parent.mkdir(parents=True)
        # 每十秒一帧，静音轨长度与节目一致。显式标记 SDR，避免从位深推断。
        frames = ["-f", "lavfi", "-i", f"color=size={size}:rate=1/10"]
        silence = ["-f", "lavfi", "-i", f"anullsrc=r=8000:cl={channels}"]
        encode = ["-c:v", video, "-vf", "setparams=color_trc=bt709", "-bf", "0"]
        track = ["-c:a", audio, "-metadata:s:a:0", f"language={lang}"]
        _ffmpeg(*frames, *silence, "-t", "2400", *encode, *track, "-threads", "1", root / path)
    require(
        all((root / SPACE).stat().st_size < (root / p).stat().st_size for p in VERSIONS if p != SPACE),
        "ambiguous size fixture",
    )
    write_text(root / SUB, "1\n00:00:02,000 --> 00:00:04,000\n夜航\n")
    config = base / "library.toml"
    write_text(config, 'state="state"\nroot="library"\nbest_version=true\n')
    return configure(config), config


def add_movie(root):
    shutil.copyfile(root / PICTURE, root / MOVIE)
    write_text(root / CAPTION, "1\n00:00:02,000 --> 00:00:04,000\nOrbit\n")
    # 只有 Jellyfin 模板会遇到这个大小写冲突。历史快照没有此目录。
    (root / "TV Shows/NIGHT Ferry (2019) [tmdbid-901]").mkdir(parents=True)


def add_disc(root):
    """结构测试盘，索引和播放列表为占位内容，不宣称可播放。"""
    disc = root / DISC
    for name in FILES[:2]:
        write_text(disc / name, name)
    (disc / EMPTY).mkdir(parents=True)
    (disc / FILES[2]).parent.mkdir()
    _ffmpeg("-i", root / COMPATIBLE, "-c", "copy", disc / FILES[2])
    write_text(
        disc / "movie.nfo",
        "<movie><title>Blue Observatory</title><year>2020</year><tmdbid>902</tmdbid></movie>",
    )


def _cli(config, command, *args, expected=0):
    output, errors = StringIO(), StringIO()
    with redirect_stdout(output), redirect_stderr(errors):
        code = cli.main([command, "--config", str(config), *map(str, args)])
    require(code == expected, f"{command} returned {code}, expected {expected}")
    if code != 2:
        return json.loads(output.getvalue())


# 固定答案和路径标签，不从候选计划提取赢家、作品、字幕所有者或命名。
TAGS = {PICTURE: "8ba80e6927", LANGUAGE: "413875a433", SPACE: "bf0da8dbb2", COMPATIBLE: "3a83e75e88"}
REASONS = dict(
    picture="实测画面像素",
    language="zho",
    space="快照最小文件",
    compatibility="AAC 双声道",
    original="回退画质",
)
WORK = dict(work="movie/902", season=None, episode=None, edition="")


def labels(winner, *, history=False, disc=False):
    truth = {
        p: dict(work="tv/901", season=1, episode=1, edition="", primary=p == winner) for p in VERSIONS
    }
    truth[SUB] = dict(related=LANGUAGE)
    if disc:
        truth[ANCHOR] = WORK
        truth[MOVIE] = truth[CAPTION] = dict(status="review")
    elif not history:
        truth[MOVIE] = WORK
        truth[CAPTION] = dict(related=MOVIE)
    return truth


def targets(preference):
    winner = WINNERS[preference]
    folder = "TV Shows/Night Ferry (2019)" + (" {tmdb-901}" if preference == "picture" else "")
    stem = folder + "/Season 01/Night Ferry (2019) - S01E01"
    paths = {
        p: stem + ".mkv" if p == winner else f"_Review/Duplicates/{stem} [copy-{tag}].mkv"
        for p, tag in TAGS.items()
    }
    paths[SUB] = paths[LANGUAGE][:-4] + ".zh.srt"
    if preference == "original":
        paths.update({f"{DISC}/{name}": f"{DEST}/{name}" for name in FILES})
        paths[MOVIE], paths[CAPTION] = MOVIE, CAPTION
    else:
        paths[MOVIE] = DEST + "/Blue Observatory (2020).mkv"
        paths[CAPTION] = DEST + "/Blue Observatory (2020).en.srt"
    return paths


def score(preference, plan, repeat, projected):
    """一版剧集、散片或整盘各算一项。附件计入所有者，复核只计 M8。"""
    entries, paths = plan["entries"], targets(preference)
    winner = WINNERS[preference]
    disc = preference == "original"
    rows = []
    for p in (*VERSIONS, MOVIE, *([ANCHOR] if disc else [])):
        item = entries[p]
        members = [p]
        if p == ANCHOR:
            members = [f"{DISC}/{name}" for name in FILES]
        elif p in (LANGUAGE, MOVIE):
            members.append(SUB if p == LANGUAGE else CAPTION)
        held = disc and p == MOVIE
        duplicate = p in VERSIONS and p != winner
        status = "review" if held else "duplicate" if duplicate else "move"
        correct = all(
            entries[q]["status"] == status and entries[q]["target"] == paths[q] for q in members
        )
        media = item.get("media") or {}
        proof = item.get("evidence", [])
        if p in VERSIONS:
            expected = dict(kind="tv", id=901, season=1, episode=1, episode_id=903, version="")
            correct &= (
                expected.items() <= media.items()
                and not media.get("edition")
                and item.get("winner") == (winner if duplicate else None)
            )
            reason = plan.get("selections", {}).get(winner, {}).get("reason", "")
            size, video, audio, channels, language = VERSIONS[p]
            codec = "h264" if video == "libx264" else video
            fmt = f"{size.replace('x', '×')} {codec} SDR 8 bit"
            track = f"{audio} {1 if channels == 'mono' else 2} 声道 {language}"
            explained = (
                "TMDB tv/901 · Night Ferry (2019)" in proof
                and "S01E01，分集 ID 903，全季 1 集" in proof
                and any(fmt in line and track in line for line in proof)
                and REASONS[preference] in reason
                and reason in proof
                and reason in item["reason"]
                and (preference != "picture" or "媒体库命名模板 plex-v1" in proof)
            )
        elif held:
            correct &= all(
                entries[q].get("policy_hold") == "movie/902" and not entries[q].get("media")
                for q in members
            )
            explained = False
        else:
            expected = dict(kind="movie", id=902, season=None, episode=None)
            correct &= (
                expected.items() <= media.items()
                and not media.get("version")
                and not media.get("edition")
            )
            if p == ANCHOR:
                correct &= (
                    all(entries[q].get("disc_anchor") == ANCHOR for q in members)
                    and item.get("policy_original") == "movie/902"
                    and plan.get("disc_dirs", {}).get(f"{DISC}/{EMPTY}") == f"{DEST}/{EMPTY}"
                )
                explained = "NFO" in item["reason"] and any("TMDB 编号 902" in line for line in proof)
            else:
                explained = (
                    "TMDB movie/902 · Blue Observatory (2020)" in proof
                    and item["reason"] == "作品与元数据一致"
                )
        if not held and p in (LANGUAGE, MOVIE):
            attachment = entries[members[1]]
            correct &= attachment.get("related") == p
            explained &= bool(attachment.get("reason") and attachment.get("evidence"))
        same = all(repeat["entries"].get(q) == entries[q] for q in members)
        rows.append(
            dict(
                id=p,
                error=False,
                supported=True,
                automatic=item["status"] != "review",
                correct=correct,
                explained=correct and explained,
                replayed=correct and same,
            )
        )
    automatic = [row for row in rows if row["automatic"]]
    extra = [p for p, item in projected["entries"].items() if p != item["target"]]
    extra.extend(projected["create_dirs"])
    return dict(
        M1=rate(automatic, "correct", ci=True),
        M5=dict(numerator=len(extra), denominator=1, value=len(extra), failures=extra),
        M8=rate(rows, "replayed"),
        M9=rate(automatic, "explained"),
        review=len(rows) - len(automatic),
    )


def _rules(base, preference, template="inherit", *, name=None):
    path = base / f"{name or preference}.toml"
    scope = "*" if preference == "original" else "tv/901"
    languages = 'languages=["zho","eng"]\n' if preference == "language" else ""
    write_text(
        path,
        f'schema=1\nversion="1.0"\npreference="{preference}"\nscope=["{scope}"]\ntemplate="{template}"\n{languages}',
    )
    return path


def _negative(config, history, current):
    """分别制造错误模板、当前目录碰撞及只在历史上发生的主版误判。"""
    base = config.parent
    wrong = base / "wrong.json"
    write(
        wrong,
        dict(
            schema=1,
            plans={history: labels(PICTURE, history=True), current["plan_id"]: labels(LANGUAGE)},
        ),
    )
    bad = _rules(base, "picture", "{filename}", name="invalid")
    _cli(config, "policy", "--rules", bad, expected=2)
    collision = _rules(base, "picture", "jellyfin-v1", name="collision")
    language = _rules(base, "language")
    for which, code, inputs in (
        (0, "destination", (collision,)),
        (1, "truth", (language, "--truth", wrong)),
    ):
        args = ("policy", "--history", history, "--rules", *inputs)
        rejected = _cli(config, *args, expected=1)
        pair = read(Path(rejected["report"]))["snapshots"]
        require(
            not rejected["ok"]
            and rejected["blocked"]
            and any(b["source"] == PICTURE and b["code"] == code for b in pair[which]["blockers"])
            and not pair[1 - which]["blockers"],
            "wrong snapshot blocked",
        )
        _cli(config, *args, "--enable", rejected["fingerprint"], expected=1)
        require(read(base / "state/plan.json") == current, "rejection changed the plan")


def _execute(config, plan, before, paths):
    root = config.parent / "library"
    proof = _cli(config, "preflight")
    require(proof["plan_id"] == plan["plan_id"] and before == snapshot(root), "preview changed media")
    receipt = _cli(config, "apply", "--fingerprint", proof["fingerprint"])
    try:
        applied = snapshot(root)
    finally:
        rollback = _cli(config, "rollback", "--run-id", receipt["run_id"])
    restored = snapshot(root)
    # 目录的子项和文件的 ctime 可改变。文件身份、内容、链接数与 mtime 必须一起保留。
    require(set(restored) == set(before) and rollback["ok"], "incomplete rollback")
    for p, node in before.items():
        require(restored[p].identity == node.identity, "original inode not restored")
        if node.digest:
            require(applied[paths[p]][:4] == restored[p][:4] == node[:4], f"wrong file at {p}")
    if ANCHOR in paths:
        require(applied[f"{DEST}/{EMPTY}"].digest is None, "empty disc directory lost")
    moves = sum(p != dst for p, dst in paths.items())
    require(receipt["moved_files"] == moves, "unexpected file count")
    return moves


def _trial(config, preference, history, current):
    base, state = config.parent, config.parent / "state"
    before = snapshot(base / "library")
    winner, disc = WINNERS[preference], preference == "original"
    template = {"picture": "plex-v1", "space": "default"}.get(preference, "inherit")
    rules = _rules(base, preference, template, name="rules" if disc else None)
    paths = targets(preference)
    truth = base / ("truth.json" if disc else f"{preference}.json")
    plans = {
        current["plan_id"]: labels(winner, disc=disc),
        history["plan_id"]: labels(winner, history=True),
    }
    write(truth, dict(schema=1, plans=plans))
    args = ("policy", "--rules", rules, "--history", history["plan_id"])
    offer = _cli(config, *args, "--truth", truth)
    require(
        offer["ok"] and not offer["blocked"] and offer["plan_id"] == current["plan_id"], "invalid offer"
    )
    present, previous = read(Path(offer["report"]))["snapshots"]
    require(
        present["plan_id"] == current["plan_id"]
        and previous["plan_id"] == history["plan_id"]
        and present["candidate_id"] == offer["candidate_id"]
        and not present["blockers"]
        and not previous["blockers"],
        "missing or blocked comparison",
    )
    for report, control in ((present, current), (previous, history)):
        checked = {p: row["expected"] for p, row in report["labels"].items() if row["after"]}
        require(checked == plans[control["plan_id"]] and not report["unlabelled"], "incomplete labels")
        changed = report["changes"]
        require(PICTURE in changed and (MOVIE in changed) == (disc and report is present), "wrong scope")
        for p, diff in changed.items():
            require(
                diff["before"]["target"] == control["entries"][p]["target"]
                and diff["after"]["target"] == paths[p],
                "reported target differs from independent expectation",
            )
    if preference == "picture":
        # 审核后去掉标注，仍使用原报告的指纹，必须拒绝。
        _cli(config, *args, "--enable", offer["fingerprint"], expected=2)
    require(read(state / "plan.json") == current, "unapproved plan changed")
    enabled = _cli(config, *args, "--truth", truth, "--enable", offer["fingerprint"])
    plan = read(state / "plan.json")
    require(
        enabled["ok"]
        and enabled["plan_id"] == plan["plan_id"] == offer["candidate_id"] != current["plan_id"]
        and plan["policy"]["rules"] == tomllib.loads(rules.read_text(encoding="utf-8")),
        "wrong enabled policy",
    )
    replay = _cli(config, "verify", "--live")
    require(
        replay["replayed"] and replay["review_retained"] and not replay["projected_unavailable"],
        "incomplete replay",
    )
    metrics = score(
        preference, plan, read(state / "repeat/plan.json"), read(state / "projected/plan.json")
    )
    ok = (
        all(metrics[key]["numerator"] == metrics[key]["denominator"] == 5 for key in ("M1", "M9"))
        and metrics["M8"]["numerator"] == metrics["M8"]["denominator"] == 5 + disc
        and not metrics["M5"]["value"]
        and metrics["review"] == int(disc)
    )
    moved = _execute(config, plan, before, paths) if ok else None
    restored = _cli(config, "policy", "--revert", plan["plan_id"])
    require(
        restored["ok"]
        and restored["plan_id"] == current["plan_id"]
        and read(state / "plan.json") == current,
        "different plan after revert",
    )
    return dict(
        **metrics,
        changed=len(present["changes"]),
        history_changed=len(previous["changes"]),
        moved=moved,
        rolled_back=moved is not None,
        reverted=True,
        ok=ok,
    )


def _capture(config):
    report = _cli(config, "all")
    plan = read(config.parent / "state/plan.json")
    require(
        not report["unavailable"]
        and not report["verification"]["projected_unavailable"]
        and report["plan_id"] == plan["plan_id"]
        and set(plan["selections"]) == {PICTURE},
        "incomplete offline control",
    )
    return plan


def evaluate(base: Path):
    base = base.resolve()
    with TemporaryDirectory() as home, patch.dict(os.environ, HOME=home):
        settings, config = prepare(base)
        root = Path(settings.root)
        history = _capture(config)
        add_movie(root)
        current = _capture(config)
        require(history["scan_id"] != current["scan_id"], "expected a distinct history")
        _negative(config, history["plan_id"], current)
        trials = {
            name: _trial(config, name, history, current)
            for name in ("picture", "language", "space", "compatibility")
        }
        add_disc(root)
        disc = _capture(config)
        require(disc["scan_id"] != current["scan_id"], "expected the disc in a fresh snapshot")
        trials["original"] = _trial(config, "original", history, disc)
        _cli(config, "verify", "--live")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    return dict(
        sample="policy-1",
        version=project["version"],
        platform=platform.system(),
        python=platform.python_version(),
        trials=trials,
        rejected=[
            "invalid-template",
            "target-conflict",
            "wrong-historical-primary",
            "wrong-fingerprint",
        ],
        ok=all(trial["ok"] for trial in trials.values()),
    )


def _summary(result):
    lines = [
        f"# 策略回测验收 · ReelNester {result['version']}",
        "",
        f"{result['sample']} · {result['platform']} · Python {result['python']} · {'通过' if result['ok'] else '未通过'}",
        "",
        "|偏好|M1 自动归档|95% Wilson 区间|M5 额外操作|M8 离线复现|M9 可解释性|复核|变更（当前/历史）|移动并回滚|",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    failures = []
    for name, trial in result["trials"].items():
        m1 = trial["M1"]
        lines.append(
            f"|{name}|{display('M1', m1)}|{confidence(m1)}|{display('M5', trial['M5'])}|"
            f"{display('M8', trial['M8'])}|{display('M9', trial['M9'])}|{trial['review']}|"
            f"{trial['changed']}/{trial['history_changed']}|{trial['moved'] or '未执行'}|"
        )
        for key in ("M1", "M5", "M8", "M9"):
            if trial[key]["failures"]:
                failures.append(f"{name} {key} 失败对象 " + "、".join(trial[key]["failures"]))
    lines.extend(
        [
            "",
            *failures,
            "每版剧集、散片或整盘各计一项，附件随所属视频。复核只计入 M8。M5 按每轮投影后的额外移动和建目录计。",
            "当前快照计分，历史快照单独核对标注和变更。变更按文件计，包含取舍理由变化。",
            "四种版本预期分别选出最大画面 A、中文音轨 B、最小文件 C、H.264 SDR 与 AAC 双声道 D。原盘轮另核对电影整盘归档。",
            "错误模板、目录冲突、历史主版误判和过期指纹均被拒绝。每轮回退恢复原计划，执行后核对文件身份、内容和回滚路径。",
            "均为离线合成开发样本。各行复用同一批片源，区间只描述观测，不能外推产品达标率。原盘只测目录结构，未测播放器。",
        ]
    )
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="全新或空目录")
    args = parser.parse_args(argv)
    if args.out.exists() and (not args.out.is_dir() or any(args.out.iterdir())):
        parser.error("请使用新的或空的输出目录")
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        parser.error("请安装包含 libx264、AAC、FFV1 及 FLAC 的 FFmpeg 和 ffprobe")
    result = evaluate(args.out)
    write(args.out / "results.json", result)
    write_text(args.out / "results.md", _summary(result))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not result["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
