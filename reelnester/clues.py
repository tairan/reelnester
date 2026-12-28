"""Read-only, explicitly requested title evidence for current review items."""

import errno
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from . import (
    arrival_groups,
    audit,
    clue_candidates,
    clue_engines,
    clue_report,
    clue_subtitles,
    discs,
    execution,
    filematch,
    layout,
    quality,
    signals,
    subtitle_media,
)
from .catalog import title_key
from .io import read, write, write_text
from .tree import digest, path_key, require

_POLICY = "clues-v2"
_AUDIO = re.compile(
    rf"(?:{arrival_groups._AUDIO.pattern}|{'|'.join(sorted(quality._LOSSLESS))}|"
    r"dts[ ._-]?hd(?:[ ._-]?ma)?)(?:[ ._-]?\d\.\d(?:\.\d)?)?"
)


def _temporary(path):
    # Treat directory names as release stems. Stripping their last component would
    # turn a legitimate "Film.Part.2" into a downloader's "Film.Part".
    return arrival_groups._temporary(path) or any(
        arrival_groups._temporary(part + ".mkv") for part in Path(path).parts[:-1]
    )


def _release_text(value):
    # A bracket is a field boundary whether or not it is padded with spaces.
    return re.sub(r"[\s\[\]()（）［］【】]+", " ", path_key(value)).strip()


def _known_label(label):
    return arrival_groups.release_label(label) or bool(_AUDIO.fullmatch(label))


def _release_stem(value):
    """Remove only complete trailing labels, keeping unknown words and bonus markers."""
    text = _release_text(value)
    while True:
        for sep in re.finditer(r"[._ -]+", text):
            label = text[sep.end() :]
            if sep.start() and _known_label(label):
                text = text[: sep.start()]
                break
        else:
            return text


def _work_name(label):
    match = re.search(r"[ ._-]+((?:19|20)\d{2})$", label)
    return (title_key(label[: match.start()]), match[1]) if match else (title_key(label), "")


def _technical_prefix(tail):
    # A known label can end in punctuation or Han text (HDR10+, 全12集).
    # Check complete prefixes only after isolating a role, never split a title.
    return arrival_groups._release_tag(tail) or any(
        _known_label(tail[: m.start()]) for m in re.finditer(r"[\u3400-\u9fff]", tail) if m.start()
    )


def _supplement(path):
    """Apply the archive exclusions to loose intake files and nested release folders."""
    item = Path(path)
    folders = item.parts[:-1]
    if audit._bonus(path) or discs._STRUCTURE.intersection(map(path_key, folders)):
        return True
    stem = _release_stem(item.stem)
    title, year = _work_name(stem[: signals.code(stem)[2]].rstrip(" ._-"))
    names = set()
    for i, folder in enumerate(folders):
        label = _release_text(folder)
        name, folder_year = _work_name(label)
        names.add(name)
        if name == title and name in {"extra", "bonus"} and year and folder_year and year != folder_year:
            return True
        # A work at the standard library depth can itself be called "Bonus".
        if i == 1 and folders[0] in signals.TYPES and label == title and label in {"extra", "bonus"}:
            continue
        role, *tail = re.split(r"[._ -]+", label, maxsplit=1)
        if role in audit._BONUS and (not tail or _technical_prefix(tail[0])):
            return True
    # Keep ordinary words in "Extra Time" and "The Bonus". The caller's
    # candidate catalogue is never evidence that a supplement is the feature.
    if title_key(stem) in names:
        return False
    for match in re.finditer(r"(^|[._ -]+)([^._ -]+)", stem):
        if match[2] not in audit._BONUS:
            continue
        tail = stem[match.end() :].lstrip("._ -")
        # A remaining release prefix after an optional year or episode means
        # that the rest of the suffix was not a complete sequence of labels.
        tail, dated = re.subn(r"^(?:19|20)\d{2}[._ -]+", "", tail)
        if episode := signals.SE.match(tail) or signals.EO.match(tail):
            tail = tail[episode.end() :].lstrip("._ -")
            if not tail:
                continue
        if not match.start() and match[2] in names and (dated or episode):
            return True
        if tail and not _technical_prefix(tail):
            continue
        prefix = _release_stem(stem[: match.start()])
        return (
            not prefix
            or match[2] not in {"extra", "bonus"}
            or "-" in match[1]
            or title_key(prefix) in names
            or signals.code(prefix)[1] is not None
            or bool(re.search(r"\b(?:19|20)\d{2}$", prefix))
        )
    return False


def _selected(index, plan, bundle, request):
    rows = index["rows"]
    pending = signals.extract(rows, bundle["streams"], orders=bundle["facts"].get("orders", ()))
    incomplete = layout.incomplete_members(rows)
    paths = set()
    external = False
    for item in request["items"]:
        path = item["path"]
        require(
            path in pending
            and plan["entries"][path]["status"] == "review"
            and path not in incomplete
            and not _temporary(path)
            and not _supplement(path)
            and not {"样片或花絮", "蓝光原盘"}.intersection(pending[path].flags),
            "select an ordinary, completed video in the current review list",
        )
        paths.add(path)
        track = item.get("subtitle")
        if isinstance(track, str):
            require(
                track in rows
                and rows[track]["kind"] == "file"
                and track not in incomplete
                and not _temporary(track),
                "select an existing SRT in the current snapshot",
            )
            paths.add(track)
            external = True
    owners = clue_subtitles.owners(rows, pending, bundle, plan) if external else {}
    return sorted(paths), owners


def _identities(root, rows, paths):
    return {p: list(filematch.identity(root, p, rows[p], native=True)) for p in paths}


def _measure(root, rows, plan, owners, request, titles, data, lang):
    path = request["path"]
    entry = plan["entries"][path]
    if clue_engines.available("ffprobe"):
        video, _ = subtitle_media.inspect_video(root, path, rows[path], native=True, read_cues=False)
    else:
        video = dict(status="unavailable", reason="需要已安装并可直接调用的 ffprobe", duration_ms=0)
    require(video["status"] != "changed", "video changed during inspection")
    duration = video["duration_ms"]
    sources = []
    for source in ("ocr", "speech", "subtitle"):
        if source not in request or request[source] is False:
            continue
        if video["status"] != "ok":
            observation = dict(
                source=source,
                status=video["status"],
                reason=video["reason"],
                engine={},
                observations=[],
                sample_bytes=0,
            )
        elif source == "subtitle":
            observation = clue_subtitles.inspect(root, rows, plan, owners, path, request[source], video)
        elif source == "ocr":
            observation = clue_engines.ocr(root / path, duration, data, lang)
        else:
            observation = clue_engines.speech(root / path, duration)
        observation.setdefault("scopes", [])
        sources.append(titles.freeze(observation))
    return dict(
        path=path,
        original_reason=entry["reason"],
        original_evidence=entry.get("evidence", []),
        target=entry["target"],
        sources=sources,
    )


def evaluate(snapshot):
    require(snapshot["policy"] == _POLICY, "use the original clues version")
    titles = clue_candidates.Titles(snapshot["catalog"])
    return dict(
        id=digest(snapshot),
        policy=_POLICY,
        plan_id=snapshot["plan_id"],
        scan_id=snapshot["scan_id"],
        evidence_id=snapshot["evidence_id"],
        items=[titles.evaluate(item) for item in snapshot["items"]],
    )


def _result(report, replayed):
    folder = "clues/" + report["id"]
    return dict(
        report,
        ok=True,
        mode="read-only",
        replayed=replayed,
        report=folder + "/report.json",
        page=folder + "/index.html",
        observations=folder + "/observations.json",
    )


def _replay(state, sid):
    require(re.fullmatch("[0-9a-f]{64}", sid), "invalid clues ID")
    folder = state / "clues" / sid
    require(not folder.parent.is_symlink() and not folder.is_symlink(), "unsafe clues folder")
    for name in ("observations.json", "report.json", "index.html"):
        p = folder / name
        require(not p.is_symlink() and p.is_file(), "missing or unsafe clues file")
    snapshot = read(folder / "observations.json")
    require(digest(snapshot) == sid, "clue observations have changed")
    report = evaluate(snapshot)
    require(
        digest(report) == digest(read(folder / "report.json"))
        and clue_report.render(report) == (folder / "index.html").read_text(encoding="utf-8"),
        "clues report differs from frozen evidence",
    )
    return _result(report, True)


def _verify_models(items, data):
    engines = {}
    for item in items:
        for source in item["sources"]:
            if source["source"] != "subtitle" and source["status"] in ("ok", "empty"):
                engines[digest(source["engine"])] = source["engine"]
    for engine in engines.values():
        require(clue_engines.revalidate(engine, data), "clue model or tool changed")


def command(settings, *, targets=None, ocr_data=None, ocr_lang=None, replay=None):
    if replay is not None:
        require(
            targets is None and ocr_data is None and ocr_lang is None,
            "clue replay uses only frozen observations",
        )
        return _replay(settings.state, replay)

    settings.check()
    require(
        targets is not None and not settings.host, "clues needs a local library and an explicit request"
    )
    root = Path(settings.source.root)
    require(settings.probe_root in (None, root), "clues requires the local original, not a mirror")
    settings.outside(targets)
    request = clue_candidates.request(targets)
    if any(item.get("ocr") for item in request["items"]):
        require(
            ocr_data is not None and clue_engines.valid_lang(ocr_lang),
            "specify --ocr-data and --ocr-lang",
        )
        settings.outside(ocr_data)
    else:
        require(ocr_data is None and ocr_lang is None, "no request selected OCR")
    index, plan, bundle = execution.reviewed_preview(settings)
    paths, owners = _selected(index, plan, bundle, request)
    rows = index["rows"]
    identities = _identities(root, rows, paths)
    files = bundle.get("content", {}).get("files", {})
    for p in paths:
        if files.get(p, {}).get("native"):
            require(
                files[p].get("identity") == identities[p], "clue source differs from content evidence"
            )
    titles = clue_candidates.Titles(request["catalog"])
    items = [
        _measure(root, rows, plan, owners, item, titles, ocr_data, ocr_lang) for item in request["items"]
    ]
    snapshot = dict(
        policy=_POLICY,
        plan_id=plan["plan_id"],
        scan_id=plan["scan_id"],
        evidence_id=plan["evidence_id"],
        identities=identities,
        request_sha256=digest(request),
        catalog=request["catalog"],
        items=items,
    )
    report = evaluate(snapshot)
    folder = settings.state / "clues"
    folder.mkdir(mode=0o700, exist_ok=True)
    dest = folder / report["id"]
    with TemporaryDirectory(dir=folder) as tmp:
        stage = Path(tmp)
        write(stage / "observations.json", snapshot)
        write(stage / "report.json", report)
        write_text(stage / "index.html", clue_report.render(report))
        _verify_models(items, ocr_data)
        require(clue_candidates.request(targets) == request, "clues request changed")
        _, current, _ = execution.reviewed_preview(settings)
        require(
            current == plan and _identities(root, rows, paths) == identities,
            "preview or sources changed during clues analysis",
        )
        require(not dest.is_symlink(), "unsafe clues destination")
        if dest.exists():
            _replay(settings.state, report["id"])
        else:
            try:
                stage.rename(dest)
            except OSError as exc:
                if exc.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                    raise
                _replay(settings.state, report["id"])
    return _result(report, False)
