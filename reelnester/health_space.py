"""Read-only space accounting for a single-volume health inventory."""

from collections import Counter, defaultdict
from pathlib import Path

from . import audit, filematch, health_library
from .quality import DUPLICATES
from .signals import VIDEO, in_review
from .tree import require


def _zone(path):
    if path.startswith(DUPLICATES + "/"):
        return "quarantine"
    return "pending" if in_review(path) else "library"


def _quarantined_videos(rows):
    ordinary = audit._ordinary({p: row for p, row in rows.items() if p.startswith(DUPLICATES + "/")})
    incomplete = health_library.incomplete_media(ordinary)
    return {
        p
        for p, row in ordinary.items()
        if row["kind"] == "file"
        and Path(p).suffix.casefold() in VIDEO - {".iso"}
        and p not in incomplete
        and health_library.feature(p.removeprefix(DUPLICATES + "/"))
    }


def _physical(device, rows, videos):
    aliases = defaultdict(list)
    for path, row in sorted(rows.items()):
        if row["kind"] == "file":
            aliases[device, row["inode"]].append(path)
    for (dev, inode), paths in aliases.items():
        row = rows[paths[0]]
        external = row["nlink"] - len(paths)
        require(external >= 0, "inconsistent health file link count")
        zones = sorted({_zone(p) for p in paths})
        yield dict(
            paths=paths,
            device=dev,
            inode=inode,
            mtime=row["mtime"],
            ctime=row["ctime"],
            nlink=row["nlink"],
            external_links=external,
            zones=zones,
            size=row["size"],
            allocated=None if row["blocks"] is None else row["blocks"] * 512,
            protected=bool(external or len(zones) > 1 or not videos.issuperset(paths)),
            hash_status="empty" if not row["size"] else "excluded",
            sha256=None,
        )


def _hash(root, rows, files, videos, enabled):
    sizes = defaultdict(dict)
    for file in files:
        # Keep the actual candidate for repair evidence. Non-feature aliases
        # must never substitute for a missing video or a verified copy.
        path = min(
            (p for p in file["paths"] if p in videos), key=lambda p: _zone(p) != "library", default=None
        )
        file["hash_path"] = path
        if path and file["size"]:
            sizes[file["size"]][path] = file
            file["hash_status"] = "unique_size"

    # Pair the first identity with each other member to keep the work linear.
    # Group hashes separately because the second and third may match each other.
    candidates, pairs = {}, []
    for bucket in sizes.values():
        if len(bucket) > 1:
            first = next(iter(bucket))
            pairs.extend((first, p) for p in bucket if p != first)
            candidates.update(bucket)
    evidence = filematch.measure(rows, pairs, root, native=True) if enabled and pairs else {}
    hashed = 0
    for p, file in candidates.items():
        item = evidence.get(p, {})
        row = rows[p]
        key = [file["device"], file["inode"], file["size"], row["mtime"], row["ctime"]]
        if item.get("identity") == key and item.get("sha256"):
            file.update(hash_status="verified", sha256=item["sha256"])
            hashed += 1
        else:
            file["hash_status"] = "unverified" if enabled else "skipped"
    status = "complete" if hashed == len(candidates) else "incomplete"
    return dict(
        hash_status=status if enabled else "skipped",
        hash_candidates=len(candidates),
        hashed_files=hashed,
    )


def _duplicates(files, videos, library):
    groups = defaultdict(list)
    for file in files:
        if file["sha256"]:
            groups[file["size"], file["sha256"]].append(file)
    for (size, sha), copies in groups.items():
        if len(copies) < 2:
            continue
        protected = [f for f in copies if f["protected"]]
        # Only a verified library video can stand in for the retained copy.
        retained = any(not library.isdisjoint(f["paths"]) for f in protected)
        eligible = len(copies) - len(protected)
        surplus = eligible if retained else max(0, eligible - 1)
        yield dict(
            paths=sorted(p for f in copies for p in f["paths"] if p in videos),
            size=size,
            sha256=sha,
            files=len(copies),
            protected_files=len(protected),
            protected_library=retained,
            bytes=surplus * size,
        )


def measure(root: Path, rows: dict, videos: set[str], *, hash_duplicates: bool) -> dict:
    """Count regular files once. Theoretical savings are logical bytes, never a deletion plan."""
    candidates = videos | _quarantined_videos(rows)
    files = list(_physical(root.stat().st_dev, rows, candidates))
    hashing = _hash(root, rows, files, candidates, hash_duplicates)
    duplicates = list(_duplicates(files, candidates, videos))
    complete = hashing["hash_status"] == "complete"

    usage = Counter()
    for file in files:
        zones = file["zones"]
        if file["external_links"]:
            usage["external"] += file["size"]
        if zones != ["library"]:
            shared = len(zones) > 1 or file["external_links"]
            usage["shared" if shared else zones[0]] += file["size"]
    allocated = [f["allocated"] for f in files]
    summary = dict(
        files=len(files),
        paths=sum(len(f["paths"]) for f in files),
        bytes=sum(f["size"] for f in files),
        allocated=None if None in allocated else sum(allocated),
        quarantine_bytes=usage["quarantine"],
        pending_bytes=usage["pending"],
        shared_bytes=usage["shared"],
        external_bytes=usage["external"],
        duplicate_groups=len(duplicates) if complete else None,
        theoretical_bytes=sum(group["bytes"] for group in duplicates) if complete else None,
        released_bytes=0,
        period_released_bytes=None,
        **hashing,
    )
    return dict(summary=summary, files=files, duplicates=duplicates)
