"""Independent labels for a disposable library, measured before and after external repairs."""

import hashlib
import json
import shutil
import subprocess
from collections import Counter
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from reelnester import pipeline
from reelnester.config import Settings
from reelnester.io import read, write
from reelnester.providers import cache_name

AS_OF = date(2025, 1, 15)
SHOW = "TV Shows/Opal Orchard (2020)"
FIRST = f"{SHOW}/Season 01"
SECOND = f"{SHOW}/Season 02"
GOOD = f"{FIRST}/Opal Orchard (2020) - S01E01.mkv"
MISSING = f"{FIRST}/Opal Orchard (2020) - S01E03.mkv"
MISMATCH = f"{SECOND}/Opal Orchard (2020) - S02E02.mkv"
MINT = "Movies/Mint Field (2020)"
COPPER = "Movies/Copper Reef (2019)"
CROSS = f"{MINT}/Copper Reef (2019).mkv"
ORPHAN = f"{MINT}/Lost.zh.srt"
EMPTY = f"{MINT}/Empty"
BAD = "Movies/Glass Trestle (2020)/Glass Trestle (2020).mkv"
SHORT = "Movies/Cloud Jig (2020)/Cloud Jig (2020).mkv"
TAIL = "Movies/Dust Atlas (2020)/Dust Atlas (2020).mkv"
FRAME = "Movies/Paper Fern (2020)/Paper Fern (2020).mkv"
TAG = "Movies/Crimson Valve (2020)/Crimson Valve (2020) [1080p].mkv"

# Keep these labels independent of the inventory, planner and audit output.
# A future air date and an unknown date both remain true after all repairs.
NOTICES = (
    ("unreleased", FIRST, 1, 4),
    ("date_unknown", FIRST, 1, 5),
)
REMAINING = NOTICES + (
    ("missing_episode", FIRST, 1, 3),
    ("unreadable", BAD, None, None),
)
QUICK = REMAINING + (
    ("episode_mismatch", MISMATCH, 2, 2),
    ("cross_work", CROSS, None, None),
    ("orphan_attachment", ORPHAN, None, None),
    ("residual_directory", EMPTY, None, None),
    ("suspected_truncation", SHORT, None, None),
    ("wrong_resolution", TAG, None, None),
)
DEEP_ONLY = (
    ("suspected_truncation", TAIL, None, None),
    ("decode_error", FRAME, None, None),
)
EXPECTED = {
    "quick": QUICK,
    "deep": QUICK + DEEP_ONLY,
    "partial": REMAINING + DEEP_ONLY,
    "repaired": NOTICES,
}


def score(expected, findings):
    """A duplicate or an issue at another path or slot is not a second hit."""
    labeled = Counter(expected)
    found = Counter((f["code"], f["path"], f.get("season"), f.get("episode")) for f in findings)

    def by_code(items):
        return Counter(key[0] for key in items.elements())

    hits = by_code(labeled & found)
    extra = by_code(found - labeled)
    missed = by_code(labeled - found)

    def metrics(tp, fp, fn):
        return dict(
            tp=tp,
            fp=fp,
            fn=fn,
            precision=tp / (tp + fp) if tp + fp else None,
            recall=tp / (tp + fn) if tp + fn else None,
        )

    # Report unexercised categories with null rates, never as successful detections.
    codes = {label[0] for labels in EXPECTED.values() for label in labels} | {
        "identity_unknown",
        "season_unknown",
        "episode_unknown",
        "resolution_unknown",
        "probe_unavailable",
        "decode_unavailable",
        "changed",
        "special_file",
    }
    return dict(
        total=metrics(hits.total(), extra.total(), missed.total()),
        by_code={
            k: metrics(hits[k], extra[k], missed[k])
            for k in sorted(codes | hits.keys() | extra.keys() | missed.keys())
        },
    )


WORKS = {
    701: ("Opal Orchard", "2020"),
    702: ("Mint Field", "2020"),
    703: ("Copper Reef", "2019"),
    704: ("Glass Trestle", "2020"),
    705: ("Cloud Jig", "2020"),
    706: ("Dust Atlas", "2020"),
    707: ("Paper Fern", "2020"),
    708: ("Crimson Valve", "2020"),
}
AIR_DATES = {
    1: ("2020-01-05", "2020-01-12", "2025-01-14", "2025-01-16", ""),
    2: ("2024-05-02", "2024-05-09"),
}


def _seed(cache):
    def put(key, value):
        write(cache / cache_name(key), dict(key=key, value=value))

    for ident, (name, year) in WORKS.items():
        kind = "tv" if ident == 701 else "movie"
        item = dict(kind=kind, id=ident, name=name, original=name, year=year)
        seasons = {"1": 5, "2": 2} if kind == "tv" else {}
        for query_year in ("",) if seasons else ("", year):
            put(("search", kind, name, query_year, 1), dict(pages=1, items=[item]))
        put(
            ("detail", kind, ident), dict(item, en=name, aliases=[], imdb="", seasons=seasons, runtime=1)
        )
    for season, dates in AIR_DATES.items():
        episodes = []
        for number, day in enumerate(dates, 1):
            title = f"Notebook {number}"
            episodes.append(
                dict(
                    id=7100 + season * 10 + number,
                    season=season,
                    episode=number,
                    name=title,
                    en=title,
                    air_date=day,
                    year=day[:4],
                    runtime=1,
                )
            )
        put(("season", 701, season), episodes)


def _nfo(path, ident):
    name, year = WORKS[ident]
    tag = "tvshow" if ident == 701 else "movie"
    path.write_text(
        f"<{tag}><tmdbid>{ident}</tmdbid><title>{name}</title><year>{year}</year></{tag}>",
        encoding="utf-8",
    )


def _episode_nfo(root, number):
    (root / MISMATCH).with_suffix(".nfo").write_text(
        "<episodedetails><showtitle>Opal Orchard</showtitle>"
        f"<season>2</season><episode>{number}</episode><tmdbid>{7120 + number}</tmdbid></episodedetails>",
        encoding="utf-8",
    )


def _render(path, seconds):
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=160x90:r=5",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=8000:cl=mono",
            "-t",
            str(seconds),
            "-c:v",
            "ffv1",
            "-level:v",
            "3",
            "-slicecrc",
            "1",
            "-c:a",
            "flac",
            "-threads",
            "1",
            path,
        ],
        check=True,
        timeout=30,
    )


def _damage_frame(source, data):
    # Select a video packet, not an arbitrary offset in container metadata.
    raw = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "packet=pos,size",
            "-of",
            "json",
            source,
        ],
        timeout=30,
    )
    packets = json.loads(raw)["packets"]
    middle = packets[len(packets) // 2]
    start = int(middle["pos"]) + int(middle["size"]) // 2
    return data[:start] + bytes(128) + data[start + 128 :]


def _prepare(base):
    root = base / "library"
    config = Settings(root=str(root), state=base / "state").check()
    _seed(config.state / "cache")
    for ident, (name, year) in WORKS.items():
        if ident == 703:
            continue
        folder = root / (SHOW if ident == 701 else f"Movies/{name} ({year})")
        folder.mkdir(parents=True)
        _nfo(folder / ("tvshow.nfo" if ident == 701 else "movie.nfo"), ident)
    (root / FIRST).mkdir()
    (root / SECOND).mkdir()
    (root / EMPTY).mkdir()
    (root / ORPHAN).write_text("unassigned", encoding="utf-8")
    (root / GOOD).with_suffix(".en.srt").write_text("assigned", encoding="utf-8")
    _nfo((root / CROSS).with_suffix(".nfo"), 703)
    _episode_nfo(root, 1)

    source = base / "source.mkv"
    _render(source, 60)
    data = source.read_bytes()
    for path in (
        GOOD,
        GOOD.replace("E01", "E02"),
        MISMATCH.replace("E02", "E01"),
        MISMATCH,
        f"{MINT}/Mint Field (2020).mkv",
        CROSS,
        TAG,
    ):
        (root / path).write_bytes(data)
    (root / BAD).write_bytes(b"not a media container")
    _render(root / SHORT, 18)
    (root / TAIL).write_bytes(data[: len(data) // 2])
    (root / FRAME).write_bytes(_damage_frame(source, data))

    # Preserve a real pre-existing inventory, evidence set and plan through all rescans.
    for command in ("scan", "fetch", "dry-run"):
        pipeline.run(command, config)
    if not read(config.state / "plan.json")["entries"] or any(
        q["error"] for q in read(config.state / "evidence.json")["queries"]
    ):
        raise AssertionError("incomplete offline fixture")
    return config, data


def _partial(root, data):
    (root / COPPER).mkdir()
    _nfo(root / COPPER / "movie.nfo", 703)
    for item in (root / CROSS, (root / CROSS).with_suffix(".nfo")):
        item.rename(root / COPPER / item.name)
    _episode_nfo(root, 2)
    (root / ORPHAN).rename(root / MINT / "Mint Field (2020).zh.srt")
    (root / EMPTY).rmdir()
    (root / TAG).rename(root / TAG.replace(" [1080p]", ""))
    (root / SHORT).write_bytes(data)


def _finish(root, data):
    for path in (MISSING, BAD, TAIL, FRAME):
        (root / path).write_bytes(data)


def _snapshot(root, omit=None):
    """Compare identity and contents, ignoring access times caused by reading."""
    result = {}
    for item in root.rglob("*"):
        if omit is not None and item.is_relative_to(omit):
            continue
        stat = item.lstat()
        content = hashlib.sha256(item.read_bytes()).digest() if item.is_file() else None
        result[item.relative_to(root)] = (
            stat.st_dev,
            stat.st_ino,
            stat.st_nlink,
            stat.st_mode,
            stat.st_mtime_ns,
            stat.st_ctime_ns,
            content,
        )
    return result


def _scan(config, stage):
    from reelnester import audit

    root, out = Path(config.root), config.state / "audit"
    deep = () if stage == "quick" else (GOOD, TAIL, FRAME)
    damaged = (TAIL, FRAME) if stage in ("deep", "partial") else ()
    paths = {p.relative_to(root).as_posix() for p in root.rglob("*.mkv")}
    media_before, state_before = _snapshot(root), _snapshot(config.state, out)
    report = audit.run(config, as_of=AS_OF, deep=deep)
    if media_before != _snapshot(root) or state_before != _snapshot(config.state, out):
        raise AssertionError("audit changed the archive or pre-existing plan state")
    repairs = read(out / "repairs.json")
    if (
        read(out / "report.json") != report
        or repairs["audit_id"] != report["audit_id"]
        or repairs["executable"] is not False
    ):
        raise AssertionError("mismatched or executable repair preview")
    findings = report["findings"]
    for f, suggestion in zip(findings, repairs["suggestions"], strict=True):
        if (
            not f["evidence"]
            or f["risk"] not in {"P0", "P1", "P2"}
            or not suggestion.pop("advice")
            or f != suggestion
        ):
            raise AssertionError("finding lacks evidence or risk-based advice")
    checks = {path: check["deep"] for path, check in report["checks"].items()}
    wanted = {
        p: "failed" if p in damaged else "decoded" if p in deep else "not_requested" for p in paths
    }
    if checks != wanted:
        raise AssertionError("deep decoding did not cover exactly the requested paths")
    return dict(
        score(EXPECTED[stage], findings),
        videos=len(paths),
        deep=dict(Counter(checks.values())),
        media_unchanged=True,
        plan_unchanged=True,
        preview_verified=True,
    )


def evaluate():
    with TemporaryDirectory() as tmp:
        config, data = _prepare(Path(tmp).resolve())
        root = Path(config.root)
        stages = {}
        for stage in EXPECTED:
            if stage == "partial":
                _partial(root, data)
            if stage == "repaired":
                _finish(root, data)
            stages[stage] = _scan(config, stage)
    ok = all(not result["total"]["fp"] and not result["total"]["fn"] for result in stages.values())
    return dict(fixture="audit-1", as_of=AS_OF.isoformat(), stages=stages, ok=ok)


if __name__ == "__main__":
    missing = [name for name in ("ffmpeg", "ffprobe") if not shutil.which(name)]
    if missing:
        result = dict(ok=False, missing=missing)
    else:
        try:
            result = evaluate()
        except Exception as exc:
            # Avoid publishing exception messages containing filesystem paths.
            result = dict(ok=False, error=type(exc).__name__)
    print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(int(not result["ok"]))
