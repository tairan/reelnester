"""Offline archive audit, independent of planning, execution and baseline promotion."""

import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path, PurePosixPath

from . import audit_identity, audit_media, companions, discs, inventory, layout, repository
from .audit_types import INCOMPLETE, advice, finding
from .catalog import title_key
from .io import write, write_text
from .pipeline import release_orders
from .providers import Store
from .signals import TYPES, VIDEO, code, extract
from .tree import digest, parent, path_key, require


def _prior(settings, data):
    """Only inherit an applied decision for the exact same file and library."""
    sid = settings.baseline_scan
    if not sid:
        return {}
    path = (settings.state / "catalog.sqlite").resolve()
    for suffix in ("-wal", "-journal"):
        log = path.with_name(path.name + suffix)
        require(not log.exists() or not log.stat().st_size, "catalog has pending changes")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        old = inventory.load(db, sid)
        require(old["baseline_fingerprint"] == data["fingerprint"], "baseline source mismatch")
        plan = repository.baseline_plan(db, sid)
    prior = {}
    for entry in (plan or {}).get("entries", {}).values():
        p = entry["target"]
        if (
            entry["status"] in ("move", "keep")
            and entry.get("media")
            and p in data["rows"]
            and p in old["rows"]
            and inventory.identity(data["rows"][p]) == inventory.identity(old["rows"][p])
        ):
            prior[p] = entry["media"]
    return prior


def _ordinary(rows):
    """Exclude complete disc groups and incomplete playback structures alike."""
    rows = {p: dict(row, change="unchanged") for p, row in rows.items()}
    groups = discs.discover(rows)
    protected = discs.protected_members(rows, groups)
    for group in groups:
        protected.update(group.dirs)
    return {
        p: row
        for p, row in rows.items()
        if p not in protected and not discs._STRUCTURE.intersection(p.casefold().split("/"))
    }


_BONUS = discs._BONUS.keys() | {"featurette"}
_QUALITY = r"(?:720p|1080p|2160p)"
_VERSION = re.compile(rf"(?i)(?:[ ._-]+{_QUALITY}|[ ._-]*\[({_QUALITY}(?: [^][\n]+)?)\])$")


def _variant(stem):
    match = _VERSION.search(stem)
    # Never strip a named cut or custom edition to claim a possible match.
    if match and (not match[1] or not layout._read_labels([match[1]])):
        return stem[: match.start()]
    return stem


def _bonus(path, *, directory=False):
    parts = path.split("/")
    parents = parts[2:] if directory else parts[2:-1]
    if any(part.casefold() in _BONUS for part in parents):
        return True
    if directory:
        return False
    item = PurePosixPath(path)
    if len(parts) < 3 or item.suffix.casefold() not in VIDEO - {".iso"}:
        return False
    # Technical tags can precede or follow the extra marker. Strip only
    # recognized labels and protect the complete title before comparing stems.
    stem = _variant(path_key(item.stem))
    tag = re.search(r"[._ -]+([^._ -]+)$", stem)
    if not tag or tag[1] not in _BONUS:
        return False
    title = re.sub(r" [(][0-9]{4}[)]$", "", parts[1])
    names = {title_key(parts[1]), title_key(title)} - {""}
    if title_key(stem) in names:
        return False
    prefix = _variant(stem[: tag.start()])
    return title_key(prefix) in names or code(prefix)[1] is not None


def _layout(rows, paths, all_rows):
    # The lack of a move proposal says nothing about whether an owner exists.
    # Preserve ambiguous matches and conventional group-wide art or metadata.
    stems = defaultdict(set)
    possible = defaultdict(set)
    scopes = set()
    for p in paths:
        item = PurePosixPath(p)
        stems[parent(p)].add(path_key(item.stem))
        # Alternative stems may prevent a false orphan warning, never establish ownership.
        variants = {path_key(item.stem), path_key(_variant(item.stem))} - {""}
        possible[item.parent].update(variants)
        if len(item.parent.parts) >= 3 and re.fullmatch(_QUALITY, item.parent.name, re.I):
            possible[item.parent.parent].update(variants)
        if alt := companions._VARIANT.fullmatch(item.stem):
            stems[parent(p)].add(path_key("".join(alt.groups())))
        scopes.update(map(str, item.parents))
    children = {parent(p) for p in all_rows}
    for p, row in rows.items():
        if row["kind"] == "dir":
            if "/" in p and p not in children and not row.get("hidden"):
                yield finding("residual_directory", p, "归档目录为空或只含系统项")
            continue
        if row["kind"] == "special":
            yield finding("special_file", p, "非常规文件或符号链接，未读取内容")
            continue
        if row.get("nfo", {}).get("error") == "unreadable":
            yield finding("unreadable", p, "没有读取 NFO 的权限")
        item = PurePosixPath(p)
        stem, ext = path_key(item.stem), item.suffix.lower()
        if ext not in companions._SUBS | companions._IMAGES | {".nfo"}:
            continue
        folder = item.parent
        if ext in companions._SUBS and str(folder) not in scopes:
            # Language or track folders may be nested under a subtitle directory.
            for scope in item.parents:
                if len(scope.parts) < 3:
                    break
                if scope.name.casefold() in companions._SUBDIRS:
                    folder = scope.parent
                    break
        names = stems[str(folder)]
        if any(
            key in names or ext in companions._SUBS and key in possible[folder]
            for key, _ in companions._names(item.stem, ext)
        ):
            continue
        if ext in companions._IMAGES:
            # Artwork may be shared, including custom artwork in its own folder.
            if str(folder) in scopes or str(folder.parent) in scopes and len(folder.parts) > 2:
                continue
        if ext == ".nfo" and stem in {"movie", "tvshow", "season", path_key(folder.name)}:
            if str(folder) in scopes or row.get("nfo", {}).get("type") in {"tvshow", "season"}:
                continue
        if ext in companions._SUBS and names:
            # Custom language suffixes and language-only names need review, not an orphan claim.
            if stem in companions._LABELS or any(
                stem[:i] in names for i, c in enumerate(stem) if c in ".-_"
            ):
                continue
        yield finding("orphan_attachment", p, "对应目录内未找到匹配的视频或作品")


def _summary(report, suggestions):
    def line(value):
        return "".join(c if c.isprintable() else " " for c in str(value))

    coverage = "有未核实项目" if report["partial"] else "已完成所选检查"
    lines = [
        f"归档审计  {report['as_of']}  ·  {coverage}",
        f"视频 {report['videos']}  ·  点名解码 {report['requested']}  ·  提示 {len(suggestions)}",
        f"审计编号 {report['audit_id']}",
        "仅供复核。未点名的视频不做完整解码，原盘结构不在检查范围内。手动处理后请用相同参数复查。",
    ]
    for item in suggestions:
        location = line(item["path"])
        if "season" in item and "episode" in item:
            location += f"  S{item['season']}E{item['episode']}"
        lines.extend(
            [
                "",
                f"{item['risk']}  {item['title']}  ·  {location}",
                "  " + "，".join(map(line, item["evidence"])),
                "  " + item["advice"],
            ]
        )
    return "\n".join(lines) + "\n"


def assess(settings, data, as_of, deep, now, *, verified=None, incomplete=()):
    """Inspect a supplied archive inventory without writing audit or planning state."""
    rows = _ordinary(data["rows"])
    paths = sorted(
        p
        for p, row in rows.items()
        if row["kind"] == "file" and PurePosixPath(p).suffix.lower() in VIDEO
    )
    deep = set(deep)
    require(deep.issubset(paths), "--deep requires an exact relative path to an archived video")
    # Bonus material has its own technical checks. A trailer must never inherit
    # the feature's expected length or count towards episode coverage.
    main = {
        p: row
        for p, row in rows.items()
        if p not in incomplete and not _bonus(p, directory=row["kind"] == "dir")
    }
    signals = extract(main, {}, include=paths, orders=release_orders(settings))
    store = Store(True, settings.state / "cache", legacy_dir=settings.legacy_cache)
    excluded = (
        p for p, row in data["rows"].items() if p not in rows and row["kind"] != "dir" and not _bonus(p)
    )
    items, expected = audit_identity.inspect(
        main, signals, store, as_of, _prior(settings, data), excluded=excluded, verified=verified
    )
    items.extend(
        finding("identity_unknown", p, "附属视频单独检查，不套用主片时长或统计季集")
        for p in paths
        if p not in main and p not in incomplete
    )
    items.extend(_layout(rows, paths, data["rows"]))
    root = settings.probe_root if settings.host else Path(data["root"])
    technical, checks = audit_media.inspect(
        rows, paths, root, native=not settings.host, deep=deep, expected=expected
    )
    if verified is not None:
        for path, seconds in expected.items():
            checks[path]["reference_seconds"] = seconds
    items.extend(technical)
    items.sort(key=lambda item: (item["risk"], item["path"], item["code"], item.get("episode") or 0))
    counts = Counter(item["code"] for item in items)
    decoding = Counter(check["deep"] for check in checks.values())
    report = dict(
        schema=1,
        as_of=as_of.isoformat(),
        audited_at=now.isoformat(),
        videos=len(paths),
        requested=len(deep),
        decoding=dict(decoding),
        excluded_nodes=len(data["rows"]) - len(rows),
        partial=bool(INCOMPLETE.intersection(counts)) or "unavailable" in decoding or not paths,
        counts=dict(counts),
        findings=items,
        checks=checks,
    )
    report["audit_id"] = digest(report)
    return report


def run(settings, *, as_of=None, deep=()):
    """Audit all archived files, including unchanged ones. No database or provider updates."""
    settings.check()
    source = inventory.Source(settings.root, settings.host)
    now = datetime.now(timezone.utc)
    as_of = now.date() if as_of is None else as_of
    require(type(as_of) is date, "expected an audit date")
    out = settings.state / "audit"
    for name in ("report.json", "repairs.json", "review.txt"):
        path = out / name
        require(not path.is_symlink() and (not path.exists() or path.is_file()), "unsafe audit output")
    roots = tuple(TYPES)
    data = inventory._scan(source, archive_roots=roots)
    report = assess(settings, data, as_of, deep, now)
    # Neither a new arrival nor an unreadable directory may produce a stale repair preview.
    latest = inventory._scan(source, archive_roots=roots)
    require(
        data["fingerprint"] == latest["fingerprint"]
        and data["rows"].keys() == latest["rows"].keys()
        and all(
            inventory.identity(row) == inventory.identity(latest["rows"][p])
            and row.get("nfo") == latest["rows"][p].get("nfo")
            and row.get("hidden") == latest["rows"][p].get("hidden")
            and row.get("hidden_media") == latest["rows"][p].get("hidden_media")
            for p, row in data["rows"].items()
        ),
        "archive changed during audit, retry after writes stop",
    )
    items = report["findings"]
    suggestions = [dict(item, advice=advice(item)) for item in items]
    repairs = dict(schema=1, audit_id=report["audit_id"], executable=False, suggestions=suggestions)
    out.mkdir(parents=True, mode=0o700, exist_ok=True)
    write(out / "repairs.json", repairs)
    write_text(out / "review.txt", _summary(report, suggestions))
    write(out / "report.json", report)
    return report


def command(settings, *, as_of, deep):
    if as_of is not None:
        require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", as_of), "expected YYYY-MM-DD")
        as_of = date.fromisoformat(as_of)
    report = run(settings, as_of=as_of, deep=deep)
    return {k: v for k, v in report.items() if k not in ("findings", "checks")} | {
        "review": "audit/review.txt",
    }
