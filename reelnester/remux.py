"""Bind an independent MKV export to a reviewed pair and an explicit stream order."""

import shutil
from functools import partial
from pathlib import Path
from uuid import uuid4

from . import execution, filematch, picture_pairs, remux_media, remux_store
from .tree import digest, require

_POLICY = "remux-v1"


def _pair(index, plan, bundle, donor):
    pairs = picture_pairs.collect(index, plan, bundle)["pairs"]
    matches = [
        p for p in pairs if p["primary"] and donor != p["primary"] and donor in (p["left"], p["right"])
    ]
    require(len(matches) == 1, "donor must be the other version in a selected two-file group")
    pair = matches[0]
    _, error = picture_pairs.anchors(pair)
    require(not error, error)
    paths = (pair["left"], pair["right"])
    require(all(Path(p).suffix.lower() == ".mkv" for p in paths), "remux requires two MKV files")
    windows = pair["comparison"]["av"]["windows"]
    offsets = [round(w["offset"] * 1000, 6) for w in windows]
    require(
        max(map(abs, offsets)) <= 40 and max(offsets) - min(offsets) <= 40,
        "remux requires five consistent offsets within 40 ms without compensation",
    )
    return dict(
        primary=pair["primary"],
        donor=donor,
        title=pair["title"],
        edition=pair["edition"],
        reason=pair["baseline_reason"],
        plan_id=plan["plan_id"],
        evidence_id=plan["evidence_id"],
        scan_id=plan["scan_id"],
        window_order=list(paths),
        windows=windows,
        identities={p: f["identity"] for p, f in zip(paths, pair["files"], strict=True)},
    )


def _keys(root, item):
    keys = {}
    for path, frozen in item["identities"].items():
        row = dict(inode=frozen[1], size=frozen[2], mtime=frozen[3])
        keys[path] = filematch.identity(root, path, row, native=True)
    return keys


def _originals(root, item, *, hash_files=False, withdrawing=False):
    # Archiving and then restoring the very same inode changes ctime. Only withdrawal
    # accepts that historical difference, after checking all bytes of both originals.
    keys = _keys(root, item)
    for path, key in keys.items():
        frozen = tuple(item["identities"][path])
        require(
            key == frozen or (withdrawing and key[:4] == frozen[:4]),
            "remux source changed, run all and review again",
        )
    if not (hash_files or withdrawing):
        return
    hashes = {}
    for path, key in keys.items():
        value = filematch._digest(root / path, key)
        require("sha256" in value, "cannot verify remux source bytes")
        hashes[path] = value["sha256"]
    require(keys == _keys(root, item), "remux source changed while hashing")
    if withdrawing or "sha256" in item:
        require(item["sha256"] == hashes, "remux source content changed")
    return hashes


def _current(settings, root, item):
    index, plan, bundle = execution.reviewed_preview(settings)
    require(plan["plan_id"] == item["plan_id"], "remux preview changed, review again")
    match = _pair(index, plan, bundle, item["donor"])
    require(all(item[k] == v for k, v in match.items()), "remux evidence changed")
    _originals(root, item)


def _space(media):
    total = sum(m["payload_bytes"] for m in media["primary"]["measurements"])
    total += sum(media["donor"]["measurements"][i]["payload_bytes"] for i in media["tracks"])
    return total + max(8 * 1024**2, total // 10)


def _preview(settings, root, donor, tracks, binding):
    require(
        settings.best_version and settings.compare_content, "enable best_version and compare_content"
    )
    item = _pair(*execution.reviewed_preview(settings), donor)
    _originals(root, item)
    paths = (root / item["primary"], root / donor)
    if not tracks:
        streams = {
            name: remux_media.catalog(path)["streams"]
            for name, path in zip(("primary", "donor"), paths, strict=True)
        }
        _current(settings, root, item)
        return dict(item, phase="catalog", streams=streams)

    require(
        all(type(i) is int and i >= 0 for i in tracks) and len(set(tracks)) == len(tracks),
        "specify each donor index once",
    )
    media = remux_media.plan(*paths, tracks)
    proposal = dict(
        item,
        policy=_POLICY,
        request=uuid4().hex,
        binding=binding,
        media=media,
        tracks=tracks,
        required_bytes=_space(media),
        sha256=_originals(root, item, hash_files=True),
    )
    _current(settings, root, proposal)
    job = remux_store.register(settings.state, proposal)
    return _result(job, proposal, dict(phase="proposed"))


def _result(job, proposal, receipt):
    path = Path("remux") / job.name
    media = proposal["media"]
    result = {
        k: proposal[k]
        for k in (
            "title",
            "primary",
            "donor",
            "tracks",
            "reason",
            "plan_id",
            "windows",
            "window_order",
            "required_bytes",
        )
    }
    result.update(
        append=[media["donor"]["streams"][i] for i in proposal["tracks"]],
        chapters=len(media["primary"]["chapters"]),
        phase=receipt["phase"],
        fingerprint=job.name,
        output=str(path / "output.mkv"),
        proposal=str(path / "proposal.json"),
        receipt=str(path / "receipt.json"),
        free_bytes=shutil.disk_usage(job).free,
    )
    if receipt["phase"] == "published":
        result["sha256"] = receipt["sha256"]
    return result


def command(settings, *, donor=None, tracks=None, confirm=None, rollback=None):
    settings.check()
    require(not settings.host, "remux requires local original files")
    root = Path(settings.source.root)
    require(settings.probe_root in (None, root), "remux does not accept a mirror")
    require(sum(x is not None for x in (donor, confirm, rollback)) == 1, "choose one remux action")
    binding = digest((str(root), str(settings.state)))
    if donor is not None:
        return _preview(settings, root, donor, tracks, binding)

    require(not tracks, "tracks can only be selected with --donor")
    key = confirm if confirm is not None else rollback
    with remux_store.locked(settings.state, key) as (job, proposal, receipt):
        require(proposal["binding"] == binding and proposal["policy"] == _POLICY, "wrong remux context")
        if rollback is not None:
            originals = partial(_originals, root, proposal, withdrawing=True)
            final = remux_store.withdraw(job, receipt, originals)
        else:
            check = partial(_current, settings, root, proposal)
            check()
            _originals(root, proposal, hash_files=True)
            build = partial(
                remux_media.mux,
                root / proposal["primary"],
                root / proposal["donor"],
                proposal["tracks"],
                proof=proposal["media"],
            )
            verify = partial(remux_media.verify, proof=proposal["media"])
            final = remux_store.publish(job, receipt, proposal["required_bytes"], build, verify, check)
        return _result(job, proposal, final)
