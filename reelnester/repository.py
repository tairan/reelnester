"""SQLite persistence for immutable acquisition and planning runs."""

import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from . import inventory
from .io import check_database
from .tree import digest, require

IDENTITY_POLICY = "episode-orders-1"


def check_schema(record, kind):
    require(
        isinstance(record, dict) and type(record.get("schema")) is int and record["schema"] == 1,
        f"unsupported {kind} schema",
    )


def check_evidence_version(bundle, *, persisted=True):
    # In-memory planning inputs may omit the envelope. Every saved acquisition has a schema.
    if persisted or "schema" in bundle:
        check_schema(bundle, "evidence")
    require(
        bundle.get("identity_policy", IDENTITY_POLICY) == IDENTITY_POLICY,
        "unknown identity policy, use the original version or regenerate preview",
    )


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


_SCHEMA = """
CREATE TABLE IF NOT EXISTS evidence_sets(
 evidence_id TEXT PRIMARY KEY, scan_id TEXT NOT NULL REFERENCES scan_runs,
 recorded_ns INTEGER NOT NULL, payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS by_scan ON evidence_sets(scan_id,recorded_ns);
CREATE TABLE IF NOT EXISTS provider_queries(
 evidence_id TEXT NOT NULL REFERENCES evidence_sets, request TEXT NOT NULL, cache_name TEXT,
 error TEXT, PRIMARY KEY(evidence_id,request)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS plan_runs(
 plan_id TEXT PRIMARY KEY, scan_id TEXT NOT NULL REFERENCES scan_runs,
 evidence_id TEXT NOT NULL REFERENCES evidence_sets, recorded_ns INTEGER NOT NULL, header TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions(
 plan_id TEXT NOT NULL REFERENCES plan_runs, source TEXT NOT NULL,
 target TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL, owner TEXT,
 kind TEXT, tmdb INTEGER, season INTEGER, episode INTEGER, version TEXT, payload TEXT NOT NULL,
 PRIMARY KEY(plan_id,source), UNIQUE(plan_id,target)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS by_work ON decisions(plan_id,kind,tmdb,season,episode);
CREATE TABLE IF NOT EXISTS applied_baselines(
 scan_id TEXT PRIMARY KEY REFERENCES scan_runs, plan_id TEXT NOT NULL REFERENCES plan_runs,
 run_id TEXT NOT NULL UNIQUE, active INTEGER NOT NULL);
"""


def _check_catalog_version(db):
    require(db.execute("PRAGMA user_version").fetchone()[0] == 0, "unsupported catalog version")


@contextmanager
def readonly_catalog(state: Path):
    """Read a settled native catalog without creating tables, journals or a new database."""
    path = state / "catalog.sqlite"
    check_database(path, "catalog")
    require(path.is_file(), "missing catalog, run scan first")
    for suffix in ("-journal", "-wal"):
        log = path.with_name(path.name + suffix)
        require(not log.exists() or not log.stat().st_size, "catalog busy")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        _check_catalog_version(db)
        yield db


@contextmanager
def catalog_db(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=20)) as db:
        _check_catalog_version(db)
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(_SCHEMA)
        yield db


def freeze(db, bundle):
    check_evidence_version(bundle)
    eid = digest(bundle)
    with db:
        result = db.execute(
            "INSERT INTO evidence_sets VALUES(?,?,?,?) ON CONFLICT(evidence_id) DO NOTHING",
            (eid, bundle["scan_id"], time.time_ns(), _json(bundle)),
        )
        if result.rowcount:
            db.executemany(
                "INSERT INTO provider_queries VALUES(?,?,?,?)",
                ((eid, _json(r["key"]), r["cache"], r["error"]) for r in bundle["queries"]),
            )
        else:
            db.execute(
                "UPDATE evidence_sets SET recorded_ns=? WHERE evidence_id=?", (time.time_ns(), eid)
            )
    return eid


def scan_for_evidence(db, evidence_id):
    record = db.execute(
        "SELECT scan_id FROM evidence_sets WHERE evidence_id=?", (evidence_id,)
    ).fetchone()
    require(record, "unknown evidence ID")
    return record[0]


def evidence(db, scan_id, evidence_id=None):
    sql = "SELECT evidence_id,payload FROM evidence_sets WHERE scan_id=?"
    args = [scan_id]
    if evidence_id:
        sql += " AND evidence_id=?"
        args.append(evidence_id)
    record = db.execute(sql + " ORDER BY recorded_ns DESC LIMIT 1", args).fetchone()
    require(record, "no evidence for this scan, run fetch first")
    eid, raw = record
    bundle = json.loads(raw)
    require(digest(bundle) == eid and bundle["scan_id"] == scan_id, "damaged evidence")
    check_evidence_version(bundle)
    stored = db.execute(
        "SELECT request,cache_name,error FROM provider_queries WHERE evidence_id=? ORDER BY request",
        (eid,),
    )
    expected = sorted((_json(r["key"]), r["cache"], r["error"]) for r in bundle["queries"])
    require(list(stored) == expected, "damaged query index")
    return eid, bundle


def _decisions(plan):
    for src, e in plan["entries"].items():
        m = e.get("media") or {}
        yield (
            plan["plan_id"],
            src,
            e["target"],
            e["status"],
            e["reason"],
            e.get("related"),
            m.get("kind"),
            m.get("id"),
            m.get("season"),
            m.get("episode"),
            m.get("version"),
            _json(e),
        )


def save_plan(db, plan):
    check_schema(plan, "plan")
    pid = plan["plan_id"]
    header = {k: v for k, v in plan.items() if k != "entries"}
    with db:
        result = db.execute(
            "INSERT INTO plan_runs VALUES(?,?,?,?,?) ON CONFLICT(plan_id) DO NOTHING",
            (pid, plan["scan_id"], plan["evidence_id"], time.time_ns(), _json(header)),
        )
        if result.rowcount:
            db.executemany("INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", _decisions(plan))
        require(load_plan(db, pid) == plan, "plan did not round-trip")


def load_plan(db, pid):
    record = db.execute(
        "SELECT header,scan_id,evidence_id FROM plan_runs WHERE plan_id=?", (pid,)
    ).fetchone()
    require(record, "unknown plan")
    plan = json.loads(record[0])
    check_schema(plan, "plan")
    plan["entries"] = {
        p: json.loads(v)
        for p, v in db.execute(
            "SELECT source,payload FROM decisions WHERE plan_id=? ORDER BY source", (pid,)
        )
    }
    require(
        plan["plan_id"] == pid and digest({k: v for k, v in plan.items() if k != "plan_id"}) == pid,
        "damaged plan",
    )
    require((plan["scan_id"], plan["evidence_id"]) == record[1:], "damaged plan references")
    rows = db.execute("SELECT * FROM decisions WHERE plan_id=? ORDER BY source", (pid,))
    require(
        all(r == expected for r, expected in zip(rows, _decisions(plan), strict=True)),
        "damaged decision index",
    )
    return plan


def record_baseline(db, snapshot, plan_id, run_id):
    """Bind a verified post-execution snapshot to the decisions that produced it."""
    with db:
        db.execute("BEGIN")
        inventory.save(db, snapshot, postflight=True)
        scan_id = snapshot["scan_id"]
        require(inventory.load(db, scan_id) == snapshot, "postflight snapshot did not round-trip")
        db.execute(
            "INSERT INTO applied_baselines VALUES(?,?,?,1) ON CONFLICT(scan_id) DO UPDATE SET "
            "plan_id=excluded.plan_id, run_id=excluded.run_id, active=1",
            (scan_id, plan_id, run_id),
        )


def retire_baseline(db, run_id):
    with db:
        db.execute("UPDATE applied_baselines SET active=0 WHERE run_id=?", (run_id,))


def verified_baseline(db, run_id):
    row = db.execute(
        "SELECT scan_id FROM applied_baselines WHERE run_id=? AND active=1", (run_id,)
    ).fetchone()
    return inventory.load(db, row[0]) if row else None


def baseline_plan(db, scan_id):
    row = db.execute(
        "SELECT plan_id, active FROM applied_baselines WHERE scan_id=?", (scan_id,)
    ).fetchone()
    require(not row or row[1], "this baseline was rolled back")
    return load_plan(db, row[0]) if row else None
