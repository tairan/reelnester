"""Optional, read-only pair evidence. No observations here feed the resolver or version ranking."""

from collections import defaultdict
from pathlib import Path

from . import avmatch, filematch, layout
from .signals import SKIP_SAMPLE, TYPES, VIDEO, disc_members, extract
from .tree import path_key, require, reserved_path

POLICY = "content-v1"
LIMIT = 64


def _candidates(rows, signals, decisions, catalog, *, naming=""):
    """Only compare pairs touching an incoming video. Never materialize a cross product."""
    excluded = disc_members(rows) | layout.incomplete_members(rows)
    active = set()
    buckets = {key: defaultdict(set) for key in ("inode", "work", "name", "size")}
    cuts = {}
    for path, row in sorted(rows.items()):
        if row["kind"] != "file" or not row["size"] or path in excluded:
            continue
        item = Path(path)
        if (
            item.suffix.lower() not in VIDEO - {".iso"}
            or reserved_path(path)
            or row["change"] == "system"
            or any(SKIP_SAMPLE.search(part) for part in item.parts)
        ):
            continue
        if path in signals:
            active.add(path)
            cuts[path] = layout.edition(path, decisions[path].media or {})
        elif row["change"] == "unchanged" and item.parts[0] in TYPES:
            cuts[path] = layout.archived_edition(path, naming)
        else:
            continue
        buckets["size"][row["size"]].add(path)
        buckets["inode"][row["inode"]].add(path)
    # Unchanged library videos can lack a verified ID. Use the same title parser
    # without feeding those files into the provider queries or the resolver.
    archived = cuts.keys() - active
    hints = extract(rows, {}, include=archived) if archived else signals
    for path in cuts:
        signal = hints[path]
        for title in signal.file_names:
            key = (path_key(title), signal.kind, signal.season, signal.episode)
            buckets["name"][key].add(path)
    for group in layout.groups(rows, decisions, catalog, best=True, compare_cuts=True, naming=naming):
        # Merge cut labels only for comparison, never for choosing a primary.
        buckets["work"][group.slot].update(p for p in group.members if p in cuts)
    selected = {}
    for basis, groups in buckets.items():
        for group in groups.values():
            if len(group) < 2:
                continue
            ordered = sorted(group)
            for path in sorted(group & active):
                for other in ordered:
                    if path == other:
                        continue
                    pair = tuple(sorted((path, other)))
                    if pair in selected:
                        continue
                    if len(selected) == LIMIT:
                        return list(selected.values()), True
                    a, b = pair
                    selected[pair] = dict(left=a, right=b, basis=basis, cuts=[cuts[a], cuts[b]])
    return list(selected.values()), False


def collect(index, signals, decisions, catalog, root, *, native, naming=""):
    """Acquire each digest once, then sample only pairs whose bytes differ."""
    rows = index["rows"]
    pairs, limited = _candidates(rows, signals, decisions, catalog, naming=naming)
    paths = [(p["left"], p["right"]) for p in pairs]
    files = filematch.measure(rows, paths, root, native=native)

    def unchanged(path):
        try:
            return (
                list(filematch.identity(root, path, rows[path], native=native))
                == files[path]["identity"]
            )
        except (OSError, ValueError):
            return False

    for record, (a, b) in zip(pairs, paths, strict=True):
        if filematch.relation(rows, a, b, files, native=native) != "different":
            continue
        if unchanged(a) and unchanged(b):
            record["av"] = avmatch.measure(root / a, root / b)
    # A later comparison may have outlived an earlier input.
    for path in files:
        if files[path]["state"] == "ok" and not unchanged(path):
            files[path] = {"state": "mismatch"}
    for record, pair in zip(pairs, paths, strict=True):
        if any(files[p]["state"] != "ok" for p in pair):
            record.pop("av", None)
    return dict(policy=POLICY, native=native, limited=limited, files=files, pairs=pairs)


def evaluate(index, observation):
    """Classify frozen measurements without reading either file or invoking a tool."""
    require(observation["policy"] == POLICY, "unknown content policy")
    files, native = observation["files"], observation["native"]
    rows = index["rows"]
    pairs = []
    for item in observation["pairs"]:
        a, b = item["left"], item["right"]
        require(a != b and a in rows and b in rows, "invalid content pair")
        relation = filematch.relation(rows, a, b, files, native=native)
        if relation in {"hardlink", "identical", "same_digest"}:
            verdict = "exact"
        elif relation == "different" and "av" in item:
            verdict = avmatch.classify(item["av"])
        else:
            verdict = "uncertain"
        pairs.append(
            dict(
                item,
                file=relation,
                verdict=verdict,
                sizes=[rows[p]["size"] for p in (a, b)],
                states=[files[p]["state"] for p in (a, b)],
                cut_conflict=item["cuts"][0] != item["cuts"][1],
            )
        )
    return dict(
        policy=POLICY,
        native=native,
        limited=observation["limited"],
        pairs=pairs,
        digests={p: obj["sha256"] for p, obj in files.items() if "sha256" in obj},
    )


def project(observation, target):
    return dict(
        observation,
        files={target(k): v for k, v in observation["files"].items()},
        pairs=[dict(p, left=target(p["left"]), right=target(p["right"])) for p in observation["pairs"]],
    )
