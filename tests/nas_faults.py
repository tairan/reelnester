"""Deterministic SSH fault points for the disposable NAS acceptance fixture only."""

import inspect
import json
import re
import select
import signal
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

from reelnester import execution, worker
from reelnester.io import read
from reelnester.tree import require

# The first file cursor is durable. Hold the actual worker lock across a
# second connection and the loss of the original client, before any reply.
_PAUSE = """
import select
record = _event
def _event(db, run, pos, state, label=None):
    global _event
    record(db, run, pos, state, label)
    if state == "running" and label:
        _event = record
        gate = Path(db.execute("PRAGMA database_list").fetchone()[2]).with_name(run + ".fifo")
        os.mkfifo(gate, 0o600)
        fd = os.open(gate, os.O_RDWR | os.O_NONBLOCK)
        print(json.dumps(run), flush=True)
        if not select.select([fd], [], [], 60)[0] or os.read(fd, 1) != b"+":
            os._exit(84)
        os.close(fd)
"""

_CONTEND = """
import errno
try:
    execute(root, journal.parent, "resume", run_id=rid)
except BlockingIOError as error:
    print(json.dumps(error.errno in (errno.EAGAIN, errno.EWOULDBLOCK)))
else:
    print("false")
"""

# A dropped SSH connection need not terminate its worker. Unblock a survivor
# and wait for the same lock to be released, also handling a dead reader.
_RELEASE = """
import fcntl
gate = journal.with_name(rid + ".fifo")
fd = os.open(gate, os.O_RDWR | os.O_NONBLOCK)
os.write(fd, b"+")
os.close(fd)
with journal.with_name("lock").open("rb") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    gate.unlink()
"""

# 81: isolated only. 82: published by reconciliation. 83: reverse published.
_EXIT = """
publish = _publish
def _publish(root, m, tree, stage, label, dst, expected):
    _require(_stat(stage, label, m) == expected, "missing staging link")
    src, target = sorted(m["moves"].items())[int(label[1:]) - len(m["dirs"])]
    if fault == 83:
        src, target = target, src
    _require(dst == target and not (root / src).exists(), "wrong operation")
    if fault != 81:
        publish(root, m, tree, stage, label, dst, expected)
    print(json.dumps([src, dst]), flush=True)
    os._exit(fault)
"""


def _fault(settings, action, code, *, transport=subprocess.run, **args):
    """Use the production prechecks, request, ssh argv and pending receipt."""
    require(settings.host, "SSH fixture required")
    source = inspect.getsource(worker).encode()
    hook = _PAUSE if code < 0 else f"\nfault = {code}\n" + _EXIT
    reply = None

    def send(command, *, input, **options):
        nonlocal reply
        require(input.startswith(source), "unexpected worker source")
        script = source + hook.encode() + input[len(source) :]
        reply = transport(command, input=script, **options)
        return reply

    with patch.object(execution, "subprocess", SimpleNamespace(run=send)):
        try:
            execution.run(action, settings, **args)
        except ValueError:
            require(reply is not None and reply.returncode == code, "fault not observed")
        else:
            raise ValueError("unexpected success before recovery")
    pending = read(settings.state / "execution.json")
    require(
        not pending["ok"] and pending["action"] == action and pending["state"] == "pending",
        "unverified pending operation",
    )
    return json.loads(reply.stdout)


def _checkpoint(nas, settings, fingerprint, pos, state, faults, code, run_id=None):
    status = execution.run("status", settings)
    run = status["run_id"]
    require(
        run
        and (run_id is None or run == run_id)
        and status["fingerprint"] == fingerprint
        and [status["position"], status["state"]] == nas.events(run)[-1] == [pos, state],
        "unexpected journal checkpoint",
    )
    faults.append(dict(position=status["position"], state=status["state"], exit=code))
    return run


def disconnected(nas, settings, proof, faults):
    """Kill only the live SSH client, never a remote PID or process group."""
    run = None

    def disconnect(command, *, input, **options):
        nonlocal run
        with subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as client:
            try:
                client.stdin.write(input)
                client.stdin.close()
                require(select.select([client.stdout], [], [], 45)[0], "worker did not pause")
                line = client.stdout.readline()
                marker = json.loads(line)
                require(re.fullmatch("[a-f0-9]{32}", marker), "missing batch marker")
                run = marker
                require(
                    nas.remote(inspect.getsource(worker) + _CONTEND, rid=run) is True,
                    "second session did not encounter the worker lock",
                )
                require(client.poll() is None, "client exited before disconnect")
            finally:
                client.kill()
                client.wait(timeout=10)
        return subprocess.CompletedProcess(command, client.returncode, line)

    try:
        _fault(
            settings, "apply", -signal.SIGKILL, transport=disconnect, fingerprint=proof["fingerprint"]
        )
        _checkpoint(
            nas,
            settings,
            proof["fingerprint"],
            proof["directories"] + 1,
            "running",
            faults,
            -signal.SIGKILL,
            run,
        )
    finally:
        if run:
            nas.remote(_RELEASE, rid=run)
    return execution.run("resume", settings, run_id=run)


def interrupted(nas, settings, proof, faults):
    """Hard-exit while isolated, then again during recovery before cursor commit."""
    before = nas.snapshot()
    src, dst = _fault(settings, "apply", 81, fingerprint=proof["fingerprint"])
    pos = proof["directories"]
    run = _checkpoint(nas, settings, proof["fingerprint"], pos, "forward", faults, 81)
    isolated = nas.snapshot()
    require(
        src in before and dst not in before and src not in isolated and dst not in isolated,
        "expected an isolated source",
    )
    require(_fault(settings, "resume", 82, run_id=run) == [src, dst], "wrong move on recovery")
    _checkpoint(nas, settings, proof["fingerprint"], pos, "forward", faults, 82, run)
    published = nas.snapshot()
    require(src not in published and published[dst][:5] == before[src][:5], "missing recovered link")
    return execution.run("resume", settings, run_id=run)


def undo_interrupted(nas, settings, run_id, faults):
    """Crash after the first inverse move but before decrementing its cursor."""
    status = execution.run("status", settings, run_id=run_id)
    require(status["state"] == "applied", "expected a completed run")
    before = nas.snapshot()
    src, dst = _fault(settings, "rollback", 83, run_id=run_id)
    _checkpoint(
        nas, settings, status["fingerprint"], status["operations"], "reverse", faults, 83, run_id
    )
    after = nas.snapshot()
    require(
        dst not in before and src not in after and before[src][:5] == after[dst][:5],
        "missing inverse move",
    )
    return execution.run("rollback", settings, run_id=run_id)
