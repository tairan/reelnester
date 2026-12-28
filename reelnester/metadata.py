"""Offline-first NFO and artwork preview. No command here writes to the media tree."""

import base64
import hashlib
import json
import re
import subprocess
from pathlib import Path

from . import metadata_files as files
from . import metadata_report, metadata_sources, metadata_xml
from .tree import digest, path_key, require

_LIMIT = 32 * 1024 * 1024
_FIELDS = ("title", "originaltitle", "year", "plot")


def _json(data):
    return (
        json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    ).encode()


def _load(path, keys, limit):
    try:
        value = json.loads(
            files.regular(path, limit).decode("utf-8"), object_pairs_hook=files.unique_keys
        )
    except RecursionError:
        raise ValueError("deeply nested metadata document") from None
    require(isinstance(value, dict) and set(value) == keys, "invalid metadata document")
    require(type(value["version"]) is int and value["version"] == 1, "unknown metadata version")
    return value


def _work(item):
    return item["kind"], item["id"], item["season"]


def _targets(path):
    doc = _load(path, {"version", "languages", "items"}, 1048576)
    languages, items = doc["languages"], doc["items"]
    require(
        isinstance(languages, list)
        and 1 <= len(languages) <= 5
        and all(isinstance(lang, str) and re.fullmatch("[a-z]{2}-[A-Z]{2}", lang) for lang in languages)
        and len(set(languages)) == len(languages),
        "invalid metadata language order",
    )
    require(isinstance(items, list) and 1 <= len(items) <= 128, "expected 1 to 128 metadata targets")
    directories = {}
    for item in items:
        require(
            isinstance(item, dict)
            and {"kind", "id", "directory"} <= item.keys()
            and not item.keys() - {"kind", "id", "directory", "locked", "season"},
            "invalid target",
        )
        item.setdefault("season", None)
        kind, ident, season = _work(item)
        require(
            isinstance(kind, str) and kind in files.NAMES and type(ident) is int and 0 < ident < 10**12,
            "invalid work identity",
        )
        require(
            (type(season) is int and 0 <= season <= 999) if kind == "season" else season is None,
            "invalid metadata season",
        )
        locked = item.setdefault("locked", [])
        require(
            isinstance(locked, list)
            and all(k in (*_FIELDS, "poster") for k in locked)
            and len(locked) == len(set(locked)),
            "unknown or duplicate field lock",
        )
        folder = path_key(files.relative(item["directory"]))
        require(folder not in directories, "duplicate metadata directory")
        directories[folder] = item
    for folder, item in directories.items():
        parent = directories.get(folder.rpartition("/")[0])
        if parent:
            require(
                item["kind"] == "season" and _work(parent) == ("tvshow", item["id"], None),
                "conflicting parent metadata target",
            )
    return doc


def _picture(record):
    data = base64.b64decode(record["poster"], validate=True)
    result = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-xerror",
            "-f",
            "mjpeg",
            "-i",
            "pipe:0",
            "-frames:v",
            "1",
            "-f",
            "framemd5",
            "pipe:1",
        ],
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=10,
    )
    require(
        result.returncode == 0 and any(line.startswith(b"0,") for line in result.stdout.splitlines()),
        "poster failed JPEG decoding",
    )
    return data


def _collect(doc, cache, bundle, online, sops_file):
    images = {}

    def check(record):
        if record["poster_sha256"] not in images:
            images[record["poster_sha256"]] = _picture(record)

    store = metadata_sources.Sources(not online, cache, sops_file=sops_file, check_poster=check)
    imported = {}
    if bundle:
        rows = _load(bundle, {"version", "records"}, _LIMIT)["records"]
        require(isinstance(rows, list) and 1 <= len(rows) <= 640, "invalid metadata bundle size")
        for row in rows:
            metadata_sources.validate(row)
            key = (*_work(row), row["language"])
            require(key not in imported, "duplicate metadata record")
            imported[key] = row
    records = {}
    size = 0
    for work in dict.fromkeys(map(_work, doc["items"])):
        choices = []
        for lang in doc["languages"]:
            key = (*work, lang)
            if bundle:
                if key not in imported:
                    continue
                record = imported[key]
            else:
                record = store.record(*key)
            size += len(_json(record))
            require(size <= _LIMIT, "metadata batch too large")
            if record["poster"]:
                check(record)
            choices.append(record)
        require(choices, "no matching metadata in the requested languages")
        require(len({r["source"] for r in choices}) == 1, "mixed metadata origins")
        require(
            all(set(r["members"]) == set(choices[0]["members"]) for r in choices),
            "collection membership conflict",
        )
        records[work] = choices
    data = _json({"version": 1, "records": [row for rows in records.values() for row in rows]})
    require(len(data) <= _LIMIT, "export would exceed metadata import limit")
    return records, images, data, dict(store.stats)


def _credit(record, preferred, *, image=False):
    # TMDB accepts a locale, but neither the resulting text nor poster declares its actual language.
    return {
        "source": record["source"],
        "requested": record["language"],
        "language": record["language"] if record["source"] == "synthetic" else "unknown",
        "fallback": record["language"] != preferred,
        **({"path": record["poster_path"]} if image else {}),
    }


def _plan(item, records, preferred, snapshot, images, output):
    kind, ident, season = _work(item)
    directory, locked = item["directory"], item["locked"]
    stamp, nfos, posters, parents = snapshot
    fields, credits = {}, {}
    for key in _FIELDS:
        if row := next((r for r in records if key in r["fields"]), None):
            fields[key] = row["fields"][key]
            credits[key] = _credit(row, preferred)
    art = next((r for r in records if r["poster"]), None)
    nfo = {"existing": [name for name, _ in nfos], "candidate": fields, "action": "hold"}
    poster = {"existing": posters, "action": "hold"}
    if art:
        poster.update(sha256=art["poster_sha256"], credit=_credit(art, preferred, image=True))
    entry = {
        **item,
        "snapshot": stamp,
        "nfo": nfo,
        "poster": poster,
        "credits": credits,
        "identity_source": _credit(records[0], preferred),
        "members": records[0]["members"],
    }
    protection = set()
    try:
        require(len(nfos) <= 1 and len(parents) <= 1, "ambiguous NFO scope")
        if parents:
            metadata_xml.render("tvshow", ident, None, fields, [], [], parents[0][1])
        xml, changes = metadata_xml.render(
            kind,
            ident,
            season,
            fields,
            entry["members"],
            [k for k in locked if k != "poster"],
            nfos[0][1] if nfos else None,
        )
        for paths, inherited in ((nfos, False), (parents, True)):
            for path, data in paths:
                for node, action in metadata_xml.artwork(data, season, inherited=inherited):
                    protection.add(action)
                    poster.setdefault("nfo", {})[path + "#" + node] = action
    except ValueError as exc:
        entry["conflict"] = str(exc)
        return entry
    nfo.update(changes=changes, action="keep")
    if xml is not None:
        if nfos:
            name = "candidates/" + nfos[0][0]
            nfo.update(action="review", target=name)
        else:
            name = f"deploy/{directory}/{files.NAMES[kind]}"
            nfo.update(action="add", target=name)
        output[name] = xml
    if "poster" in locked or "locked" in protection or "lockdata" in changes:
        poster["action"] = "locked"
    elif "hold" in protection:
        poster["action"] = "hold"
    elif posters or "keep" in protection:
        poster["action"] = "keep"
    elif art:
        name = f"deploy/{directory}/poster.jpg"
        poster.update(action="add", target=name)
        output[name] = images[art["poster_sha256"]]
    else:
        poster["action"] = "unavailable"
    return entry


def command(settings, *, targets, bundle=None, online=False, fingerprint=None):
    settings.check()
    require(not settings.host, "metadata needs a local library directory")
    require(
        not online or (fingerprint is None and bundle is None), "metadata export and import are offline"
    )
    root = Path(settings.source.root)
    info = root.stat()
    require(root.is_dir(), "missing metadata library")
    settings.outside(targets)
    doc = _targets(targets)
    settings.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    base = files.private(settings.state / "metadata")
    cache = files.private(base / "cache")
    snapshots = [files.inspect(root, item) for item in doc["items"]]
    # Two season folders may share one series-level season NFO. Distinct locks
    # must never compete for a single candidate, even if one would emit no file.
    nfos = [path_key(path) for _, owned, _, _ in snapshots for path, _ in owned]
    require(len(nfos) == len(set(nfos)), "one NFO belongs to multiple targets")
    records, images, portable, stats = _collect(doc, cache, bundle, online, settings.sops_file)
    artifacts = {"bundle.json": portable}
    entries = [
        _plan(item, records[_work(item)], doc["languages"][0], snap, images, artifacts)
        for item, snap in zip(doc["items"], snapshots, strict=True)
    ]
    require(
        sum(len(images[e["poster"]["sha256"]]) for e in entries if "sha256" in e["poster"]) <= _LIMIT,
        "preview artwork too large",
    )
    manifest = {
        "version": 1,
        "library": digest([str(root), info.st_dev, info.st_ino]),
        "languages": doc["languages"],
        "items": entries,
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in artifacts.items()},
    }
    current = digest(manifest)
    require(fingerprint is None or fingerprint == current, "metadata preview changed, preview again")
    manifest["fingerprint"] = current
    preview = {
        "manifest.json": _json(manifest),
        "index.html": metadata_report.html(manifest, images).encode(),
    }
    location = files.private(base / current)
    result = {
        "fingerprint": current,
        "preview": str(location / "preview" / "index.html"),
        "targets": len(entries),
        "conflicts": sum("conflict" in row for row in entries),
        "add": sum(name.startswith("deploy/") for name in artifacts),
        "review": sum(name.startswith("candidates/") for name in artifacts),
        "providers": stats,
    }
    if fingerprint is None:
        result["created"] = files.publish(location / "preview", preview)
    else:
        files.verify(location / "preview", preview)
        artifacts["manifest.json"] = preview["manifest.json"]
        result["created"] = files.publish(location / "package", artifacts)
        result["package"] = str(location / "package")
    return result
