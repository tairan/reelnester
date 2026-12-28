"""Compare abrupt child exits and resumptions with an uninterrupted MKV export."""

import argparse
import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import cli, remux_media, remux_store
from reelnester.io import read, write
from reelnester.tree import digest, require
from tests.arrivals_acceptance import snapshot
from tests.batch_acceptance import _cli
from tests.benchmark import ROOT
from tests.remux_acceptance import prepare

_EXIT = 87
_EXPORTS = (
    ("partial", "verified"),
    ("encoded",),
    ("verified",),
    ("link",),
    ("linked",),
    ("unlink",),
    ("published",),
)
_WITHDRAWALS = ("withdrawing", "removed")


def _crash(point, *args):
    save, mux = remux_store._save, remux_media.mux

    def record(job, phase, **fields):
        # Distinguish the filesystem mutation from the following durable receipt.
        if {"linked": "link", "published": "unlink", "rolled_back": "removed"}.get(phase) == point:
            os._exit(_EXIT)
        receipt = save(job, phase, **fields)
        if phase == point:
            os._exit(_EXIT)
        return receipt

    def encode(a, b, tracks, fd, proof):
        if point == "partial":
            os.write(fd, b"interrupted")
            os._exit(_EXIT)
        mux(a, b, tracks, fd, proof)
        if point == "encoded":
            os._exit(_EXIT)

    with patch.object(remux_store, "_save", record), patch.object(remux_media, "mux", encode):
        cli.main(list(args))


def _interrupt(point, args, folder):
    child = "import sys; from tests.remux_recovery import _crash; _crash(*sys.argv[1:])"
    proc = subprocess.run(
        [sys.executable, "-B", "-c", child, point, "remux", "--config", *args],
        cwd=ROOT,
        capture_output=True,
        timeout=90,
    )
    require(proc.returncode == _EXIT, f"did not reach {point}")
    record = read(folder / "receipt.json")["record"]
    output = folder / "output.mkv"
    present = output.exists()
    require(
        present == (point in {"link", "linked", "unlink", "published", "withdrawing"}),
        "wrong visibility",
    )
    if present:
        require(snapshot(folder)["output.mkv"].digest == record["sha256"], "partial file published")
    return dict(point=point, phase=record["phase"], visible=present)


def evaluate(base: Path):
    sample = prepare(base)
    config, state, root = sample["config"], sample["state"], sample["root"]
    before = snapshot(root)
    _cli(config, "all")
    _cli(config, "preflight")
    authorization = (state / "preflight.json").read_bytes()
    baseline = None
    results = []
    scenarios = [(), *_EXPORTS, *((p,) for p in _WITHDRAWALS)]
    for points in scenarios:
        proposal = _cli(config, "remux", "--donor", sample["donor"], "--track", "2", "--track", "3")
        output, receipt = state / proposal["output"], state / proposal["receipt"]
        key = proposal["fingerprint"]
        events = []
        for action in ("--confirm", "--rollback"):
            args = (config, action, key)
            for point in points:
                if (point in _WITHDRAWALS) == (action == "--rollback"):
                    events.append(_interrupt(point, args, output.parent))
                    require(snapshot(root) == before, "source changed during interruption")
            result = _cli(config, "remux", action, key)
            record = read(receipt)["record"]
            if action == "--confirm":
                require(result["phase"] == "published" and record["media"]["decoded"], "not verified")
                require(snapshot(output.parent)["output.mkv"].digest == record["sha256"], "wrong bytes")
                require(output.stat().st_nlink == 1, "unexpected output links")
                proof = digest(record["media"])
                if not points:
                    baseline = proof
                require(proof == baseline, "changed streams, timestamps, flags or chapters")
            else:
                require(
                    result["phase"] == "rolled_back" and not os.path.lexists(output), "not withdrawn"
                )
            require(not list(output.parent.glob("*.partial")), "leftover staged data")
            require(snapshot(root) == before, "source changed")
            require(authorization == (state / "preflight.json").read_bytes(), "authorization changed")
        results.append(dict(events=events, verified=True, rolled_back=True))
    return dict(
        sample="remux-recovery-1",
        platform=platform.system(),
        python=platform.python_version(),
        ffmpeg=subprocess.check_output(["ffmpeg", "-version"], text=True).split()[2],
        media_evidence=baseline,
        scenarios=results,
        M3=[0, len(results) * 2],
        M6=[len(results) - 1, len(scenarios) - 1],
        M7=[len(results), len(scenarios)],
    )


def main():
    app = argparse.ArgumentParser(description=__doc__)
    app.add_argument("--out", type=Path, required=True)
    args = app.parse_args()
    args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    with TemporaryDirectory(dir=args.out) as tmp:
        result = evaluate(Path(tmp))
    write(args.out / "recovery.json", result)
    print(json.dumps({k: v for k, v in result.items() if k != "scenarios"}))


if __name__ == "__main__":
    main()
