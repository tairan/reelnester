"""Work identities, local references and file-bound corrections. No I/O."""

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .naming import work_label
from .signals import TYPES
from .tree import digest, norm, require


def title_key(title: str) -> str:
    """Use punctuation-insensitive exact comparison; keep digits and scripts."""
    folded = unicodedata.normalize("NFKC", title).casefold()
    return "".join(c for c in folded if c.isalnum())


def work_key(kind, ident):
    return f"{kind}/{ident}"


def work_titles(work):
    return {
        title_key(t)
        for t in (work["name"], work.get("original"), work.get("en"), *work.get("aliases", ()))
        if t
    }


def fingerprint(row):
    return digest([row[key] for key in ("kind", "inode", "size", "mtime")])


@dataclass
class Catalog:
    """An existing target is authoritative only with a unique, corroborated identity."""

    works: dict = field(default_factory=dict)
    roots: dict = field(default_factory=dict)

    def add(self, work, folder):
        key = work_key(work["kind"], work["id"])
        self.works[key] = work
        self.roots.setdefault(key, set()).add(folder)

    def usable_root(self, key):
        folders = self.roots.get(key, set())
        if len(folders) != 1:
            return None
        folder = next(iter(folders))
        if any(folder in other for item, other in self.roots.items() if item != key):
            return None
        return folder

    def candidates(self, kind, terms):
        names = {title_key(t) for t in terms}
        return sorted(
            {
                work["id"]
                for work in self.works.values()
                if work["kind"] == kind and names & work_titles(work)
            }
        )

    def export(self):
        return {
            key: {"work": self.works[key], "roots": sorted(roots)}
            for key, roots in sorted(self.roots.items())
        }

    @classmethod
    def from_records(cls, records):
        result = cls()
        for record in records.values():
            for folder in record["roots"]:
                result.add(record["work"], folder)
        return result


def existing(rows, archive=None):
    """Use archived matches or a show/feature NFO at an active work root."""
    catalog = Catalog()
    paths = {
        norm(p): p
        for p, row in rows.items()
        if row["kind"] == "dir" and row.get("change") == "unchanged"
    }
    for group in (archive or {}).get("groups", {}).values():
        folder = paths.get(norm(group["target"]))
        if not folder or group.get("status") not in ("matched", "partial"):
            continue
        if group.get("match") and folder.split("/")[0] in TYPES:
            catalog.add(group["match"], folder)
    for path, row in sorted(rows.items()):
        nfo = row.get("nfo", {})
        if nfo.get("type") not in {"movie", "tvshow"} or not nfo.get("tmdb") or nfo.get("conflicts"):
            continue
        parts = PurePosixPath(path).parts
        if len(parts) != 3 or parts[0] not in TYPES or row.get("change") != "unchanged":
            continue
        folder = "/".join(parts[:2])
        kind = "movie" if nfo["type"] == "movie" else "tv"
        if parts[0] != "Anime & Variety" and kind != TYPES[parts[0]]:
            continue
        name = nfo.get("title") or nfo.get("originaltitle")
        title, tagged = work_label(parts[1])
        label = re.fullmatch(r"(.+?)\s+\((\d{4})\)", title)
        if (
            not name
            or not label
            or (tagged and tagged != str(nfo["tmdb"]))
            or title_key(label[1]) != title_key(name)
            or label[2] != str(nfo.get("year", ""))
            or paths.get(norm(folder)) != folder
        ):
            continue
        work = dict(
            kind=kind,
            id=nfo["tmdb"],
            name=name,
            year=str(nfo.get("year", "")),
            original=nfo.get("originaltitle", ""),
        )
        catalog.add(catalog.works.get(work_key(kind, nfo["tmdb"]), work), folder)
    return catalog


def check_references(aliases, corrections, rows):
    """Reject stale instructions instead of applying a review to a replacement file."""
    require(isinstance(aliases, dict) and isinstance(corrections, dict), "expected JSON objects")
    for name, ref in aliases.items():
        require(
            isinstance(ref, dict)
            and set(ref) <= {"title", "year", "source"}
            and name.strip()
            and all(isinstance(ref.get(k), str) and ref[k].strip() for k in ("title", "source"))
            and re.fullmatch(r"(?:\d{4})?", str(ref.get("year", ""))),
            "bad title reference",
        )
    for path, ref in corrections.items():
        require(
            path in rows
            and rows[path]["kind"] == "file"
            and isinstance(ref, dict)
            and ref.get("fingerprint") == fingerprint(rows[path]),
            f"stale review: {path}",
        )
        require(isinstance(ref.get("source"), str) and ref["source"].strip(), "review needs a source")
        if ref.get("hold") is True:
            require(set(ref) == {"fingerprint", "source", "hold"}, "invalid hold")
            continue
        require(
            set(ref)
            <= {"fingerprint", "source", "kind", "id", "season", "episode", "edition", "minutes"}
            and ref.get("kind") in TYPES.values()
            and type(ref.get("id")) is int
            and ref["id"] > 0,
            "invalid work reference",
        )
        if "edition" in ref or "minutes" in ref:
            require(
                ref["kind"] == "movie"
                and isinstance(ref.get("edition"), str)
                and re.fullmatch(r"[\w .-]{1,32}", ref["edition"])
                and ref["edition"].strip()
                and type(ref.get("minutes")) is int
                and ref["minutes"] > 0,
                "invalid edition reference",
            )
        if ref["kind"] == "tv":
            require(
                type(ref.get("season")) is int
                and ref["season"] >= 0
                and type(ref.get("episode")) is int
                and ref["episode"] > 0,
                "episode requires a season and a positive number",
            )
        else:
            require("season" not in ref and "episode" not in ref, "unexpected movie episode")
