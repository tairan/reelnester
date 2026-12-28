"""One local intake pass. Only an enabled policy and --run may advance jobs."""

import fcntl
import json
import os
import sqlite3
import time
import tomllib
from collections import Counter
from contextlib import closing, contextmanager
from pathlib import Path

from . import arrival_groups, arrival_transfer, index_walk
from .io import check_database, read, write
from .planner import _conflicts
from .tree import digest, path_key, require

_APP = int.from_bytes(b"RNA1", "big")
_DEFAULTS = dict(enabled=False, strategy="auto", seeding=True, stable_seconds=60)


def _policy(path, settings):
    path = path.expanduser().resolve()
    with path.open("rb") as f:
        policy = _DEFAULTS | tomllib.load(f)
    name = policy.pop("target", None)
    require(isinstance(name, str) and name.strip(), "arrivals needs a target directory")
    require(policy.keys() - {"copy_read_gid"} == _DEFAULTS.keys(), "unknown arrivals policy key")
    arrival_transfer.check_group_read(policy)
    require(
        all(type(policy[k]) is bool for k in ("enabled", "seeding")),
        "enabled and seeding must be booleans",
    )
    window = policy["stable_seconds"]
    require(type(window) is int and window > 0, "stable_seconds must be a positive integer")
    strategy = policy["strategy"]
    require(strategy in ("auto", "copy", "hardlink", "move"), "unknown storage strategy")
    require(strategy != "move" or not policy["seeding"], "move requires seeding = false")
    target = path.parent / Path(name).expanduser()
    require(not target.is_symlink(), "target cannot be a symbolic link")
    target = target.resolve()
    intake = Path(path_key(settings.source.root))
    state = Path(path_key(str(settings.state.resolve())))
    require(not intake.is_relative_to(state), "keep intake outside arrivals state")
    left = Path(path_key(str(target)))
    for other in (settings.source.root, settings.state.resolve(), path):
        right = Path(path_key(str(other)))
        require(
            not left.is_relative_to(right) and not right.is_relative_to(left),
            "separate intake, target, state and policy",
        )
    return policy | {"target": str(target)}


def _bindings(settings, policy):
    root, target = Path(settings.source.root), Path(policy["target"])
    origin = list(index_walk.stamp(root))
    destination = list(index_walk.stamp(target))
    require(origin != destination, "intake and target refer to the same directory")
    return dict(root=str(root), target=str(target), origin=origin, destination=destination)


def _approval(settings, policy, sources):
    references = [read(p) if p else None for p in (settings.aliases, settings.orders)]
    corrections = read(settings.corrections) if settings.corrections else {}
    require(isinstance(corrections, dict), "corrections must be an object")
    references.append({p: corrections[p] for p in sources if p in corrections})
    inputs = [policy, settings.best_version, settings.probe, settings.web, references]
    if settings.naming:
        inputs.append(settings.naming)
    return digest(inputs)


def _initialize(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        app = db.execute("PRAGMA application_id").fetchone()[0]
        if app == _APP:
            return
        require(
            not app and not db.execute("SELECT 1 FROM sqlite_master").fetchone(),
            "unexpected arrivals database",
        )
        db.execute(f"PRAGMA application_id={_APP}")
        db.execute("CREATE TABLE control(binding TEXT, paused INTEGER)")
        db.execute("INSERT INTO control VALUES(NULL,0)")
        db.execute("CREATE TABLE seen(name TEXT PRIMARY KEY, observation TEXT, since_ns INTEGER)")
        db.execute("CREATE TABLE jobs(id TEXT PRIMARY KEY, name TEXT, phase TEXT, body TEXT)")


def _save(db, job):
    """Commit a transfer intent or receipt before allowing its caller to continue."""
    with db:
        db.execute(
            """INSERT INTO jobs VALUES(?,?,?,?) ON CONFLICT(id)
               DO UPDATE SET phase=excluded.phase, body=excluded.body""",
            (job["id"], job["group"], job["phase"], json.dumps(job, allow_nan=False)),
        )


@contextmanager
def _exclusive(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def _paused(db):
    return bool(db.execute("SELECT paused FROM control").fetchone()[0])


def _stable(db, groups, window):
    """A missed delivery, incomplete observation or changed set resets that group only."""
    now = time.time_ns()
    seen = {name: (obs, since) for name, obs, since in db.execute("SELECT * FROM seen")}
    complete = {name: g.observation for name, g in groups.items() if not g.state}
    ready = set()
    with db:
        for name in seen.keys() - complete.keys():
            db.execute("DELETE FROM seen WHERE name=?", (name,))
        for name, obs in complete.items():
            old, since = seen.get(name, (None, now))
            if old != obs or now < since:
                db.execute("INSERT OR REPLACE INTO seen VALUES(?,?,?)", (name, obs, now))
            elif now - since >= window * 10**9:
                ready.add(name)
    return ready


def _job(settings, policy, bindings, group, online):
    approval = _approval(settings, policy, group.files)
    proposal = arrival_groups.plan(settings, group, online=online)
    items = []
    for src, row in sorted(group.files.items()):
        entry = proposal["entries"][src]
        items.append(dict(src=src, dst=entry["target"], reason=entry["reason"], **row))
    job = dict(
        **bindings,
        id=digest(
            [bindings, group.name, group.ticket, group.observation, approval, proposal["plan_id"]]
        ),
        group=group.name,
        ticket=group.ticket,
        approval=approval,
        strategy=policy["strategy"],
        seeding=policy["seeding"],
        phase="ready",
        items=items,
        plan_id=proposal["plan_id"],
        evidence_id=proposal["evidence_id"],
        scan_id=proposal["scan_id"],
    )
    if "copy_read_gid" in policy:
        job["copy_read_gid"] = policy["copy_read_gid"]
    job["preferred"] = arrival_transfer.preflight(job)
    return job


def _check_group(group, job):
    require(group and group.ticket == job["ticket"], "delivery manifest changed")
    expected = {item["src"]: item for item in job["items"] if not item.get("removed")}
    # A crash after a recorded unlink intent can leave just that source absent.
    for path, item in list(expected.items()):
        if item.get("removing") and path not in group.files:
            del expected[path]
    require(
        expected.keys() == group.files.keys()
        and (not group.state or group.missing_only and len(expected) < len(job["items"])),
        "delivery membership changed",
    )
    for path, item in expected.items():
        require(
            all(group.files[path][k] == item[k] for k in ("inode", "size", "mtime")),
            "delivery member changed",
        )


def _result(name, status, reason="", job=None):
    result = dict(group=name, status=status, reason=reason)
    if job:
        result.update(
            id=job["id"],
            items=job["items"],
            phase=job["phase"],
            plan_id=job["plan_id"],
            preferred=job["preferred"],
            strategy=job["strategy"],
            retain_source=job["strategy"] != "move",
        )
        if "copy_read_gid" in job:
            result["copy_read_gid"] = job["copy_read_gid"]
    return result


def _conflicting(jobs):
    targets = {
        (job["group"], item["src"]): {"target": item["dst"]} for job in jobs for item in job["items"]
    }
    return {name for name, _ in _conflicts({}, targets)}


def _notify(folder, results):
    path = folder / "review.json"
    require(not path.is_symlink(), "unsafe arrivals report")
    prior = read(path)["items"] if path.is_file() else []
    current = [
        dict(group=r["group"], status=r["status"], reason=r["reason"], id=r.get("id"))
        for r in results
        if r["status"] in ("review", "failed")
    ]
    if not path.exists() or prior != current:
        write(path, {"items": current})
    return len({digest(item) for item in current} - {digest(item) for item in prior})


def _process(db, settings, policy, config, groups, stable, bindings, *, run, online):
    pending = {
        n: json.loads(body) for n, body in db.execute("SELECT name,body FROM jobs WHERE phase!='done'")
    }
    # Completed transfers are keyed by the original delivery, never by ctime.
    # A hard link updates ctime and a move can leave just the manifest.
    receipts = {
        (name, job["ticket"]): job
        for name, body in db.execute("SELECT name,body FROM jobs WHERE phase='done'")
        if name in groups and (job := json.loads(body))["ticket"] == groups[name].ticket
    }
    results = {}
    candidates = {}
    for name, group in sorted(groups.items()):
        if name in pending:
            continue
        prior = receipts.get((name, group.ticket))
        try:
            if prior:
                _check_group(group, prior)
                arrival_transfer.verify(prior, full=False)
                results[name] = _result(name, "completed", job=prior)
            elif group.state:
                results[name] = _result(name, group.state, group.reason)
            elif name not in stable:
                results[name] = _result(name, "waiting", "等待两次完整观测跨过稳定期")
            else:
                candidates[name] = _job(settings, policy, bindings, group, online)
        except ValueError as exc:
            results[name] = _result(name, "review", str(exc), prior)
        except OSError:
            results[name] = _result(name, "failed", "读取投递或目标失败，请恢复后重试", prior)

    # Reserve all current destinations before choosing any group. A journaled
    # operation owns its reservation even when a newer arrival also requests it.
    conflicts = _conflicting([*pending.values(), *candidates.values()])
    for name, job in (pending | candidates).items():
        new = name in candidates
        try:

            def check_approval():
                sources = (i["src"] for i in job["items"])
                require(
                    job["approval"] == _approval(settings, _policy(config, settings), sources),
                    "原任务的策略或识别依据已变化",
                )

            if new:
                require(name not in conflicts, "多个投递组的目标冲突，请核对版本")
            else:
                check_approval()
                _check_group(groups.get(name), job)
            if not run or _paused(db):
                results[name] = _result(name, "ready" if new else "pending", job=job)
                continue

            def check_ready():
                check_approval()
                current = arrival_groups.observe_group(Path(job["root"]), name)
                _check_group(current, job)
                if new and job["phase"] == "ready":
                    require(
                        current.observation == groups[name].observation,
                        "delivery changed before transfer",
                    )

            check_ready()
            if new:
                _save(db, job)
            arrival_transfer.advance(job, lambda value: _save(db, value), check_ready)
            results[name] = _result(name, "done", job=job)
        except ValueError as exc:
            results[name] = _result(name, "review", str(exc), job)
        except OSError:
            results[name] = _result(name, "failed", "本组传输失败，恢复存储后用原策略重试", job)
    return [results[k] for k in sorted(results)]


def command(settings, policy, *, run=False, pause=False, resume=False, status=False, online=False):
    require(sum((run, pause, resume, status)) <= 1, "choose one arrivals action")
    require(not online or not (pause or resume or status), "online applies to processing only")
    require(
        not (
            settings.host
            or settings.journal
            or settings.baseline_scan
            or settings.archive
            or settings.probe_root
            or settings.compare_content
            or settings.check_subtitles
        ),
        "arrivals needs a local intake without a baseline, probe mirror or comparison checks",
    )
    settings.check()
    options = _policy(policy, settings)
    require(not run or options["enabled"], "automatic transfers disabled in policy")
    folder = settings.state / "arrivals"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / "queue.sqlite"
    check_database(path, "arrivals")
    with closing(sqlite3.connect(path)) as db:
        _initialize(db)
        if pause or resume:
            with db:
                db.execute("UPDATE control SET paused=?", (int(pause),))
        result = dict(ok=True, paused=_paused(db), busy=False, groups=[], counts={}, new_reviews=0)
        if pause or resume or status:
            result["jobs"] = [
                dict(id=i, group=n, phase=p)
                for i, n, p in db.execute("SELECT id,name,phase FROM jobs ORDER BY rowid")
            ]
            return result
        with _exclusive(folder) as locked:
            if not locked:
                return result | {"busy": True}
            if _paused(db):
                return result | {"paused": True}
            bindings = _bindings(settings, options)
            with db:
                db.execute("UPDATE control SET binding=? WHERE binding IS NULL", (digest(bindings),))
                saved = db.execute("SELECT binding FROM control").fetchone()[0]
                require(saved == digest(bindings), "arrivals source or destination has changed")
            groups = arrival_groups.observe(Path(bindings["root"]))
            stable = _stable(db, groups, options["stable_seconds"])
            results = _process(
                db, settings, options, policy, groups, stable, bindings, run=run, online=online
            )
            counts = dict(Counter(r["status"] for r in results))
            return dict(
                ok="failed" not in counts,
                busy=False,
                paused=_paused(db),
                counts=counts,
                groups=results,
                new_reviews=_notify(folder, results),
            )
