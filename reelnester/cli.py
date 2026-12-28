"""Command-line entry point. Preview and execution are separate commands."""

import argparse
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from . import execution
from .config import configure, index_settings
from .demo import prepare
from .pipeline import run


def parser():
    app = argparse.ArgumentParser(
        prog="reelnester", description="Preview a media layout and apply a verified plan explicitly."
    )
    commands = app.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="build and verify a synthetic offline library").add_argument(
        "--state", required=True, type=Path, help="new or empty output directory"
    )
    for name, description in (
        ("audit", "audit archived files offline and preview manual repairs"),
        ("health", "compare local library health, space and upgrade candidates"),
        ("scan", "persist one read-only recursive inventory"),
        ("fetch", "freeze evidence for a saved inventory"),
        ("dry-run", "calculate an offline preview from frozen evidence"),
        ("verify", "check exported files and replay the preview offline"),
        ("all", "scan, collect, preview, replay, project and re-scan"),
    ):
        cmd = commands.add_parser(name, help=description, description=description)
        cmd.add_argument("--config", type=Path, help="TOML configuration file")
        cmd.add_argument("--state", help="local output folder outside the media tree")
        if name in ("scan", "fetch", "all", "verify", "audit", "health"):
            cmd.add_argument("--root", help="library root")
        if name in ("audit", "health"):
            cmd.add_argument("--as-of", metavar="YYYY-MM-DD", help="air date cutoff (default UTC today)")
            cmd.add_argument(
                "--deep",
                action="append",
                default=[],
                metavar="RELATIVE_VIDEO",
                help="also decode this exact archived video (repeat to select more)",
            )
        if name == "health":
            cmd.add_argument(
                "--hash-duplicates", action="store_true", help="hash equal-size video candidates in full"
            )
            cmd.add_argument(
                "--target-height",
                type=int,
                choices=(720, 1080, 2160),
                default=1080,
                help="minimum resolution tier for the upgrade list",
            )
            cmd.add_argument("--redact", action="store_true", help="also export aggregate-only JSON")
        if name in ("scan", "all", "audit", "health"):
            cmd.add_argument("--baseline-scan", help="explicit previous inventory ID")
        if name in ("fetch", "all"):
            cmd.add_argument("--orders", help="local JSON release orders by series and folder")
            cmd.add_argument(
                "--check-subtitles",
                default=None,
                action="store_true",
                help="check external subtitles against embedded text tracks and hold mismatches",
            )
            cmd.add_argument(
                "--compare-content",
                default=None,
                action="store_true",
                help="compare candidate files and sample local audio/video for review only",
            )
            cmd.add_argument(
                "--best-version",
                default=None,
                action="store_true",
                help="probe verified versions and preserve one primary per cut or episode",
            )
            cmd.add_argument(
                "--online", action="store_true", help="allow metadata lookups on cache miss"
            )
            cmd.add_argument(
                "--web", default=None, action="store_true", help="include TVmaze/Cinemeta title searches"
            )
            cmd.add_argument(
                "--probe",
                default=None,
                action="store_true",
                help="probe local media headers with ffprobe",
            )
        if name in ("fetch", "dry-run"):
            cmd.add_argument("--scan-id", help="select a specific saved inventory")
        if name == "dry-run":
            cmd.add_argument("--evidence-id", help="select a specific frozen evidence set")
        if name == "verify":
            cmd.add_argument("--live", action="store_true", help="also re-scan the configured source")
    for name, description in (
        ("preflight", "verify the live library and print an execution fingerprint"),
        ("apply", "move media for one verified fingerprint"),
        ("status", "inspect a library's execution journal"),
        ("resume", "continue an interrupted forward operation or audit its result"),
        ("rollback", "reverse the most recent operation or continue reversing it"),
    ):
        cmd = commands.add_parser(name, help=description, description=description)
        cmd.add_argument("--config", type=Path, required=True, help="TOML configuration file")
        if name == "apply":
            cmd.add_argument("--fingerprint", required=True, help="full fingerprint from preflight")
        if name in {"status", "resume", "rollback"}:
            cmd.add_argument("--run-id", required=name != "status", help="journal run ID")
    batch = commands.add_parser("batch-review", help="compare groups or replan explicit review choices")
    batch.add_argument("--config", required=True, type=Path)
    batch.add_argument("--decisions", type=Path, help="update the preview with exported group decisions")
    batch.add_argument("--allow-ssh", action="store_true", help="allow a read-only remote inventory")
    policy = commands.add_parser("policy", help="backtest or activate a policy on the current preview")
    policy.add_argument("--config", type=Path, required=True)
    strategy = policy.add_mutually_exclusive_group(required=True)
    strategy.add_argument("--rules", type=Path, help="versioned preferences and work scope in TOML")
    strategy.add_argument("--revert", metavar="PLAN_ID", help="restore the preview before activation")
    policy.add_argument("--history", action="append", default=[], metavar="PLAN_ID")
    policy.add_argument("--truth", type=Path, help="independent labels keyed by plan and source")
    policy.add_argument("--enable", metavar="FINGERPRINT", help="activate this exact successful trial")
    policy.add_argument(
        "--allow-ssh", action="store_true", help="allow read-only source checks over SSH"
    )
    feedback = commands.add_parser("feedback", help="test one scoped TV alias from manual corrections")
    feedback.add_argument("--config", required=True, type=Path)
    action = feedback.add_mutually_exclusive_group(required=True)
    action.add_argument("--example", metavar="SOURCE", help="one corrected relative source in the group")
    action.add_argument(
        "--revert", "--disable", metavar="PLAN_ID", help="disable and restore the previous preview"
    )
    feedback.add_argument("--truth", type=Path, help="independent holdout labels for this preview")
    feedback.add_argument(
        "--exclude",
        action="append",
        nargs=2,
        metavar=("SOURCE", "REASON"),
        help="keep this exact uncorrected source out of the rule (repeatable)",
    )
    feedback.add_argument("--enable", metavar="FINGERPRINT", help="approve this successful trial")
    feedback.add_argument(
        "--confirm",
        action="append",
        metavar="SOURCE",
        help="with --enable, individually confirm each promoted video missing an identity label",
    )
    feedback.add_argument("--allow-ssh", action="store_true", help="allow a read-only remote inventory")
    picture = commands.add_parser(
        "picture", help="compare aligned picture samples without changing a plan"
    )
    picture.add_argument("--config", required=True, type=Path)
    picture.add_argument(
        "--replay", metavar="ID", help="recheck a saved comparison without reading media"
    )
    idx = commands.add_parser("index", help="reconcile a local filesystem index without media changes")
    idx.add_argument("--config", type=Path, required=True)
    idx.add_argument("--rebuild", action="store_true", help="recompute every record and NFO")
    idx.add_argument("--confirm-empty", metavar="TREE_ID", help="confirm an intentional total removal")
    idx.add_argument(
        "--changes", action="store_true", help="read the last nonempty change batch offline"
    )
    idx.add_argument("--batch", type=int, help="require this change batch number")
    idx.add_argument("--after", type=int, help="continue after this sequence in --batch")
    idx.add_argument("--limit", type=int, help="page size, 1 to 1000")
    deliveries = commands.add_parser(
        "arrivals", help="preview stable incoming groups or run an enabled policy"
    )
    deliveries.add_argument("--config", required=True, type=Path, help="intake root and local state")
    deliveries.add_argument("--policy", required=True, type=Path, help="destination and transfer policy")
    deliveries.add_argument(
        "--online", action="store_true", help="allow metadata searches on cache miss"
    )
    action = deliveries.add_mutually_exclusive_group()
    action.add_argument("--run", action="store_true", help="apply and retry confirmed groups if enabled")
    action.add_argument("--pause", action="store_true", help="pause before the next group")
    action.add_argument("--resume", action="store_true", help="lift pause without starting work")
    action.add_argument("--status", action="store_true", help="list the local job journal")
    notify = commands.add_parser("refresh", help="preview or request scans for a verified arrival")
    notify.add_argument("--config", required=True, type=Path, help="intake root and local state")
    notify.add_argument("--policy", required=True, type=Path, help="arrivals policy")
    notify.add_argument("--servers", required=True, type=Path, help="private server configuration")
    notify.add_argument("--job-id", required=True, help="full completed arrivals job ID")
    notify.add_argument("--server", help="one configured server name (default all)")
    delivery = notify.add_mutually_exclusive_group()
    delivery.add_argument("--send", action="store_true", help="notify unattempted servers only")
    delivery.add_argument("--retry", action="store_true", help="retry failed or uncertain results")
    meta = commands.add_parser("metadata", help="preview or export missing NFO files and posters")
    meta.add_argument("--config", required=True, type=Path)
    meta.add_argument("--targets", required=True, type=Path, help="local JSON folder and ID mapping")
    source = meta.add_mutually_exclusive_group()
    source.add_argument("--online", action="store_true", help="allow TMDB on cache miss for preview")
    source.add_argument("--bundle", type=Path, help="read an offline metadata bundle")
    meta.add_argument("--fingerprint", help="export an exact preview outside the library, offline")
    clues = commands.add_parser("clues", help="inspect local title clues for selected review items")
    clues.add_argument("--config", required=True, type=Path)
    clue_action = clues.add_mutually_exclusive_group(required=True)
    clue_action.add_argument(
        "--targets", type=Path, help="local work catalog and explicit source choices"
    )
    clue_action.add_argument("--replay", metavar="ID", help="rebuild candidates from frozen evidence")
    clues.add_argument("--ocr-data", type=Path, help="directory of installed Tesseract traineddata")
    clues.add_argument("--ocr-lang", help="Tesseract language codes, e.g. chi_sim+eng")
    remix = commands.add_parser("remux", help="compare tracks or export a separately verified MKV")
    remix.add_argument("--config", required=True, type=Path)
    action = remix.add_mutually_exclusive_group(required=True)
    action.add_argument("--donor", help="relative path of the second MKV in a selected pair")
    remix.add_argument(
        "--track",
        type=int,
        action="append",
        dest="tracks",
        help="donor stream index to append (repeat in order, omit to list tracks)",
    )
    action.add_argument("--confirm", metavar="FINGERPRINT", help="export or resume this exact proposal")
    action.add_argument("--rollback", metavar="FINGERPRINT", help="withdraw only the verified export")
    copy = commands.add_parser("subtitle-copy", help="export one reviewed offset as a separate SRT")
    copy.add_argument("--config", type=Path, required=True)
    copy.add_argument("--plan-id", required=True, help="full verified preview ID")
    copy.add_argument("--path", required=True, help="exact relative path of the original SRT")
    contract = commands.add_parser(
        "contract", help="show stable interfaces or one JSON Schema", allow_abbrev=False
    )
    contract.add_argument("--schema", choices=("snapshot", "report", "request", "response", "result"))
    snapshot = commands.add_parser(
        "snapshot", help="read or migrate an inventory to private JSON", allow_abbrev=False
    )
    snapshot.add_argument("--input", type=Path, required=True, help="index.json or a portable snapshot")
    report = commands.add_parser(
        "report", help="export published decisions without live access", allow_abbrev=False
    )
    report.add_argument("--state", type=Path, required=True)
    plugin = commands.add_parser(
        "plugin", help="request or check offline proposals, never run plugin code", allow_abbrev=False
    )
    plugin.add_argument("role", choices=("metadata", "policy", "storage"))
    source = plugin.add_mutually_exclusive_group(required=True)
    source.add_argument("--state", type=Path, help="local preview directory")
    source.add_argument("--snapshot", type=Path, help="inventory for storage checks only")
    scope = plugin.add_mutually_exclusive_group(required=True)
    scope.add_argument("--source", action="append", help="selected relative file (repeatable)")
    scope.add_argument(
        "--work", action="append", help="selected movie/ID or tv/ID for policy (repeatable)"
    )
    plugin.add_argument(
        "--response", type=Path, action="append", help="check local plugin response (repeatable)"
    )
    return app


def main(argv=None):
    args = vars(parser().parse_args(argv))
    command = args.pop("command")
    wire = command in {"contract", "snapshot", "report", "plugin"}
    try:
        if command == "demo":
            result = run("all", prepare(args["state"]))
        elif wire:
            from . import interfaces

            result = interfaces.command(command, **args)
        elif command == "batch-review":
            from . import batch_review

            result = batch_review.command(configure(args.pop("config")), **args)
        elif command == "policy":
            from . import policy

            result = policy.command(configure(args.pop("config")), **args)
        elif command == "feedback":
            from . import feedback

            result = feedback.command(configure(args.pop("config")), **args)
        elif command == "picture":
            from . import picture

            path = args["config"]
            if args["replay"] is not None:
                result = picture.replay(index_settings(path, changes=True).state, args["replay"])
            else:
                result = picture.command(configure(path))
        elif command == "index":
            from . import index

            settings = index_settings(args.pop("config"), changes=args["changes"])
            result = index.command(settings, **args)
        elif command == "arrivals":
            from . import arrivals

            result = arrivals.command(configure(args.pop("config")), **args)
        elif command == "refresh":
            from . import refresh

            result = refresh.command(configure(args.pop("config")), **args)
        elif command == "metadata":
            from . import metadata

            result = metadata.command(configure(args.pop("config")), **args)
        elif command == "clues":
            from . import clues

            path = args.pop("config")
            settings = (
                index_settings(path, changes=True) if args["replay"] is not None else configure(path)
            )
            result = clues.command(settings, **args)
        elif command == "remux":
            from . import remux

            result = remux.command(configure(args.pop("config")), **args)
        elif command == "subtitle-copy":
            from .subtitles import export_copy

            result = export_copy(configure(args.pop("config")), **args)
        elif command == "health":
            from . import health

            options = {
                k: args.pop(k) for k in ("as_of", "deep", "hash_duplicates", "target_height", "redact")
            }
            result = health.command(configure(args.pop("config"), **args), **options)
        elif command == "audit":
            from . import audit

            options = {k: args.pop(k) for k in ("as_of", "deep")}
            result = audit.command(configure(args.pop("config"), **args), **options)
        elif command in execution.ACTIONS:
            result = execution.run(command, configure(args.pop("config")), **args)
        else:
            options = {k: args.pop(k) for k in ("online", "live", "scan_id", "evidence_id") if k in args}
            settings = configure(args.pop("config"), **args)
            result = run(command, settings, **options)
        text = json.dumps(result, ensure_ascii=False, indent=2)
        if wire and hasattr(sys.stdout, "buffer"):
            # The v1 wire format is UTF-8 even when the terminal uses a different codec.
            sys.stdout.buffer.write((text + "\n").encode("utf-8"))
        else:
            print(text)
    except (
        OSError,
        ValueError,
        sqlite3.Error,
        subprocess.SubprocessError,
        RuntimeError,
        KeyError,
    ) as exc:
        print(f"reelnester: {exc}", file=sys.stderr)
        return 2
    if not result.get("ok", True) or not result.get("verification", {}).get("ok", True):
        return 1
    return 0
