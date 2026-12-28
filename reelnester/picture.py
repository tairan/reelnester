"""Read-only A/B picture analysis, independent of plan publication and execution."""

import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from . import execution, filematch, picture_pairs, picture_report, picture_signal, probe
from .io import read, write, write_text
from .tree import digest, require

POLICY = "picture-v1"


def _tool(name):
    try:
        version = (
            subprocess.run(
                [name, "-version"], stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=5
            )
            .stdout.splitlines()[0]
            .split()[2]
            .decode("ascii")
        )
        if re.fullmatch(r"[A-Za-z0-9_.+~-]{1,80}", version):
            return version
    except (OSError, subprocess.SubprocessError, UnicodeError, IndexError):
        pass
    return "未测"


def _unchanged(root, rows, identities):
    for path, expected in identities.items():
        current = filematch.identity(root, path, rows[path], native=True)
        require(list(current) == expected, "video identity changed, create a new preview")


def _sample(pair, root, rows, tools):
    anchors, error = picture_pairs.anchors(pair)
    if error or picture_pairs.restriction(pair):
        return
    paths = (pair["left"], pair["right"])
    identities = {p: f["identity"] for p, f in zip(paths, pair["files"], strict=True)}
    _unchanged(root, rows, identities)
    if "ffprobe" not in tools:
        tools["ffprobe"] = _tool("ffprobe")
    try:
        for path, expected in zip(paths, pair["probes"], strict=True):
            pair["headers"].append(probe.picture_stream(root / path, expected))
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError, AttributeError):
        pair["headers"].append(dict(error="无法读取双方主视频流，检查 ffprobe 和文件状态"))
    _unchanged(root, rows, identities)
    if not picture_pairs.header_error(pair["headers"]):
        if "ffmpeg" not in tools:
            tools["ffmpeg"] = _tool("ffmpeg")
        pair["windows"] = picture_signal.measure(
            root / paths[0], root / paths[1], anchors, pair["probes"]
        )
        _unchanged(root, rows, identities)


def _compare(pair):
    anchors, stop = picture_pairs.anchors(pair)
    content = stop or "同一剪辑的五段音画匹配，取中间三段复核"
    stop = stop or picture_pairs.restriction(pair) or picture_pairs.header_error(pair["headers"])
    windows = pair["windows"]
    winner, notes, reason = None, [], stop
    if not stop:
        decision = picture_signal.judge(windows, pair["probes"])
        reason, notes = decision["reason"], decision["notes"]
        if decision["side"] is not None:
            winner = (pair["left"], pair["right"])[decision["side"]]
            if pair["locked"] and winner != pair["primary"]:
                notes.append(reason)
                reason = "画面与当前明确的选版偏好冲突，保留现有主版"
                winner = None
    keys = (
        "left",
        "right",
        "title",
        "targets",
        "primary",
        "primary_target",
        "baseline_reason",
        "edition",
        "preference",
    )
    return dict(
        {k: pair[k] for k in keys},
        content=content,
        decision="suggest" if winner else "fallback",
        winner=winner,
        reason=reason,
        notes=notes,
        windows=windows,
        anchors=anchors,
        versions=[picture_pairs.version(item) for item in pair["probes"]],
    )


def evaluate(snapshot):
    """Reproduce the recommendation and its evidence without providers, decoders or a mounted source."""
    require(
        snapshot["schema"] == 1
        and snapshot["policy"] == POLICY
        and snapshot["algorithm"] == picture_signal.POLICY,
        "unsupported picture policy, replay with the original version",
    )
    pairs = [_compare(pair) for pair in snapshot["pairs"]]
    suggested = [p for p in pairs if p["winner"]]
    windows = [w for p in pairs for w in p["windows"]]
    summary = dict(
        pairs=len(pairs),
        suggested=len(suggested),
        fallback=len(pairs) - len(suggested),
        disagreements=sum(p["winner"] != p["primary"] for p in suggested),
        large_groups=len(snapshot["larger"]),
    )
    cost = dict(
        elapsed_ms=snapshot["elapsed_ms"],
        attempts=sum(w["attempts"] for w in windows),
        decoded_frames=sum(w["decoded_frames"] for w in windows),
        windows=len(windows),
        valid_windows=sum(w["ok"] for w in windows),
    )
    fields = (
        "schema",
        "policy",
        "algorithm",
        "captured",
        "tools",
        "scan_id",
        "evidence_id",
        "plan_id",
        "compared",
        "limited",
        "larger",
    )
    return dict(
        {k: snapshot[k] for k in fields},
        id=digest(snapshot),
        method=picture_signal.METHOD,
        budget=picture_signal.BUDGET,
        profile=picture_pairs.PROFILE,
        cost=cost,
        summary=summary,
        pairs=pairs,
    )


def _result(report, replayed):
    sid = report["id"]
    return dict(
        ok=True,
        mode="read-only",
        replayed=replayed,
        id=sid,
        plan_id=report["plan_id"],
        summary=report["summary"],
        cost=report["cost"],
        report=f"picture/{sid}/report.json",
        page=f"picture/{sid}/index.html",
    )


def replay(state, sid):
    require(re.fullmatch(r"[0-9a-f]{64}", sid), "invalid picture snapshot ID")
    folder = state / "picture" / sid
    require(not folder.parent.is_symlink() and not folder.is_symlink(), "unsafe picture snapshot")
    for name in ("observations.json", "report.json", "index.html"):
        path = folder / name
        require(not path.is_symlink() and path.is_file(), "unsafe or missing picture report")
    snapshot = read(folder / "observations.json")
    require(digest(snapshot) == sid, "picture observations differ from the requested ID")
    report = evaluate(snapshot)
    require(
        digest(report) == digest(read(folder / "report.json"))
        and picture_report.render(report) == (folder / "index.html").read_text(encoding="utf-8"),
        "picture report differs from offline replay",
    )
    return _result(report, True)


def command(settings):
    """Measure only local, validated pairs. Leave all preview and authorization files intact."""
    settings.check()
    require(not settings.host, "picture needs a local library, not SSH")
    root = Path(settings.source.root)
    require(settings.probe_root in (None, root), "picture requires the original library, not a mirror")
    require(settings.best_version, "set best_version=true and run all first")
    index, plan, bundle = execution.reviewed_preview(settings)
    start = monotonic()
    snapshot = picture_pairs.collect(index, plan, bundle)
    # Even excluded pairs display frozen content and playback information.
    # An unchanged size and mtime alone cannot attest to those labels.
    identities = {
        path: item["identity"]
        for path, item in bundle.get("content", {}).get("files", {}).items()
        if item.get("native") and item["state"] == "ok"
    }
    _unchanged(root, index["rows"], identities)
    tools = {}
    for pair in snapshot["pairs"]:
        _sample(pair, root, index["rows"], tools)
    snapshot.update(
        schema=1,
        policy=POLICY,
        algorithm=picture_signal.POLICY,
        captured=datetime.now(timezone.utc).isoformat(),
        elapsed_ms=round((monotonic() - start) * 1000),
        tools={"ffmpeg": "未调用", "ffprobe": "未调用", **tools},
    )
    report = evaluate(snapshot)
    folder = settings.state / "picture"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / report["id"]
    with TemporaryDirectory(dir=folder) as tmp:
        stage = Path(tmp)
        write(stage / "observations.json", snapshot)
        write(stage / "report.json", report)
        write_text(stage / "index.html", picture_report.render(report))
        _, current, _ = execution.reviewed_preview(settings)
        require(current == plan, "preview changed during picture analysis")
        _unchanged(root, index["rows"], identities)
        require(not target.is_symlink() and not target.exists(), "picture snapshot already exists")
        stage.rename(target)
    return _result(report, False)
