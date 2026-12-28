"""Read-only local or SSH inventory backed by content-addressed SQLite snapshots.

No execution journal is needed. An explicit baseline scan or a verified legacy
archive enables change detection. Capturing a scan never promotes a baseline.
"""

import hashlib
import inspect
import json
import re
import sqlite3
import subprocess
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .signals import VIDEO
from .tree import digest, norm, require, simulate


@dataclass(frozen=True)
class Source:
    """A local directory, or an absolute POSIX directory on an SSH host.

    For a legacy archive, journal is the read-only execution SQLite file on
    the same host as root. Only a leading ~/ is expanded remotely.
    """

    root: str
    host: str = ""
    journal: str = ""

    def __post_init__(self):
        require(bool(self.root), "source root is required")
        if self.host:
            require(
                bool(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_@.%:+-]*", self.host)), "invalid SSH host"
            )
            root = PurePosixPath(self.root)
            require(root.is_absolute() and ".." not in root.parts, "SSH root must be an absolute path")
            if self.journal:
                require(str(self.journal).startswith(("/", "~/")), "invalid remote journal path")
        else:
            root = Path(self.root).expanduser()
            require(not root.is_symlink(), "source root cannot be a symbolic link")
            root = root.resolve()
        object.__setattr__(self, "root", str(root))
        object.__setattr__(self, "journal", str(self.journal) if self.journal else "")


def _metadata(data, *, audit=False):
    """Read fields on the NFO's root, never actors or other nested IDs."""
    from xml.etree import ElementTree

    try:
        node = ElementTree.fromstring(data)
    except (ValueError, LookupError, ElementTree.ParseError):
        return {"error": "invalid_xml"}
    if node.tag not in ("movie", "tvshow", "season", "episodedetails"):
        return {"error": "unsupported_nfo"}
    result = {"type": node.tag}
    if audit and node.tag == "season":
        # Retain every direct season claim only for audit. Persisted scans and
        # historical verification must retain the original metadata shape.
        for key in ("title", "originaltitle", "showtitle", "season", "seasonnumber"):
            fields = {(n.text or "").strip()[:512] for n in node.findall(key)}
            if key not in ("season", "seasonnumber"):
                fields.discard("")
            if fields:
                result.setdefault("claims", {})[key] = sorted(fields)
    for key in ("title", "originaltitle", "showtitle", "year", "season", "episode", "runtime"):
        if node.tag == "episodedetails" and key in ("season", "episode"):
            values = {(text or "").strip() for text in (child.text for child in node.findall(key))}
            values.discard("")
            if not values:
                continue
            # E03 and 3 agree. Ranges, multiple conflicting tags and invalid
            # numbers must not be reduced to the first episode.
            digits = {v[1:] if v[0].lower() == key[0] else v for v in values}
            if all(d.isascii() and d.isdigit() and len(d) < 10 for d in digits):
                numbers = {int(d) for d in digits}
                if len(numbers) == 1:
                    result[key] = numbers.pop()
                    continue
            result.setdefault("conflicts", {})[key] = sorted(values)
            continue
        value = (node.findtext(key) or "").strip()
        if value:
            result[key] = (
                int(value)
                if key in ("year", "season", "episode", "runtime")
                and value.isascii()
                and value.isdigit()
                and len(value) < 10
                else value[:512]
            )
    for provider in ("tmdb", "imdb", "tvdb"):
        values = {
            v.strip()
            for v in [t.text for t in node.findall(provider + "id")]
            + [t.text for t in node.findall("uniqueid") if (t.get("type") or "").lower() == provider]
            if v and v.strip()
        }
        if len(values) > 1:
            result.setdefault("conflicts", {})[provider] = sorted(values)
        elif values:
            value = values.pop()
            if provider == "imdb":
                result[provider] = value
            elif value.isascii() and value.isdigit() and len(value) < 13 and int(value):
                result[provider] = int(value)
    video = node.find("fileinfo/streamdetails/video")
    if video is not None:
        result["stream"] = {
            k: video.findtext(k)
            for k in ("codec", "width", "height", "durationinseconds", "aspect")
            if video.findtext(k)
        }
    return result


def _read_journal(journal):
    import json
    import sqlite3
    from contextlib import closing

    # immutable guarantees SQLite never creates WAL/SHM sidecars. Do not
    # consume an older checkpoint if there are pending WAL frames.
    wal = journal.with_name(journal.name + "-wal")
    if wal.exists() and wal.stat().st_size:
        raise ValueError("execution journal has uncheckpointed changes")
    with closing(sqlite3.connect(journal.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        run, pos, state = db.execute(
            "SELECT run,pos,state FROM events ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        if state != "applied":
            raise ValueError("latest run is not applied")
        fingerprint, raw = db.execute("SELECT fingerprint,data FROM runs WHERE run=?", (run,)).fetchone()
        created = dict(db.execute("SELECT path,inode FROM reservations WHERE run=?", (run,)))
    return {
        "run": run,
        "pos": pos,
        "fingerprint": fingerprint,
        "manifest": json.loads(raw),
        "reservations": created,
    }


def _native(root, journal=None, *, archive_roots=(), storage=False, tracked=()):
    import os
    import re
    import stat

    history = _read_journal(journal) if journal else {}
    base = root.stat()
    if root.resolve(strict=True) != root or not root.is_dir():
        raise ValueError("invalid root")
    rows = {}

    def visit(folder):
        with os.scandir(folder) as children:
            for f in children:
                path = os.path.relpath(f.path, root)
                if archive_roots:
                    if folder == root and f.name not in archive_roots:
                        continue
                    if (
                        storage
                        and os.path.dirname(path) == "_Review"
                        and not re.fullmatch(r"Duplicates|NeedsIdentification(?:-\d+)?", f.name)
                    ):
                        continue
                    if system(f.name):
                        continue
                    if f.name.startswith("."):
                        # Retain only coverage flags, never hidden names or contents.
                        containing = rows[os.path.dirname(path)]
                        containing["hidden"] = True
                        if (
                            f.is_dir(follow_symlinks=False)
                            or f.is_symlink()
                            or f.name.lower().endswith(tuple(VIDEO))
                        ):
                            containing["hidden_media"] = True
                        continue
                info = f.stat(follow_symlinks=False)
                if info.st_dev != base.st_dev:
                    raise ValueError("nested mount " + path)
                kind = (
                    "dir"
                    if stat.S_ISDIR(info.st_mode)
                    else "file"
                    if stat.S_ISREG(info.st_mode)
                    else "special"
                )
                row = {
                    "kind": kind,
                    "inode": info.st_ino,
                    "mtime": info.st_mtime_ns,
                    "size": info.st_size,
                }
                rows[path] = row
                if kind == "file" and path in tracked:
                    row["ctime"] = info.st_ctime_ns
                if storage and kind == "file":
                    row.update(
                        ctime=info.st_ctime_ns,
                        nlink=info.st_nlink,
                        blocks=getattr(info, "st_blocks", None),
                    )
                if kind == "dir":
                    visit(f.path)
                elif (
                    kind == "file"
                    and path.lower().endswith(".nfo")
                    and "@eadir" not in path.casefold().split("/")
                ):
                    if info.st_size > 1048576:
                        row["nfo"] = {"error": "too_large"}
                    else:
                        try:
                            with open(f.path, "rb") as nfo:
                                data = nfo.read(1048576)
                                if archive_roots and f.name.casefold() == "season.nfo":
                                    row["nfo"] = _metadata(data, audit=True)
                                else:
                                    row["nfo"] = _metadata(data)
                        except PermissionError:
                            if not archive_roots:
                                raise
                            row["nfo"] = {"error": "unreadable"}

    visit(root)
    if not rows and journal:
        raise ValueError("empty journal-backed inventory")
    return {
        "root": str(root),
        "root_inode": base.st_ino,
        "rows": rows,
        "device": base.st_dev,
        **history,
    }


def _remote(source, *, archive_roots=(), tracked=()):
    # Shell arguments are fixed. Roots and journal names travel as quoted
    # Python string literals over stdin, never inside an SSH shell command.
    code = "\n".join(
        [
            "from pathlib import Path",
            "import json",
            inspect.getsource(_metadata),
            inspect.getsource(_read_journal),
            inspect.getsource(system),
            f"VIDEO = {sorted(VIDEO)!r}",
            inspect.getsource(_native),
            f"journal = Path({source.journal!r}).expanduser() if {bool(source.journal)!r} else None",
            f"print(json.dumps(_native(Path({source.root!r}), journal, "
            f"archive_roots={archive_roots!r}, tracked=set({sorted(tracked)!r}))))",
        ]
    )
    result = subprocess.run(
        [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=12",
            "--",
            source.host,
            "python3 -B -",
        ],
        input=code.encode(),
        capture_output=True,
        check=False,
        timeout=240,
    )
    if result.returncode:
        # Do not forward SSH diagnostics that can contain private paths.
        raise RuntimeError(
            f"SSH inventory failed (exit {result.returncode}). Check access, paths and journal state."
        )
    return json.loads(result.stdout)


def _scan(source, *, archive_roots=(), storage=False, tracked=()):
    require(not storage or not source.host, "storage metrics need a local or mounted volume")
    if source.host:
        data = _remote(source, archive_roots=archive_roots, tracked=tracked)
    else:
        journal = Path(source.journal).expanduser().resolve() if source.journal else None
        data = _native(
            Path(source.root), journal, archive_roots=archive_roots, storage=storage, tracked=tracked
        )
    require(data["root"] == source.root, "wrong source root")
    if source.journal:
        m = data["manifest"]
        require(
            data["root"] == m["root"] and data["root_inode"] == m["root_inode"], "wrong journal root"
        )
        require(digest(m) == data["fingerprint"] and data["pos"] == len(m["ops"]), "unverified journal")
    else:
        # The connection alias and native device protect against conflating
        # two hosts/volumes with identical path text or reused inode numbers.
        data["fingerprint"] = digest([source.host, source.root, data["device"], data["root_inode"]])
    return data


def _baseline(directory, nas):
    """Replay the actual native rename sequence, retaining every original path."""
    directory = Path(directory)
    report = (directory / "verify.log").read_text()
    match = re.search(
        r"^RUN ([0-9a-f]+) status \((\d+), 'applied'\) fingerprint ([0-9a-f]+)$", report, re.MULTILINE
    )
    require(
        match
        and match.groups() == (nas["run"], str(nas["pos"]), nas["fingerprint"])
        and "PASS all original inodes, file sizes, mtimes and final paths" in report,
        "unverified baseline run",
    )
    raw = (directory / "plan.json").read_bytes()
    m = nas["manifest"]
    require(hashlib.sha256(raw).hexdigest() == m["plan"], "wrong baseline plan")
    plan = json.loads(raw)
    require(
        hashlib.sha256((directory / "index.json").read_bytes()).hexdigest() == plan["snapshot_sha256"],
        "wrong baseline index",
    )
    sources = {p: p for p in m["rows"]}
    for op in m["ops"]:
        simulate(sources, *op)
    baseline = {}
    for path, source in sources.items():
        if isinstance(source, str):
            baseline[path] = (source, m["rows"][source])
        else:
            baseline[path] = (None, ["dir", nas["reservations"][path]])
    # The SMB archive omits NAS metadata streams and may use NFD names.
    visible = {
        norm(src): norm(dst)
        for dst, (src, _) in baseline.items()
        if src and "@eaDir" not in src.split("/")
    }
    require(
        visible == {norm(k): norm(v["target"]) for k, v in plan["entries"].items()},
        "journal target mismatch",
    )
    require(
        set(plan["create_dirs"]) == {p for p, (src, _) in baseline.items() if src is None},
        "directory mismatch",
    )
    return baseline


def system(path):
    parts = path.split("/")
    return any(
        p.casefold() in {"@eadir", ".ds_store", ".spotlight-v100", ".trashes", "#recycle"}
        or p.startswith("._")
        for p in parts
    )


def identity(row):
    key = (row["kind"], row["inode"])
    return key if row["kind"] == "dir" else key + (row["size"], row["mtime"])


def _classify(rows, baseline):
    """Infer moves only for unique identities that disappeared at their old path."""
    old_count = Counter(tuple(v) for _, v in baseline.values())
    new_count = Counter(identity(r) for r in rows.values())
    missing = baseline.keys() - rows.keys()
    candidates = {tuple(baseline[p][1]): p for p in missing}
    result = {}
    for path, row in sorted(rows.items()):
        key = identity(row)
        before = None
        if path in baseline:
            before = path
            change = "unchanged" if tuple(baseline[path][1]) == key else "modified"
        elif key in candidates and old_count[key] == 1 and new_count[key] == 1:
            before = candidates[key]
            missing.remove(before)
            change = "moved"
        else:
            change = "new"
        if system(path):
            change = "system"
        entry = dict(
            row, change=change, baseline_path=before, previous=baseline[before][0] if before else None
        )
        nfo = row.get("nfo", {})
        if nfo.get("type") in ("movie", "tvshow") and "tmdb" in nfo:
            entry.update(type=nfo["type"], tmdb=nfo["tmdb"])
        result[path] = entry
    return result, sorted(missing)


def save(db, snapshot, *, postflight=False):
    """Reserve timestamp zero for audited baselines until a normal scan selects that snapshot."""
    # A savepoint works both standalone and inside the caller's transaction.
    db.execute("SAVEPOINT inventory_scan")
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS scan_runs(
            scan_id TEXT PRIMARY KEY, captured_ns INTEGER NOT NULL, root TEXT, root_inode INTEGER,
            baseline_run TEXT, baseline_fingerprint TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS scan_entries(
            scan_id TEXT REFERENCES scan_runs, path TEXT, kind TEXT, inode INTEGER, size INTEGER,
            mtime INTEGER, change TEXT, baseline_path TEXT, previous TEXT, nfo TEXT,
            PRIMARY KEY(scan_id,path)) WITHOUT ROWID""")
        db.execute("""CREATE TABLE IF NOT EXISTS scan_missing(
            scan_id TEXT REFERENCES scan_runs, path TEXT, PRIMARY KEY(scan_id,path)) WITHOUT ROWID""")
        db.execute("""CREATE TABLE IF NOT EXISTS scan_archives(
            scan_id TEXT PRIMARY KEY REFERENCES scan_runs, plan_sha256 TEXT NOT NULL)""")
        sid = snapshot["scan_id"]
        if db.execute("SELECT 1 FROM scan_runs WHERE scan_id=?", (sid,)).fetchone():
            load(db, sid)
            if not postflight:
                db.execute("UPDATE scan_runs SET captured_ns=? WHERE scan_id=?", (time.time_ns(), sid))
        else:
            db.execute(
                "INSERT INTO scan_runs VALUES(?,?,?,?,?,?)",
                (
                    sid,
                    0 if postflight else time.time_ns(),
                    snapshot["root"],
                    snapshot["root_inode"],
                    snapshot["baseline_run"],
                    snapshot["baseline_fingerprint"],
                ),
            )
            if "archive_sha256" in snapshot:
                db.execute("INSERT INTO scan_archives VALUES(?,?)", (sid, snapshot["archive_sha256"]))
            db.executemany(
                "INSERT INTO scan_entries VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    (
                        sid,
                        p,
                        r["kind"],
                        r["inode"],
                        r["size"],
                        r["mtime"],
                        r["change"],
                        r["baseline_path"],
                        r["previous"],
                        json.dumps(r["nfo"]) if "nfo" in r else None,
                    )
                    for p, r in snapshot["rows"].items()
                ),
            )
            db.executemany(
                "INSERT INTO scan_missing VALUES(?,?)", ((sid, p) for p in snapshot["missing"])
            )
    except BaseException:
        db.execute("ROLLBACK TO inventory_scan")
        raise
    finally:
        db.execute("RELEASE inventory_scan")


def observe(
    db: sqlite3.Connection,
    source: Source,
    baseline_dir: Path | None = None,
    *,
    baseline_scan: str | None = None,
    pending=(),
):
    """Read an inventory and compare only against the explicitly supplied baseline.

    Use baseline_scan=<scan_id> for a previously reviewed snapshot, or supply
    both source.journal and baseline_dir for a verified legacy operation.
    """
    require(
        bool(source.journal) == (baseline_dir is not None),
        "journal and archive must be provided together",
    )
    require(baseline_scan is None or not source.journal, "select one baseline type")
    if not source.host:
        for _, _, path in db.execute("PRAGMA database_list"):
            require(
                not path or not Path(path).resolve().is_relative_to(source.root),
                "keep catalog outside media root",
            )
    data = _scan(source)
    if baseline_dir is not None:
        baseline = _baseline(baseline_dir, data)
    elif baseline_scan is not None:
        old = load(db, baseline_scan)
        require(
            (old["root"], old["root_inode"], old["baseline_fingerprint"])
            == (data["root"], data["root_inode"], data["fingerprint"]),
            "baseline source mismatch",
        )
        baseline = {p: (p, identity(row)) for p, row in old["rows"].items()}
    else:
        baseline = {}
    rows, missing = _classify(data["rows"], baseline)
    # In-place holds (e.g. a disc tree) still need review on the next run.
    for path in pending:
        if path in rows and rows[path]["change"] == "unchanged":
            rows[path]["change"] = "pending"
    snapshot = {
        "root": data["root"],
        "root_inode": data["root_inode"],
        "rows": rows,
        "missing": missing,
        "baseline_run": data["run"] if source.journal else (baseline_scan or ""),
        "baseline_fingerprint": data["fingerprint"],
    }
    if baseline_dir is not None:
        snapshot["archive_sha256"] = data["manifest"]["plan"]
    snapshot["scan_id"] = digest(snapshot)
    return snapshot


def capture(db, source, baseline_dir=None, *, baseline_scan=None, pending=()):
    """Save an ordinary scan for later evidence acquisition."""
    snapshot = observe(db, source, baseline_dir, baseline_scan=baseline_scan, pending=pending)
    save(db, snapshot)
    return snapshot


def load(db: sqlite3.Connection, scan_id=None):
    """Load and validate one local snapshot without network access."""
    require(
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scan_runs'").fetchone(),
        "no saved scan",
    )
    if scan_id is None:
        latest = db.execute(
            "SELECT scan_id FROM scan_runs WHERE captured_ns > 0 ORDER BY captured_ns DESC LIMIT 1"
        ).fetchone()
        if latest:
            scan_id = latest[0]
    info = db.execute(
        "SELECT root,root_inode,baseline_run,baseline_fingerprint FROM scan_runs WHERE scan_id=?",
        (scan_id,),
    ).fetchone()
    require(info is not None, "unknown scan")
    rows = {}
    for _, p, kind, inode, size, mtime, change, base, previous, nfo in db.execute(
        "SELECT * FROM scan_entries WHERE scan_id=? ORDER BY path", (scan_id,)
    ):
        row = {
            "kind": kind,
            "inode": inode,
            "size": size,
            "mtime": mtime,
            "change": change,
            "baseline_path": base,
            "previous": previous,
        }
        if nfo is not None:
            meta = row["nfo"] = json.loads(nfo)
            if meta.get("type") in ("movie", "tvshow") and "tmdb" in meta:
                row.update(type=meta["type"], tmdb=meta["tmdb"])
        rows[p] = row
    missing = [
        s[0]
        for s in db.execute("SELECT path FROM scan_missing WHERE scan_id=? ORDER BY path", (scan_id,))
    ]
    snapshot = {
        "root": info[0],
        "root_inode": info[1],
        "baseline_run": info[2],
        "baseline_fingerprint": info[3],
        "rows": rows,
        "missing": missing,
    }
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='scan_archives'").fetchone():
        record = db.execute(
            "SELECT plan_sha256 FROM scan_archives WHERE scan_id=?", (scan_id,)
        ).fetchone()
        if record:
            snapshot["archive_sha256"] = record[0]
    require(digest(snapshot) == scan_id, "damaged inventory")
    return dict(snapshot, scan_id=scan_id)


def verify(snapshot, source: Source, *, ctimes=None):
    """Compare live identities. A None timestamp requests the initial observation."""
    data = _scan(source, tracked=ctimes) if ctimes else _scan(source)
    require(
        (data["root"], data["root_inode"], data["fingerprint"])
        == (snapshot["root"], snapshot["root_inode"], snapshot["baseline_fingerprint"]),
        "baseline changed",
    )
    if source.journal:
        require(data["run"] == snapshot["baseline_run"], "journal run changed")
    old = snapshot["rows"]
    new = data["rows"]
    same = old.keys() & new.keys()
    changed = {
        p for p in same if identity(old[p]) != identity(new[p]) or old[p].get("nfo") != new[p].get("nfo")
    }
    if ctimes:
        observed = {p: new[p].get("ctime") for p in ctimes if p in same}
        changed.update(p for p, t in observed.items() if t is None or ctimes[p] not in (None, t))
    changes = {"added": new.keys() - old.keys(), "missing": old.keys() - new.keys(), "changed": changed}
    output = {k: sorted(p for p in v if not system(p)) for k, v in changes.items()}
    output["system"] = {k: sorted(p for p in v if system(p)) for k, v in changes.items()}
    output["directory_metadata"] = sorted(
        p
        for p in same - changed
        if old[p]["kind"] == "dir"
        and (old[p]["mtime"], old[p]["size"]) != (new[p]["mtime"], new[p]["size"])
    )
    output["device"] = data["device"]
    if ctimes:
        output["ctime"] = observed
    output["ok"] = not any(changes.values())
    return output


def verified_archive(snapshot, directory):
    """Bind catalog identities to the exact plan verified against the scan journal."""
    expected = snapshot.get("archive_sha256")
    require(bool(expected) == bool(directory), "archive differs from selected scan")
    if not expected:
        return None
    raw = (Path(directory) / "plan.json").read_bytes()
    require(hashlib.sha256(raw).hexdigest() == expected, "archive changed after scan")
    return json.loads(raw)
