"""Explicit, independently retryable notifications for verified local deliveries."""

import json
import re
import sqlite3
from contextlib import closing

from . import arrival_transfer, arrivals, server_protocol
from .io import check_database
from .signals import TYPES
from .tree import digest, require


def _receipt(db, bindings, job_id):
    require(db.execute("PRAGMA application_id").fetchone()[0] == arrivals._APP, "not an arrivals queue")
    require(
        db.execute("SELECT binding FROM control").fetchone() == (digest(bindings),),
        "arrivals source or destination has changed",
    )
    # A whole-library scan can see another group's partial copy even when our
    # own transfer has finished. Keep the arrivals lock through all requests.
    require(
        db.execute("SELECT 1 FROM jobs WHERE phase IS NOT 'done' LIMIT 1").fetchone() is None,
        "finish interrupted arrivals before a library scan",
    )
    row = db.execute("SELECT name,phase,body FROM jobs WHERE id=?", (job_id,)).fetchone()
    require(row, "unknown arrivals job")
    name, phase, body = row
    job = json.loads(body)
    require(
        isinstance(job, dict)
        and job.get("id") == job_id
        and job.get("group") == name
        and job.get("phase") == phase == "done"
        and all(job.get(k) == v for k, v in bindings.items()),
        "arrival receipt does not match job",
    )
    require(
        any(item["dst"].partition("/")[0] in TYPES for item in job["items"]),
        "no library files to refresh",
    )
    return job


def _history(db, job_id):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='refresh'").fetchone():
        return {}
    return {
        endpoint: (state, attempts)
        for endpoint, state, attempts in db.execute(
            "SELECT endpoint,state,attempts FROM refresh WHERE job=?", (job_id,)
        )
    }


def _record(db, job_id, endpoint, state, attempts):
    with db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS refresh(
               job TEXT, endpoint TEXT, state TEXT, attempts INTEGER, PRIMARY KEY(job,endpoint))"""
        )
        db.execute("INSERT OR REPLACE INTO refresh VALUES(?,?,?,?)", (job_id, endpoint, state, attempts))


def command(settings, policy, servers, job_id, *, send=False, retry=False, server=None):
    require(not (send and retry), "choose send or retry")
    require(re.fullmatch("[0-9a-f]{64}", job_id), "provide a full arrivals job ID")
    require(not settings.host, "refresh needs a local arrivals queue")
    settings.check()
    settings.outside(servers)
    targets = server_protocol.servers(servers)
    if server is not None:
        targets = [s for s in targets if s.name == server]
        require(targets, "unknown server name")
    options = arrivals._policy(policy, settings)
    folder = settings.state / "arrivals"
    path = folder / "queue.sqlite"
    check_database(path, "arrivals")
    require(path.is_file(), "missing arrivals queue")
    results = []
    with arrivals._exclusive(folder) as locked:
        require(locked, "arrivals queue busy")
        mode = "rw" if send or retry else "ro"
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=" + mode, uri=True)) as db:
            job = _receipt(db, arrivals._bindings(settings, options), job_id)
            history = _history(db, job_id)
            verified = False
            for target in targets:
                key = target.fingerprint
                state, count = history.get(key, ("pending", 0))
                attempt = (send and state == "pending") or (retry and state in ("failed", "unknown"))
                if attempt:
                    # Rehash once per invocation. Reopen and check identity and
                    # change times again between successive service requests.
                    arrival_transfer.verify(job, full=not verified)
                    verified = True
                    count += 1
                    # A crash after sending must never cause automatic redelivery.
                    _record(db, job_id, key, "unknown", count)
                    state = server_protocol.send(target)
                    _record(db, job_id, key, state, count)
                results.append(
                    dict(
                        name=target.name,
                        kind=target.kind,
                        scope=f"section/{target.section}" if target.section else "library",
                        state=state,
                        attempts=count,
                        attempted=attempt,
                    )
                )
            if not verified:
                arrival_transfer.verify(job, full=False)
    preview = not (send or retry)
    ok = preview or all(item["state"] == "accepted" for item in results)
    return dict(ok=ok, preview=preview, job_id=job_id, servers=results)
