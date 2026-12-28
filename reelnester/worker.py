"""Standalone POSIX worker sent over SSH. Keep compatible with Python 3.8.

Only ordinary files can move. A durable intent precedes every change and
recovery compares the complete tree before finishing or undoing an intent.
"""

import hashlib
import json
import os
import re
import sqlite3
import stat
import unicodedata
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

_APP_ID = int.from_bytes(b"RNS2", "big")
_FINAL = {"applied", "rolled_back"}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _fingerprint(manifest):
    return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()


def _key(path):
    return unicodedata.normalize("NFC", str(path)).casefold()


def _identity(st, device):
    _require(st.st_dev == device, "nested filesystem or changed device")
    if stat.S_ISDIR(st.st_mode):
        return ["dir", st.st_ino]
    _require(stat.S_ISREG(st.st_mode), "symlink or special file in inventory")
    return ["file", st.st_ino, st.st_size, st.st_mtime_ns]


def _inventory(root, manifest):
    device = manifest["device"]
    _require(root.resolve(strict=True) == root, "unsafe media root")
    _require(_identity(root.lstat(), device) == ["dir", manifest["root_inode"]], "wrong media root")
    rows = {}

    def visit(folder, prefix):
        with os.scandir(folder) as children:
            for item in children:
                path = prefix + item.name
                row = _identity(item.stat(follow_symlinks=False), device)
                rows[path] = row
                if row[0] == "dir":
                    visit(item.path, path + "/")

    visit(root, "")
    return rows


def _mutable(path, *, new=False, directory=False):
    parts = path.split("/")
    _require(
        all(p and not p.startswith(".") and p.casefold() not in {"@eadir", "#recycle"} for p in parts),
        "unsafe or protected path",
    )
    _require(parts[0].casefold() not in {"books", "x-art"}, "protected library")
    if parts[0].casefold() == "_review":
        allowed = {"Duplicates"} if new else set()
        _require(
            parts[0] == "_Review"
            and (directory or len(parts) > 2)
            and (
                len(parts) == 1
                or parts[1] in allowed
                or re.fullmatch(r"NeedsIdentification(-\d+)?", parts[1])
            ),
            "protected review path",
        )
    if new:
        _require(
            "\\" not in path
            and all(32 <= ord(c) != 127 for c in path)
            and all(len(p.encode("utf-8")) <= 255 for p in parts),
            "invalid new name",
        )


def _disc_dirs(rows, dirs, moves, copies):
    """Only an exact subtree copy can justify creating an otherwise empty directory."""
    _require(isinstance(copies, dict), "invalid disc directory map")
    if not copies:
        return set()
    created = set(dirs)
    roots = {}
    for src, dst in copies.items():
        _require(
            src in rows and rows[src][0] == "dir" and isinstance(dst, str) and dst in created,
            "unknown disc directory",
        )
        _mutable(src, directory=True)
        parts = dst.split("/", 2)
        _require(len(parts) == 3 and parts[0] == "Movies", "invalid disc destination")
        target = "/".join(parts[:2])
        relative = parts[2]
        prefix = src[: -len(relative)]
        _require(
            target in created
            and src.endswith(relative)
            and (not prefix or prefix.endswith("/"))
            and roots.setdefault(target, prefix) == prefix,
            "inconsistent disc root",
        )
        if "/" in relative:
            _require(copies.get(src.rpartition("/")[0]) == dst.rpartition("/")[0], "missing disc parent")

    confirmed = set()
    for src, dst in moves.items():
        parts = dst.split("/", 2)
        target = "/".join(parts[:2])
        if target in roots:
            _require(len(parts) == 3 and src == roots[target] + parts[2], "unrelated disc member")
            if "/" in parts[2]:
                _require(src.rpartition("/")[0] in copies, "missing disc directory")
            if src.lower().endswith(".iso") or {"bdmv", "video_ts"}.intersection(
                parts[2].casefold().split("/")[:-1]
            ):
                confirmed.add(target)
    _require(confirmed == roots.keys(), "missing disc media")
    for src, row in rows.items():
        parent, _, name = src.rpartition("/")
        if parent in copies:
            paths = copies if row[0] == "dir" else moves
            _require(paths.get(src) == copies[parent] + "/" + name, "incomplete disc subtree")
    return set(copies.values())


def _compile(root, manifest):
    """Reserve the entire source tree, including all outgoing files."""
    _require(
        isinstance(manifest, dict) and type(manifest.get("schema")) is int and manifest["schema"] == 1,
        "invalid manifest",
    )
    _require(manifest.get("root") == str(root), "wrong manifest root")
    for key in ("plan_id", "scan_id"):
        _require(
            isinstance(manifest.get(key), str) and re.fullmatch("[0-9a-f]{64}", manifest[key]),
            "invalid " + key,
        )
    for key in ("device", "root_inode"):
        _require(type(manifest.get(key)) is int, "invalid " + key)
    rows, dirs, moves = (manifest.get(k) for k in ("rows", "dirs", "moves"))
    _require(
        isinstance(rows, dict) and isinstance(dirs, list) and isinstance(moves, dict), "invalid map"
    )
    folders = {""}
    occupied = set()
    for p, row in rows.items():
        _require(
            isinstance(p, str) and all(part not in {"", ".", ".."} for part in p.split("/")),
            "unsafe source",
        )
        _require(
            isinstance(row, list)
            and row
            and ((row[0] == "dir" and len(row) == 2) or (row[0] == "file" and len(row) == 4))
            and all(type(n) is int for n in row[1:]),
            "invalid file identity",
        )
        if row[0] == "dir":
            folders.add(p)
        occupied.add(_key(p))
    _require(len(occupied) == len(rows), "ambiguous source names")
    needed = set()

    def reserve(p, directory):
        _require(isinstance(p, str), "invalid destination")
        _mutable(p, new=True, directory=directory)
        _require(_key(p) not in occupied, "occupied destination " + p)
        occupied.add(_key(p))
        parent = p.rpartition("/")[0]
        _require(parent in folders, "missing or unordered parent " + p)
        if parent and parent not in rows:
            needed.add(parent)

    for path in dirs:
        reserve(path, True)
        folders.add(path)
    for src, dst in moves.items():
        _require(src in rows and rows[src][0] == "file", "unknown source or directory move")
        _mutable(src)
        reserve(dst, False)
        _require(Path(src).suffix.casefold() == Path(dst).suffix.casefold(), "extension changed")
    needed.update(_disc_dirs(rows, dirs, moves, manifest.get("disc_dirs", {})))
    _require(needed == set(dirs), "unused directory")
    return [("", d) for d in dirs] + sorted(moves.items())


def _compare(actual, expected):
    if actual != expected:
        diff = sorted(p for p in actual.keys() | expected.keys() if actual.get(p) != expected.get(p))
        raise ValueError("inventory changed: " + repr(diff[:3]))


def _preflight(root, m):
    ops = _compile(root, m)
    _compare(_inventory(root, m), m["rows"])
    if ops:
        _require(
            root.parent.stat().st_dev == m["device"] and os.access(root.parent, os.W_OK | os.X_OK),
            "a writable same-volume staging parent is required",
        )
    for parent in {p.rpartition("/")[0] for op in ops for p in op if p}:
        if not parent or parent in m["rows"]:
            _require(os.access(root / parent, os.W_OK | os.X_OK), "not writable " + parent)
    return dict(fingerprint=_fingerprint(m), files=len(m["moves"]), directories=len(m["dirs"]))


@contextmanager
def _parent(root, m, tree, path):
    folder, _, name = path.rpartition("/")
    parent = root / folder
    _require(parent.resolve(strict=True) == parent, "unsafe ancestor")
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        expected = tree[folder] if folder else ["dir", m["root_inode"]]
        _require(_identity(os.fstat(fd), m["device"]) == expected, "directory replaced")
        yield fd, name
    finally:
        os.close(fd)


def _stat(parent, name, m):
    return _identity(os.stat(name, dir_fd=parent, follow_symlinks=False), m["device"])


def _sync_parent(path):
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _stage(db, m, status):
    path = Path(status["staging"])
    if status["stage_inode"] is None:
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            raise ValueError("unverified staging directory: " + str(path)) from None
        _sync_parent(path)
        status["stage_inode"] = path.lstat().st_ino
        with db:
            db.execute(
                "UPDATE runs SET stage_inode=? WHERE run=?", (status["stage_inode"], status["run_id"])
            )
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        _require(
            _identity(st, m["device"]) == ["dir", status["stage_inode"]]
            and st.st_uid == os.geteuid()
            and stat.S_IMODE(st.st_mode) == 0o700,
            "staging directory identity or permissions changed",
        )
        yield fd
    finally:
        os.close(fd)


def _contents(fd, m):
    # A reused directory stream can omit newly linked names on Btrfs. Reopen
    # the pinned directory itself, never its potentially replaced pathname.
    view = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
    try:
        return {name: _stat(view, name, m) for name in os.listdir(view)}
    finally:
        os.close(view)


def _prepare_links(root, db, m, status, tree, ops, stage, undo):
    """Exercise hard-link support on every actual file before changing any public name."""
    reverse = status["state"] == "checking_reverse"
    expected = {"p" + str(i): m["rows"][src] for i, (src, _) in enumerate(ops) if src}
    existing = _contents(stage, m)
    _require(all(expected.get(k) == v for k, v in existing.items()), "unexpected private contents")
    if not undo or reverse:
        for label, item in expected.items():
            if label in existing:
                continue
            src, dst = ops[int(label[1:])]
            with _parent(root, m, tree, dst if reverse else src) as (fd, name):
                os.link(name, label, src_dir_fd=fd, dst_dir_fd=stage, follow_symlinks=False)
                _require(_stat(stage, label, m) == item, "changed input while verifying hard links")
    else:
        # A cancelled precheck never needs hard-link support to be rolled back.
        expected = existing
    os.fsync(stage)
    _compare(_contents(stage, m), expected)
    _compare(_inventory(root, m), tree)
    run = status["run_id"]
    with db:
        db.executemany("INSERT INTO copies VALUES(?,?)", ((run, label) for label in expected))
        db.execute(
            "INSERT INTO events(run,pos,state) VALUES(?,?,?)",
            (run, status["position"], "undoing" if undo else "running"),
        )


def _publish(root, m, tree, stage, label, dst, expected):
    """Create a public name exclusively, retaining the private link through commit."""
    _require(_stat(stage, label, m) == expected, "staged file replaced")
    with _parent(root, m, tree, dst) as (fd, name):
        os.link(label, name, src_dir_fd=stage, dst_dir_fd=fd, follow_symlinks=False)
        os.fsync(fd)
        _require(_stat(fd, name, m) == expected, "link verification failed")


def _move(root, m, tree, src, dst, stage, label):
    # POSIX unlink cannot require a particular inode. Isolate the source in
    # this run's private directory first, then verify what was actually moved.
    with _parent(root, m, tree, src) as (fd, name):
        _require(_stat(fd, name, m) == tree[src], "source replaced " + src)
        try:
            os.stat(label, dir_fd=stage, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise ValueError("occupied private name " + label)
        os.rename(name, label, src_dir_fd=fd, dst_dir_fd=stage)
        os.fsync(stage)
        os.fsync(fd)
    _publish(root, m, tree, stage, label, dst, tree[src])


def _directory(root, m, tree, src, dst):
    with _parent(root, m, tree, src or dst) as (fd, name):
        if src:
            _require(_stat(fd, name, m) == tree[src], "created directory replaced")
            os.rmdir(name, dir_fd=fd)
            result = None
        else:
            os.mkdir(name, dir_fd=fd)
            result = _stat(fd, name, m)
            _require(result[0] == "dir", "invalid new directory")
        os.fsync(fd)
        return result


def _event(db, run, pos, state, label=None):
    with db:
        if label:
            db.execute("INSERT INTO copies VALUES(?,?)", (run, label))
        db.execute("INSERT INTO events(run,pos,state) VALUES(?,?,?)", (run, pos, state))


def _load(db, run):
    row = db.execute(
        "SELECT r.run,r.fingerprint,r.manifest,e.pos,e.state,r.stage_inode,r.cleaned "
        "FROM runs r JOIN events e ON r.run=e.run "
        "WHERE (? IS NULL OR r.run=?) ORDER BY e.rowid DESC LIMIT 1",
        (run, run),
    ).fetchone()
    if not row:
        _require(run is None, "unknown run")
        return None, dict(state="empty", run_id=None, position=0, operations=0, created={})
    run, fingerprint, data, pos, state, inode, cleaned = row
    _require(re.fullmatch("[a-f0-9]{32}", run), "invalid run ID")
    m = json.loads(data)
    _require(_fingerprint(m) == fingerprint, "damaged execution manifest")
    created = dict(db.execute("SELECT path,inode FROM created WHERE run=?", (run,)))
    return m, dict(
        state=state,
        run_id=run,
        plan_id=m["plan_id"],
        scan_id=m["scan_id"],
        device=m["device"],
        fingerprint=fingerprint,
        position=pos,
        operations=len(m["dirs"]) + len(m["moves"]),
        created=created,
        stage_inode=inode,
        staging=None if cleaned == 1 else str(Path(m["root"]).parent / (".reelnester-" + run)),
        cleanup_pending=state in _FINAL and cleaned != 1,
        cleanup_started=cleaned == 2,
    )


def _simulate(tree, src, dst, created):
    if src:
        item = tree.pop(src)
        if dst:
            tree[dst] = item
    else:
        _require(dst in created, "unverified directory after interruption: " + dst)
        tree[dst] = ["dir", created[dst]]


def _copies(db, m, ops, run):
    """Identify only files proven to have passed the operation cursor."""
    copies = {}
    for (label,) in db.execute("SELECT label FROM copies WHERE run=?", (run,)):
        _require(re.fullmatch("[pfr][0-9]+", label), "invalid staging record")
        n = int(label[1:])
        _require(len(m["dirs"]) <= n < len(ops), "invalid staging index")
        copies[label] = m["rows"][ops[n][0]]
    return copies


def _reconcile(root, db, m, status, tree, actual, ops, stage, copies, undo):
    """Recognize the BEFORE, ISOLATED and PUBLISHED trees of one pending operation."""
    pos, state, run = status["position"], status["state"], status["run_id"]
    staged = _contents(stage, m)
    if state not in ("forward", "reverse", "returning"):
        _compare(staged, copies)
        _compare(actual, tree)
        return pos
    reverse = state == "reverse"
    index = pos - 1 if reverse else pos
    _require(0 <= index < len(ops), "invalid pending cursor")
    src, dst = ops[index]
    if reverse:
        src, dst = dst, src
    label = ("r" if reverse else "f") + str(index)
    if src and dst and label in staged:
        copies[label] = tree[src]
        _compare(staged, copies)
        isolated = tree.copy()
        isolated.pop(src)
        if state == "returning" or (undo and not reverse and actual == isolated):
            # The forward source was isolated but no public target was made.
            if actual == isolated:
                _event(db, run, pos, "returning")
                _publish(root, m, tree, stage, label, src, tree[src])
            else:
                _compare(actual, tree)
            _event(db, run, pos, "undoing", label)
            return pos
        if actual == isolated:
            _publish(root, m, tree, stage, label, dst, tree[src])
        else:
            _compare(actual, {**isolated, dst: tree[src]})
    else:
        _compare(staged, copies)
        if actual == tree:
            _require(undo or dst not in status["created"], "recorded directory is missing: " + dst)
            return pos
        _require(not (src and dst), "missing private link for pending file")
        label = None
        completed = tree.copy()
        _simulate(completed, src, dst, status["created"])
        _compare(actual, completed)
    _simulate(tree, src, dst, status["created"])
    pos += -1 if reverse else 1
    _event(db, run, pos, "undoing" if undo else "running", label)
    return pos


def _cleanup(root, db, m, status, ops, tree):
    """Only a verified terminal run can remove its private copies."""
    run = status["run_id"]
    path = Path(status["staging"])
    _compare(_inventory(root, m), tree)
    _require(
        status["cleanup_started"] or os.path.lexists(path), "missing private directory before cleanup"
    )
    if os.path.lexists(path):
        _require(status["stage_inode"] is not None, "unverified staging directory")
        with _stage(db, m, status) as stage:
            copies = _copies(db, m, ops, run)
            staged = _contents(stage, m)
            _require(all(copies.get(k) == v for k, v in staged.items()), "unexpected private contents")
            if not status["cleanup_started"]:
                _compare(staged, copies)
                # 2 means cleanup is in progress. Missing links are acceptable
                # only after the complete private inventory has been verified.
                with db:
                    db.execute("UPDATE runs SET cleaned=2 WHERE run=?", (run,))
            for label, expected in staged.items():
                src, dst = ops[int(label[1:])]
                final = dst if status["state"] == "applied" else src
                with _parent(root, m, tree, final) as file:
                    _require(_stat(*file, m) == expected, "public file changed during cleanup")
                    _require(_stat(stage, label, m) == expected, "private file changed during cleanup")
                    os.unlink(label, dir_fd=stage)
            os.fsync(stage)
            _require(path.lstat().st_ino == status["stage_inode"], "staging directory replaced")
            path.rmdir()
            _sync_parent(path)
    _compare(_inventory(root, m), tree)
    with db:
        db.execute("UPDATE runs SET cleaned=1 WHERE run=?", (run,))


def _advance(root, db, m, status, undo):
    ops = _compile(root, m)
    run, pos, state = status["run_id"], status["position"], status["state"]
    created = status["created"]
    _require(0 <= pos <= len(ops), "damaged execution cursor")
    _require(
        undo or state not in ("reverse", "returning", "undoing", "checking_reverse", "rolled_back"),
        "rollback already started",
    )
    tree = m["rows"].copy()
    for src, dst in ops[:pos]:
        _simulate(tree, src, dst, created)
    actual = _inventory(root, m)
    if state in _FINAL:
        _require(pos == (len(ops) if state == "applied" else 0), "invalid terminal cursor")
        _compare(actual, tree)
        if status["cleanup_pending"]:
            _cleanup(root, db, m, status, ops, tree)
        if not undo or state == "rolled_back":
            return _load(db, run)[1]
        with db:
            db.execute("UPDATE runs SET cleaned=0,stage_inode=NULL WHERE run=?", (run,))
            db.execute("DELETE FROM copies WHERE run=?", (run,))
            db.execute("INSERT INTO events(run,pos,state) VALUES(?,?,'checking_reverse')", (run, pos))
        status = _load(db, run)[1]
    if not ops:
        _compare(actual, tree)
        with db:
            db.execute("UPDATE runs SET cleaned=1 WHERE run=?", (run,))
        _event(db, run, 0, "rolled_back" if undo else "applied")
        return _load(db, run)[1]
    with _stage(db, m, status) as stage:
        if status["state"] in ("ready", "checking_reverse"):
            _compare(actual, tree)
            _prepare_links(root, db, m, status, tree, ops, stage, undo)
        copies = _copies(db, m, ops, run)
        pos = _reconcile(root, db, m, status, tree, actual, ops, stage, copies, undo)
        goal = 0 if undo else len(ops)
        while pos != goal:
            index = pos - 1 if undo else pos
            src, dst = ops[index]
            if undo:
                src, dst = dst, src
            _event(db, run, pos, "reverse" if undo else "forward")
            label = None
            if src and dst:
                label = ("r" if undo else "f") + str(index)
                _move(root, m, tree, src, dst, stage, label)
                copies[label] = tree[src]
            else:
                row = _directory(root, m, tree, src, dst)
                if dst:
                    with db:
                        db.execute("INSERT INTO created VALUES(?,?,?)", (run, dst, row[1]))
                    created[dst] = row[1]
            _simulate(tree, src, dst, created)
            pos += -1 if undo else 1
            _event(db, run, pos, "undoing" if undo else "running", label)
        _compare(_inventory(root, m), tree)
        _compare(_contents(stage, m), copies)
        _event(db, run, pos, "rolled_back" if undo else "applied")
    _cleanup(root, db, m, _load(db, run)[1], ops, tree)
    return _load(db, run)[1]


def _check_state(root, state):
    root_key, state_key = Path(_key(root)), Path(_key(state))
    _require(
        root_key != state_key
        and root_key not in state_key.parents
        and state_key not in root_key.parents,
        "keep the execution journal separate from the media root",
    )
    db_path = state / "runs.sqlite"
    for name in ("lock", "runs.sqlite", "runs.sqlite-journal", "runs.sqlite-wal", "runs.sqlite-shm"):
        path = state / name
        if path.is_symlink() or path.exists():
            st = path.lstat()
            _require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, "unsafe journal file")
            _require(not name.startswith("runs.sqlite-") or db_path.exists(), "orphaned SQLite file")
    if db_path.exists():
        # Do not even open a legacy SQLite database for writing or WAL recovery.
        with db_path.open("rb") as f:
            header = f.read(72)
        _require(
            header.startswith(b"SQLite format 3\0") and int.from_bytes(header[68:72], "big") == _APP_ID,
            "unrelated or damaged execution journal",
        )
    return db_path


def _initialize(db):
    db.executescript(
        """
        BEGIN IMMEDIATE;
        PRAGMA application_id = %d;
        CREATE TABLE runs(run TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, manifest TEXT NOT NULL,
            stage_inode INTEGER, cleaned INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE copies(run TEXT NOT NULL REFERENCES runs, label TEXT NOT NULL, PRIMARY KEY(run,label));
        CREATE TABLE events(run TEXT NOT NULL REFERENCES runs, pos INTEGER NOT NULL,
            state TEXT NOT NULL, ts TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE created(run TEXT NOT NULL REFERENCES runs, path TEXT NOT NULL,
            inode INTEGER NOT NULL, PRIMARY KEY(run,path));
        COMMIT;
        """
        % _APP_ID
    )


def _status(root, path, run_id):
    if not path.exists():
        _require(run_id is None, "unknown run")
        return dict(state="empty", run_id=None, position=0, operations=0, created={})
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        # Bind the cursor and directory identities to one journal snapshot.
        db.execute("BEGIN")
        manifest, status = _load(db, run_id)
        _require(not manifest or manifest["root"] == str(root), "wrong journal root")
        return status


def execute(root, state, action, *, manifest=None, fingerprint=None, run_id=None):
    """Inspect or advance a single manifest. Never overwrite a destination."""
    import fcntl

    root, state = Path(root).absolute(), Path(state).expanduser().absolute()
    _require(action in {"preflight", "apply", "status", "resume", "rollback"}, "invalid action")
    _require(not state.is_symlink(), "unsafe journal directory")
    state = state.resolve()
    journal = _check_state(root, state)
    if action == "status":
        return _status(root, journal, run_id)
    if action == "preflight":
        status = _status(root, journal, None)
        _require(
            status["state"] in _FINAL | {"empty"} and not status.get("cleanup_pending"), "unfinished run"
        )
        return _preflight(root, manifest)
    _require(root.resolve(strict=True) == root, "unsafe media root")
    if action == "apply":
        _require(fingerprint and fingerprint == _fingerprint(manifest), "preflight fingerprint changed")
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
    else:
        _require(run_id and journal.exists(), "run ID and existing journal required")
    fd = os.open(state / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        journal = _check_state(root, state)
        new = not journal.exists()
        if action == "apply":
            _require(_preflight(root, manifest)["fingerprint"] == fingerprint, "manifest changed")
        if new:
            _require(action == "apply", "missing journal")
            os.close(os.open(journal, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
        with closing(sqlite3.connect(str(journal))) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA foreign_keys=ON")
            if new:
                _initialize(db)
            previous, status = _load(db, None)
            if previous:
                _require(previous["root"] == str(root), "wrong journal root")
            if action == "apply":
                _require(
                    status["state"] in _FINAL | {"empty"} and not status.get("cleanup_pending"),
                    "unfinished run",
                )
                run_id = uuid.uuid4().hex
                with db:
                    db.execute(
                        "INSERT INTO runs(run,fingerprint,manifest) VALUES(?,?,?)",
                        (run_id, fingerprint, json.dumps(manifest)),
                    )
                    db.execute("INSERT INTO events(run,pos,state) VALUES(?,0,'ready')", (run_id,))
                previous, status = _load(db, None)
            _require(status["run_id"] == run_id, "not the latest run")
            return _advance(root, db, previous, status, action == "rollback")
