"""A disposable, transactional local index. Never a media execution baseline."""

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from . import index_walk, inventory
from .signals import VIDEO
from .tree import digest, path_key, require, reserved_path

_APP = int.from_bytes(b"RNI1", "big")
_VIDEO = tuple(sorted(VIDEO | {".vob"}))  # Include the DVD payloads handled as disc groups.
_CACHE_VERSION = 1  # Increase when the normal inventory NFO parser changes.
_ZERO = {"new": 0, "modified": 0, "moved": 0, "missing": 0}
_INSERT = "INSERT INTO {} VALUES(?,?,?,?,?,?,?,?,?,?)"


def _open(settings, *, existing):
    require(not settings.host, "index needs a local directory or mounted volume")
    require(settings.root, "media root is required for indexing")
    # Save the spelling from the config. A disconnected mount can make even
    # resolving a path or checking an optional alias file fail or block.
    declared = Path(settings.root).expanduser().absolute()
    folder = settings.state / "index"
    if existing:
        library = Path(path_key(os.path.abspath(declared)))
        state = Path(path_key(os.path.abspath(settings.state)))
        require(
            not state.is_relative_to(library) and not library.is_relative_to(state / "index"),
            "keep index outside media root",
        )
        require(not folder.is_symlink(), "unsafe index directory")
    else:
        settings.check()
    path = folder / "library.sqlite"
    for suffix in ("", "-journal", "-wal", "-shm"):
        name = path.with_name(path.name + suffix)
        require(
            not name.is_symlink()
            and (not name.exists() or (name.is_file() and name.stat().st_nlink == 1)),
            "unsafe index path",
        )
    if existing:
        require(path.is_file(), "no reconciled index")
    else:
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    return declared, sqlite3.connect(path, timeout=20)


def _initialize(db, *, existing):
    db.execute("PRAGMA temp_store=FILE")
    db.execute("PRAGMA cache_size=-8192")
    db.execute("BEGIN IMMEDIATE" if not existing else "BEGIN")
    app = db.execute("PRAGMA application_id").fetchone()[0]
    if app != _APP:
        require(
            not existing and app == 0 and not db.execute("SELECT 1 FROM sqlite_master").fetchone(),
            "unexpected index format",
        )
        db.execute(f"PRAGMA application_id={_APP}")
        db.execute("""CREATE TABLE head(root TEXT,source TEXT,tree_id TEXT,batch INTEGER,
            batch_tree TEXT,nodes INTEGER,files INTEGER,media INTEGER,parser INTEGER)""")
        # Keep native unsigned inode numbers losslessly on volumes with 64-bit IDs.
        db.execute("""CREATE TABLE nodes(path TEXT PRIMARY KEY,kind TEXT,inode TEXT,
            size INTEGER,mtime INTEGER,ctime INTEGER,system INTEGER,nfo TEXT,ident TEXT,leaf BLOB)""")
        db.execute("CREATE INDEX by_identity ON nodes(ident)")
        db.execute("""CREATE TABLE changes(seq INTEGER PRIMARY KEY,path TEXT,
            change TEXT,old_path TEXT)""")
    cursor = db.execute("SELECT * FROM head")
    row = cursor.fetchone()
    if row is not None:
        return dict(zip((c[0] for c in cursor.description), row, strict=True))


def _values(root, node, cache):
    nfo = None
    if cache:
        nfo = json.dumps(
            index_walk.read_nfo(root, node), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
    identity = inventory.identity(
        dict(kind=node.kind, inode=node.inode, size=node.size, mtime=node.mtime)
    )
    row = (
        node.path,
        node.kind,
        str(node.inode),
        node.size,
        node.mtime,
        node.ctime,
        int(node.system),
        nfo,
    )
    return (*row, ":".join(map(str, identity)), bytes.fromhex(digest(row)))


def _visit(db, root, origin, prior, rebuild):
    """Stat every node. The temporary visit set contains row numbers, not path strings."""
    if prior:
        db.execute("CREATE TEMP TABLE seen(id INTEGER PRIMARY KEY)")
        db.execute("CREATE TEMP TABLE staged AS SELECT * FROM nodes WHERE 0")
    insert = _INSERT.format("staged" if prior else "nodes")
    reuse = prior and not rebuild and prior["parser"] == _CACHE_VERSION
    hits = eligible = nodes = files = media = 0
    for node in index_walk.walk(root, origin):
        nodes += 1
        if node.kind == "file" and not node.system and not reserved_path(node.path):
            files += 1
            media += node.path.lower().endswith(_VIDEO)
        cache = index_walk.cacheable(node)
        eligible += cache
        if prior:
            saved = db.execute(
                "SELECT rowid,kind,inode,size,mtime,ctime FROM nodes WHERE path=?", (node.path,)
            ).fetchone()
            if saved:
                db.execute("INSERT INTO seen VALUES(?)", (saved[0],))
                if reuse and saved[1:] == (
                    node.kind,
                    str(node.inode),
                    node.size,
                    node.mtime,
                    node.ctime,
                ):
                    hits += cache
                    continue
        db.execute(insert, _values(root, node, cache))
    return nodes, files, media, {"eligible": eligible, "hits": hits}


def _replace(db):
    """Classify against both complete trees, including unchanged hard links."""
    db.execute("""CREATE TEMP TABLE events(path TEXT PRIMARY KEY,change TEXT,ident TEXT,old_path TEXT)
        WITHOUT ROWID""")
    db.execute("""INSERT INTO events
        SELECT path,'missing',ident,NULL FROM nodes WHERE rowid NOT IN (SELECT id FROM seen)""")
    missing = db.execute("SELECT changes()").fetchone()[0]
    if missing:
        db.execute("CREATE TEMP TABLE unique_old(ident TEXT PRIMARY KEY,path TEXT) WITHOUT ROWID")
        db.execute("""INSERT INTO unique_old SELECT e.ident,e.path FROM events e
            WHERE NOT EXISTS (SELECT 1 FROM nodes n WHERE n.ident=e.ident AND n.path!=e.path)""")
    db.execute("""INSERT INTO events
        SELECT s.path,CASE WHEN n.path IS NULL THEN 'new' ELSE 'modified' END,s.ident,NULL
        FROM staged s LEFT JOIN nodes n ON n.path=s.path
        WHERE n.path IS NULL OR n.ident!=s.ident OR n.nfo IS NOT s.nfo""")
    if missing:
        db.execute("DELETE FROM nodes WHERE path IN (SELECT path FROM events WHERE change='missing')")
    # A directory can keep its identity while its mtime and size change.
    db.execute("INSERT OR REPLACE INTO nodes SELECT * FROM staged")
    if missing:
        db.execute("""UPDATE events AS e SET change='moved',
            old_path=(SELECT path FROM unique_old u WHERE u.ident=e.ident)
            WHERE change='new' AND ident IN (SELECT ident FROM unique_old)
            AND NOT EXISTS (SELECT 1 FROM nodes n WHERE n.ident=e.ident AND n.path!=e.path)""")
        db.execute("DELETE FROM events WHERE path IN (SELECT old_path FROM events WHERE change='moved')")
    counts = dict(db.execute("SELECT change,count(*) FROM events GROUP BY change"))
    if counts:
        db.execute("DELETE FROM changes")
        db.execute("""INSERT INTO changes(path,change,old_path)
            SELECT path,change,old_path FROM events ORDER BY path""")
    return _ZERO | counts


def _reconcile(db, root, prior, *, declared, rebuild, confirm_empty):
    origin = index_walk.stamp(root)
    source = digest(["", str(root), *origin])
    require(
        not prior or prior["source"] == source, "index source changed, check mount and root identity"
    )
    index_walk.check_mounts(root)
    nodes, files, media, cache = _visit(db, root, origin, prior, rebuild)
    vanished = prior and any(
        prior[k] and not n for k, n in (("nodes", nodes), ("files", files), ("media", media))
    )
    if vanished:
        require(
            confirm_empty == prior["tree_id"],
            "index would lose all nodes, files or videos. Check the mount before --confirm-empty "
            + prior["tree_id"],
        )
    else:
        require(confirm_empty is None, "empty confirmation does not match this reconciliation")

    if prior:
        changes = _replace(db)
    else:
        changes = dict(_ZERO, new=nodes)
        db.execute("INSERT INTO changes(path,change) SELECT path,'new' FROM nodes ORDER BY path")
    # Fixed-size leaves are ordered by the exact relative path. A cold store needs no prior generation.
    tree = hashlib.sha256(source.encode())
    count = 0
    for (leaf,) in db.execute("SELECT leaf FROM nodes ORDER BY path"):
        tree.update(leaf)
        count += 1
    require(count == nodes, "incomplete index")
    tree_id = tree.hexdigest()
    changed = any(changes.values())
    batch = (prior["batch"] if prior else 0) + int(changed)
    batch_tree = tree_id if changed or not prior else prior["batch_tree"]
    if (
        not prior
        or prior["root"] != str(declared)
        or prior["tree_id"] != tree_id
        or prior["parser"] != _CACHE_VERSION
        or changed
    ):
        db.execute("DELETE FROM head")
        db.execute(
            "INSERT INTO head VALUES(?,?,?,?,?,?,?,?,?)",
            (str(declared), source, tree_id, batch, batch_tree, nodes, files, media, _CACHE_VERSION),
        )
    require(index_walk.stamp(root) == origin, "index mount changed before commit")
    index_walk.check_mounts(root)
    result = dict(
        ok=True,
        source=source,
        tree_id=tree_id,
        batch=batch,
        batch_tree=batch_tree,
        nodes=nodes,
        files=files,
        media=media,
        changes=changes,
        cache=cache,
    )
    if not nodes and not prior:
        result["warning"] = "empty initial source, verify the mount"
    return result


def _page(db, root, head, *, batch, after, limit):
    require(head and head["root"] == str(root), "no index for this source")
    require(
        batch is None or batch == head["batch"], "change batch replaced, restart from the current index"
    )
    after = 0 if after is None else after
    limit = 100 if limit is None else limit
    require(0 <= after < 2**63 and 1 <= limit <= 1000, "invalid change page range")
    require(not after or batch is not None, "specify --batch to continue a change list")
    rows = db.execute(
        "SELECT seq,path,change,old_path FROM changes WHERE seq>? ORDER BY seq LIMIT ?",
        (after, limit + 1),
    ).fetchall()
    return dict(
        ok=True,
        source=head["source"],
        tree_id=head["tree_id"],
        batch=head["batch"],
        batch_tree=head["batch_tree"],
        next_after=rows[limit - 1][0] if len(rows) > limit else None,
        items=[dict(seq=i, path=p, change=c, old_path=o) for i, p, c, o in rows[:limit]],
    )


def command(
    settings, *, rebuild=False, confirm_empty=None, changes=False, batch=None, after=None, limit=None
):
    require(
        not changes or (not rebuild and confirm_empty is None), "change lists cannot refresh the index"
    )
    require(changes or all(v is None for v in (batch, after, limit)), "paging needs --changes")
    try:
        declared, conn = _open(settings, existing=changes)
        with closing(conn) as db, db:
            prior = _initialize(db, existing=changes)
            if changes:
                return _page(db, declared, prior, batch=batch, after=after, limit=limit)
            return _reconcile(
                db,
                Path(settings.source.root),
                prior,
                declared=declared,
                rebuild=rebuild,
                confirm_empty=confirm_empty,
            )
    except OSError:
        raise ValueError(
            "index unavailable or changed, check the mount, permissions and state directory"
        ) from None
