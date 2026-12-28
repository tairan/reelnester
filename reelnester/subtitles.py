"""Opt-in, local-only subtitle evidence. File names nominate owners, timing can only veto."""

import os
import re
import tempfile
from collections import defaultdict
from hashlib import sha256
from pathlib import Path, PurePosixPath

from . import companions, discs, inventory, layout, repository, subtitle_media, subtitle_text
from .catalog import fingerprint
from .signals import TYPES, VIDEO, in_review
from .tree import digest, require, reserved_path

_POLICY = "subtitle-timing-2"
_TEXT_FORMATS = {".srt", ".ass", ".ssa", ".vtt"}
_BLOCK = {
    "unbound",
    "unpaired",
    "changed",
    "language",
    "outside",
    "fixed_offset",
    "drift",
    "different_cut",
}


def _language_conflict(languages, cues):
    """Flag only strong script conflicts. Latin script alone cannot identify a language."""
    if len(languages) != 1 or len(cues) < 6:
        return False
    if languages[0] not in {"en", "es", "de", "fr", "it", "pt", "nl"}:
        return False
    chars = "".join(text for _, _, text in cues)
    east_asian = sum(1 for _ in re.finditer(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", chars))
    return east_asian >= 30 and east_asian * 5 >= sum(map(str.isalpha, chars)) * 4


def _timing(record, cues, video, tracks):
    labels = record["languages"]
    if _language_conflict(labels, cues):
        return dict(status="language", reason="正文以东亚文字为主，与单一西文标签不符")
    if not video or video["status"] != "ok":
        return dict(status="insufficient", reason="缺少可靠的视频时长或可用字幕轨，未验证同步")
    duration = video["duration_ms"]
    outside = record["end_ms"] > duration
    fallback = (
        dict(status="outside", reason="外挂字幕超出视频轨时长")
        if outside
        else dict(status="insufficient", reason="缺少唯一的同语言、同角色内封文字轨，未验证同步")
    )
    if len(labels) != 1:
        return fallback
    matching, others = [], []
    for t in video["tracks"]:
        if t["forced"] != record["forced"] or t["sdh"] != record["sdh"]:
            continue
        language = companions.languages(t["language"].split("-")[0])
        if language == set(labels):
            matching.append(t["index"])
        elif language and t["index"] in tracks:
            others.append(t["index"])
    if len(matching) == 1 and matching[0] in tracks:
        index = matching[0]
        reference = tracks[index]
        if max(end for _, end, _ in reference) <= duration:
            result = subtitle_text.compare(cues, reference)
            if result["status"] != "insufficient":
                if outside and result["status"] == "aligned":
                    return fallback
                return dict(result, reference=index)
            if not outside:
                fallback = dict(result, reference=index)
    # An unrelated same-label track cannot disprove matching dialogue on another language.
    # Different languages can only veto, never supply the offset for an export.
    for index in others:
        other = subtitle_text.compare(cues, tracks[index])
        if other["status"] != "insufficient":
            return dict(
                other,
                status="language",
                reference=index,
                reason="多段相同对白的内外语言标签相互冲突，需人工核实",
            )
    return fallback


def _copy_source(path):
    """Archived names can contain tags inherited from a previous video name."""
    return path.casefold().startswith("_incoming/") or in_review(path)


def language_evidence(path, source):
    """Separate track language evidence from a suffix shared with the video."""
    tags = companions.subtitle_tags(path, source["suffix"])
    labels = companions.languages(tags)
    if len(labels) == 1:
        # Preserve multi-language ambiguity. Never promote a shared video
        # label to evidence for a single-language timing adjustment.
        labels = companions.languages(companions.subtitle_tags(path, source["language_suffix"]))
    return tags, sorted(labels)


def _measure(root, path, row, source, video, tracks, *, native):
    """The second return value is ephemeral, never stored in plans, HTML or SQLite."""
    tags, labels = language_evidence(path, source)
    roles = set(re.split(r"[ ._&+-]", tags.casefold()))
    ext = PurePosixPath(path).suffix.casefold()
    record = dict(
        source,
        fingerprint=fingerprint(row),
        tags=tags,
        languages=labels,
        forced="forced" in roles,
        sdh=bool({"sdh", "cc"} & roles),
        default="default" in roles,
    )
    if ext in companions._PAIR and not source["pair"]:
        return dict(record, status="unpaired"), None
    if not source["owner"]:
        return dict(record, status="unbound"), None
    if video and video["status"] == "changed":
        return dict(record, status="changed", reason="候选视频与快照不一致，需重新扫描"), None
    if ext not in _TEXT_FORMATS:
        return dict(record, status="unsupported", reason="图形或其他字幕格式，仅检查配对与归属"), None
    try:
        data = subtitle_media.read_external(root, path, row, native=native)
    except (OSError, ValueError):
        return dict(record, status="changed", reason="字幕不可读、过大或与快照不一致，需复核"), None
    record["sha256"] = sha256(data).hexdigest()
    try:
        encoding, cues = subtitle_text.parse(data, ext)
    except ValueError as exc:
        return dict(record, status="unsupported", reason=str(exc)), None
    record.update(
        encoding=encoding,
        cue_count=len(cues),
        start_ms=cues[0][0],
        end_ms=max(end for _, end, _ in cues),
    )
    record.update(_timing(record, cues, video, tracks))
    if ext == ".srt" and record["status"] == "fixed_offset":
        if not (_copy_source(path) and _copy_source(record["owner"])):
            record["reason"] += "，已归档，仅供复核，不提供校正副本"
            return record, None
        try:
            corrected = subtitle_text.render_srt(cues, record["offset_ms"], video["duration_ms"])
        except ValueError:
            record["reason"] += "，校正后越界，不能导出"
        else:
            record["copy_sha256"] = sha256(corrected).hexdigest()
            return record, corrected
    return record, None


def collect(index, root: Path, *, native, decisions):
    rows = index["rows"]
    excluded = discs.protected_members(rows, discs.discover(rows))
    incomplete = layout.incomplete_members(rows)

    def visible(p):
        return (
            p not in excluded
            and not reserved_path(p)
            and (p.partition("/")[0] in TYPES or _copy_source(p))
        )

    sources = companions.subtitle_sources(rows, excluded=excluded, decisions=decisions)
    by_video = defaultdict(list)
    for path, source in sources.items():
        if visible(path) and path not in incomplete:
            by_video[source["owner"]].append(path)
    external, videos = {}, {}

    def measure(owner, video, cues):
        for p in by_video.pop(owner, []):
            external[p], _ = _measure(root, p, rows[p], sources[p], video, cues, native=native)

    for path, row in sorted(rows.items()):
        if (
            row["kind"] != "file"
            or row["change"] == "system"
            or PurePosixPath(path).suffix.lower() not in VIDEO
            or not visible(path)
            or path in incomplete
        ):
            continue
        read_cues = any(PurePosixPath(p).suffix.lower() in _TEXT_FORMATS for p in by_video.get(path, ()))
        info, tracks = subtitle_media.inspect_video(root, path, row, native=native, read_cues=read_cues)
        videos[path] = dict(info, fingerprint=fingerprint(row))
        measure(path, info, tracks)
        del tracks
    for owner in sorted(by_video):
        measure(owner, None, {})
    return dict(policy=_POLICY, external=external, videos=videos)


def evaluate(index, observations):
    require(observations["policy"] == _POLICY, "unknown subtitle policy")
    rows = index["rows"]
    for group in ("external", "videos"):
        for path, record in observations[group].items():
            require(
                path in rows and fingerprint(rows[path]) == record["fingerprint"],
                "stale subtitle evidence",
            )
    external = {
        path: dict(record, block=record["status"] in _BLOCK)
        for path, record in observations["external"].items()
    }
    return dict(schema=1, external=external, videos=observations["videos"])


def project(observations, target):
    def mapped(path):
        return target(path) if path else ""

    external = {}
    for path, value in observations["external"].items():
        dst = target(path)
        record = dict(value, owner=mapped(value["owner"]), pair=mapped(value["pair"]))
        if not (_copy_source(dst) and _copy_source(record["owner"])):
            record.pop("copy_sha256", None)
        external[dst] = record
    return dict(
        observations,
        videos={target(p): v for p, v in observations["videos"].items()},
        external=external,
    )


def can_export(record, entries):
    owner = entries.get(record["owner"], {})
    return bool(
        record.get("copy_sha256")
        and _copy_source(record["owner"])
        and record["status"] == "fixed_offset"
        and owner.get("media", {}).get("id")
        and owner["status"] in {"keep", "move", "duplicate"}
    )


def export_copy(settings, plan_id, path):
    """Repeat one explicit, bounded correction against the verified original. No media writes."""
    from .pipeline import verify

    state = settings.check().state
    require((state / "catalog.sqlite").is_file(), "run all with --check-subtitles first")
    with repository.catalog_db(state / "catalog.sqlite") as db:
        report = verify(db, settings, live=True)
        require(report["ok"] and plan_id == report["plan_id"], "stale subtitle preview")
        plan = repository.load_plan(db, plan_id)
        index = inventory.load(db, plan["scan_id"])
    captions = plan.get("subtitles", {})
    record = captions.get("external", {}).get(path)
    require(
        record and _copy_source(path) and can_export(record, plan["entries"]),
        "no verified subtitle offset for this path",
    )
    owner = record["owner"]
    rows = index["rows"]
    root = settings.probe_root or Path(settings.source.root)
    require(not settings.host or settings.probe_root, "SSH probing needs a local probe_root")
    native = not settings.host and str(root) == index["root"]
    info, tracks = subtitle_media.inspect_video(root, owner, rows[owner], native=native)
    require(
        dict(info, fingerprint=fingerprint(rows[owner])) == captions["videos"][owner],
        "video track evidence changed",
    )
    source = {key: record[key] for key in ("owner", "suffix", "language_suffix", "pair", "reason")}
    current, corrected = _measure(root, path, rows[path], source, info, tracks, native=native)
    require(corrected and dict(current, block=True) == record, "subtitle evidence changed")
    folder = state / "subtitle-copies" / plan_id
    require(not folder.is_symlink(), "unsafe subtitle output")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    labels = re.sub(r"[^\w.+-]", "_", record["tags"])[:40]
    destination = folder / f"{digest(path)}.corrected{'.' + labels if labels else ''}.srt"
    # Publish a complete, private document exclusively, even when another output already exists.
    with tempfile.NamedTemporaryFile(dir=folder) as temp:
        temp.write(corrected)
        temp.flush()
        os.link(temp.name, destination)
    return dict(
        ok=True,
        plan_id=plan_id,
        original=path,
        copy=str(destination),
        offset_ms=record["offset_ms"],
        sha256=record["copy_sha256"],
    )
