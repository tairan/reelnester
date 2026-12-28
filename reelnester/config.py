"""Typed, explicit configuration. No credential ever belongs in the TOML file."""

import re
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

from .inventory import Source
from .naming import check_naming
from .tree import norm, require

_OUTPUTS = (
    "arrivals",
    "audit",
    "health",
    "picture",
    "remux",
    "clues",
    "subtitle-copies",
    "metadata",
    "policy",
    "feedback",
    "projected",
    "repeat",
    "cache",
    "probe",
    "catalog.sqlite",
    "catalog.sqlite-journal",
    "catalog.sqlite-wal",
    "catalog.sqlite-shm",
    "index",
    "index.json",
    "evidence.json",
    "streams.json",
    "plan.json",
    "review.json",
    "changes.json",
    "rejected.json",
    "verification.json",
    "review.html",
    "batch.html",
    "execution.json",
    "preflight.json",
    "selections.json",
    "execution",
)


@dataclass(frozen=True)
class Settings:
    state: Path
    root: str = ""
    host: str = ""
    journal: str = ""
    archive: Path | None = None
    baseline_scan: str = ""
    aliases: Path | None = None
    corrections: Path | None = None
    legacy_cache: Path | None = None
    sops_file: Path | None = None
    probe_root: Path | None = None
    probe: bool = False
    web: bool = False
    best_version: bool = False
    compare_content: bool = False
    orders: Path | None = None
    check_subtitles: bool = False
    naming: str = ""

    @property
    def source(self):
        require(self.root, "media root is required for scanning")
        return Source(self.root, self.host, self.journal)

    def check(self):
        check_naming(self.naming)
        # Check before connecting: sqlite opens the database for writing immediately.
        outputs = [self.state / name for name in _OUTPUTS]
        require(not any(p.is_symlink() for p in outputs), "state output is a symbolic link")
        for source in (self.sops_file, self.aliases, self.orders, self.legacy_cache, self.archive):
            if source:
                self.outside(source)
        if self.corrections:
            # A finished run exports only still-pending, identity-bound corrections.
            run = self.corrections.parent.name
            receipt = self.state / "execution" / run / "corrections.json"
            if not (re.fullmatch("[0-9a-f]{32}", run) and self.corrections.resolve() == receipt):
                self.outside(self.corrections)
        if self.root and not self.host:
            self.outside(Path(self.source.root))
        if self.journal and not self.host:
            self.outside(Path(self.journal).expanduser())
        if self.probe_root:
            self.outside(self.probe_root)
        require(
            bool(self.archive) == bool(self.journal), "journal and archive must be provided together"
        )
        require(not (self.baseline_scan and self.archive), "select one baseline")
        require(
            not (
                self.host
                and (self.probe or self.best_version or self.compare_content or self.check_subtitles)
                and not self.probe_root
            ),
            "SSH probing needs a local probe_root",
        )
        return self

    def outside(self, media):
        # Keep NAS and case-insensitive local filesystems on the same path policy.
        source = Path(norm(str(Path(media).resolve())).casefold())
        state = Path(norm(str(self.state.resolve())).casefold())
        require(not state.is_relative_to(source), "keep state outside media root or read-only input")
        if source.is_relative_to(state):
            require(
                source.relative_to(state).parts[0] not in _OUTPUTS, "input and state outputs overlap"
            )


_PATHS = {
    "state",
    "archive",
    "aliases",
    "orders",
    "corrections",
    "legacy_cache",
    "sops_file",
    "probe_root",
}


def _values(raw, base, *, index_only=False):
    values = {}
    allowed = {f.name for f in fields(Settings)}
    require(not raw.keys() - allowed, "unknown configuration key")
    for key, item in raw.items():
        if item is None or (index_only and key not in {"state", "root", "host"}):
            continue
        if key in ("web", "probe", "best_version", "compare_content", "check_subtitles"):
            require(type(item) is bool, f"{key} must be a boolean")
        elif key == "naming":
            check_naming(item)
        else:
            require(isinstance(item, str) and item.strip(), f"{key} requires a nonempty string")
            if key in _PATHS:
                item = (base / Path(item).expanduser()).resolve()
        values[key] = item
    return values


def _read_config(path, *, index_only=False):
    settings = {}
    if path:
        path = Path(path).expanduser().resolve()
        with path.open("rb") as f:
            settings = _values(tomllib.load(f), path.parent, index_only=index_only)
        if not settings.get("host"):
            for key in ("root", "journal"):
                if settings.get(key):
                    settings[key] = str(path.parent / Path(settings[key]).expanduser())
    return settings


def index_settings(path, *, changes):
    """Leave unused inputs untouched for offline paging. The index command validates its mode."""
    settings = _read_config(path, index_only=changes)
    require("state" in settings, "set state in the configuration")
    return Settings(**settings)


def configure(path=None, **flags):
    settings = _read_config(path)
    settings.update(_values(flags, Path.cwd()))
    require("state" in settings, "specify --state or set state in the configuration")
    return Settings(**settings).check()
