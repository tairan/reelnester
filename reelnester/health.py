"""Read-only local health scans and explicitly redacted aggregate exports."""

import re
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from . import health_library, health_report, health_space, health_trend, index_walk, inventory
from .io import read, write, write_text
from .signals import TYPES
from .tree import digest, require

_COUNTS = (
    "works",
    "episodes",
    "files",
    "review_groups",
    "paths",
    "videos",
    "duplicates",
    "findings",
    "upgrades",
    "unresolved",
)
_STORAGE = (
    "bytes",
    "allocated",
    "quarantine_bytes",
    "shared_bytes",
    "pending_bytes",
    "theoretical_bytes",
    "released_bytes",
    "period_released_bytes",
)


def _redacted(report):
    """Build a new object. No free text, source names, IDs or dynamic keys cross this boundary."""

    def numbers(obj, keys):
        result = {k: obj[k] for k in keys}
        require(all(type(v) is int or v is None for v in result.values()), "invalid metric")
        return result

    trend = report["trend"]
    return dict(
        schema=1,
        summary=numbers(report["summary"], _COUNTS),
        storage=numbers(report["storage"]["summary"], _STORAGE),
        trend=dict(
            baseline=bool(trend["baseline"]),
            delta=numbers(trend["delta"], (*_COUNTS, "allocated")),
            **{key: len(trend[key]) for key in health_trend._STATES},
        ),
        partial=bool(report["partial"]),
        target_height=int(report["target_height"]),
        hash_duplicates=bool(report["hash_duplicates"]),
    )


def _previous(folder, fingerprint):
    latest = folder / "latest.json"
    require(not latest.is_symlink(), "unsafe health pointer")
    if not latest.exists():
        return None, None
    pointer = read(latest)
    sid = pointer.get("id") if isinstance(pointer, dict) else None
    require(isinstance(sid, str) and re.fullmatch("[a-f0-9]{64}", sid), "invalid health pointer")
    path = folder / sid / "report.json"
    require(
        not path.parent.is_symlink() and not path.is_symlink() and path.is_file(),
        "unsafe health snapshot",
    )
    previous = read(path)
    require(
        isinstance(previous, dict) and digest(previous) == sid and previous.get("schema") == 1,
        "damaged or incompatible health snapshot",
    )
    require(
        previous["source"] == fingerprint,
        "health source changed, check the mount or use a separate state",
    )
    return sid, previous


def _measure(settings, root, data, as_of, deep, now, target, hashing, previous):
    report, paths = health_library.inspect(settings, data, as_of, deep, now)
    storage = health_space.measure(root, data["rows"], paths, hash_duplicates=hashing)
    for group in storage["duplicates"]:
        report["findings"].append(
            dict(
                code="duplicate",
                title="独立文件内容相同",
                path=group["paths"][0],
                risk="P2",
                sha256=group["sha256"],
                paths=group["paths"],
                evidence=[f"完整 SHA-256 一致，共 {group['files']} 个独立文件", *group["paths"]],
                advice="先确认各条路径、其他硬链接和保留用途。重复提示不授权删除。",
            )
        )
    review = health_library.pending(settings)
    report.update(storage=storage, target_height=target, scanned_at=now.isoformat())
    report["trend"] = health_trend.compare(previous, report)
    report["upgrades"], report["assessment"] = health_library.upgrades(report)
    metrics = storage["summary"]
    summary = dict(
        works=len(report["works"]),
        episodes=len(report["episodes"]),
        files=metrics["files"],
        paths=metrics["paths"],
        videos=report.pop("videos"),
        review_groups=None if review["reason"] else len(review["groups"]),
        duplicates=metrics["duplicate_groups"],
        findings=len(report["findings"]),
        upgrades=len(report["upgrades"]),
        unresolved=len(report["unresolved"]),
    )
    report.update(
        schema=1,
        as_of=as_of.isoformat(),
        source=data["fingerprint"],
        hash_duplicates=hashing,
        review=review,
        summary=summary,
        partial=bool(
            report["partial"]
            or review["reason"]
            or metrics["hash_status"] == "incomplete"
            or any(i.get("recheck") for i in report["trend"]["unverified"])
        ),
    )
    return report


def _scan(source, root):
    index_walk.check_mounts(root)
    data = inventory._scan(source, archive_roots=(*TYPES, "_Review"), storage=True)
    require(
        all(data["rows"].get(p, {"kind": "dir"})["kind"] == "dir" for p in (*TYPES, "_Review")),
        "expected regular archive directories",
    )
    return data


def command(settings, *, as_of=None, deep=(), hash_duplicates=False, target_height=1080, redact=False):
    """Publish only complete snapshots of one stable source. Never touch audit or execution state."""
    settings.check()
    require(not settings.host, "health requires a local directory or mounted volume")
    require(target_height in health_library.WIDTHS, "unsupported upgrade target")
    now = datetime.now(timezone.utc)
    if as_of is not None:
        require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", as_of), "expected YYYY-MM-DD")
    cutoff = date.fromisoformat(as_of) if as_of else now.date()
    source = inventory.Source(settings.root)
    root = Path(source.root)
    folder = settings.state / "health"
    data = _scan(source, root)
    prior, previous = _previous(folder, data["fingerprint"])
    report = _measure(settings, root, data, cutoff, deep, now, target_height, hash_duplicates, previous)
    summary = report["summary"]
    if previous:
        for key in ("files", "videos"):
            require(
                not previous["summary"][key] or summary[key],
                "health inventory emptied, check the mount before using a separate state",
            )
    report["previous"] = prior
    report["trend"]["delta"] = health_trend.deltas(previous, report)
    sid = digest(report)
    destination = folder / sid
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder) as tmp:
        stage = Path(tmp)
        write(stage / "report.json", report)
        write_text(stage / "index.html", health_report.render(report))
        if redact:
            write(stage / "redacted.json", _redacted(report))
        require(
            data == _scan(source, root), "library changed during health scan, retry after writes stop"
        )
        require(not destination.exists() and not destination.is_symlink(), "health snapshot exists")
        stage.rename(destination)
    write(folder / "latest.json", dict(schema=1, id=sid))
    return dict(
        ok=True,
        mode="read-only",
        summary=summary,
        partial=report["partial"],
        report=f"health/{sid}/report.json",
        page=f"health/{sid}/index.html",
        redacted=f"health/{sid}/redacted.json" if redact else None,
    )
