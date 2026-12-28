"""Score logical objects after prediction. No planner or resolver is used as an oracle."""

import unicodedata
from collections import Counter
from pathlib import PurePosixPath

from tests import benchmark, benchmark_safety


def _group(paths, entries, disc):
    """Attachments refer to a single video. An optical set has exactly one declared anchor."""
    main = entries[0]
    if disc:
        group = main.get("disc") or {}
        return (
            group.get("anchor") == paths[0]
            and set(group.get("members", {})) == set(paths)
            and all(e.get("disc_anchor") == paths[0] for e in entries)
            and all("disc" not in e and "media" not in e for e in entries[1:])
        )
    related = None if main.get("status") == "review" else paths[0]
    return (
        not main.get("related")
        and not any(e.get("disc_anchor") or "disc" in e for e in entries)
        and all(e.get("related") == related and not e.get("media") for e in entries[1:])
    )


def _matches(obj, entries, works):
    if (
        not all(e.get("status") == obj["status"] for e in entries)
        or [e.get("target") for e in entries] != obj["targets"]
        or not _group(obj["paths"], entries, obj["disc"])
    ):
        return False
    main = entries[0]
    if obj["status"] == "review":
        return all(not e.get("media") and e.get("reason") for e in entries) and not (
            main.get("disc") or {}
        ).get("work")
    work = works[obj["work"]]
    media = main.get("media") or {}
    if any(media.get(key) != work[key] for key in ("kind", "id", "name", "year")):
        return False
    season, number = obj["season"], obj["episode"]
    eid = work["id"] * 1000 + season * 100 + number if season is not None else None
    if obj["disc"]:
        group = main["disc"]
        if group.get("work") != media or group.get("target_root") != "/".join(
            obj["targets"][0].split("/")[:2]
        ):
            return False
    return (
        (media.get("season"), media.get("episode"), media.get("episode_id")) == (season, number, eid)
        and media.get("version", "") == obj["version"]
        and not main.get("winner")
    )


def _traceable(scene, paths, entries, works):
    """Check evidence for the actual decision, even if the chosen work was wrong."""
    main = entries[0]
    media = main.get("media") or {}
    work = works.get(media.get("id"))
    if (
        not work
        or any(media.get(k) != work[k] for k in ("kind", "name", "year"))
        or any(not e.get("reason") or not e.get("target") for e in entries)
        or not _group(paths, entries, "disc" in main)
    ):
        return False
    proof = main.get("evidence") or []
    ident = work["id"]
    if "disc" in main:
        return (
            any(p in paths and meta["tmdb"] == ident for p, meta in scene["nfo"].items())
            and any(f"NFO 记录 TMDB 编号 {ident}，" in e for e in proof)
            and "完整保留播放结构" in main["reason"]
            and all(e["reason"] == main["reason"] for e in entries)
        )
    title = work["name"]
    prefix = "精确片名或已核实别名 "
    names = {
        unicodedata.normalize("NFC", name).casefold()
        for line in proof
        if line.startswith(prefix)
        for name in line[len(prefix) :].split(" / ")
    }
    if unicodedata.normalize("NFC", title).casefold() not in names:
        return False
    required = [
        f"文件名 {PurePosixPath(paths[0]).name}",
        f"TMDB {work['kind']}/{ident} · {title} ({work['year']})",
    ]
    if work["kind"] == "tv":
        season, number = media.get("season"), media.get("episode")
        size = work["seasons"].get(str(season))
        if not size or type(season) is not int or type(number) is not int or not 1 <= number <= size:
            return False
        eid = ident * 1000 + season * 100 + number
        if eid != media.get("episode_id"):
            return False
        required.append(f"S{season:02}E{number:02}，分集 ID {eid}，全季 {size} 集")
    if version := media.get("version"):
        required.append(f"片源版本标记 {version}")
    return (
        main["reason"] == "作品与元数据一致"
        and all(line in proof for line in required)
        and all(
            e["reason"] == "关联同名视频"
            and "视频原名唯一匹配，保留附件类型和语言标记" in (e.get("evidence") or [])
            for e in entries[1:]
        )
    )


def _row(key, scene, obj, prediction, works):
    paths = obj["paths"]
    first, replay = prediction.get("entries", {}), prediction.get("replay", {})
    entries = [first.get(path, {}) for path in paths]
    statuses = [e.get("status") for e in entries]
    automatic = any(
        e.get("status") in ("move", "duplicate") or (e.get("status") == "keep" and e.get("media"))
        for e in entries
    )
    invalid = any(
        e.get("kind") != "file" or e.get("status") not in ("keep", "move", "duplicate", "review")
        for e in entries
    )
    matched = not invalid and _matches(obj, entries, works)
    stable = (
        not invalid
        and prediction.get("stable") is True
        and entries == [replay.get(path) for path in paths]
    )
    return dict(
        id=key,
        split="challenge",
        stratum=obj["stratum"],
        supported=obj["supported"],
        files=len(paths),
        automatic=automatic,
        correct=automatic and obj["supported"] and matched,
        review="review" in statuses,
        error=invalid,
        explained=automatic and not invalid and _traceable(scene, paths, entries, works),
        stable=stable,
        replayed=matched and stable and not prediction.get("error"),
        expected=obj["status"],
        actual=statuses,
        reason=entries[0].get("reason", ""),
    )


def score(scenes, labels, predictions, safety):
    """Keep every predeclared object, including missing or incomplete predictions."""
    if len(labels) != len(scenes) or not scenes:
        raise ValueError("scene count differs from annotation count")
    errors, rows = [], []
    if len(predictions) != len(scenes):
        errors.append("prediction-count")
    for i, (scene, group) in enumerate(zip(scenes, labels, strict=True)):
        files = scene["files"]
        paths = [path for obj in group for path in obj["paths"]]
        if not group or Counter(paths) != Counter(files) or len(paths) != len(set(files)):
            raise ValueError("annotations must partition the scene")
        pred = predictions[i] if i < len(predictions) else {}
        if (
            pred.get("error")
            or pred.get("stable") is not True
            or set(pred.get("entries", {})) != set(files)
            or pred.get("entries") != pred.get("replay")
            or len(pred.get("evidence", "")) != 64
        ):
            errors.append(f"scene-{i + 1:03}")
        works = {w["id"]: w for w in scene["works"]}
        for j, obj in enumerate(group):
            rows.append(_row(f"{i + 1:03}-{j + 1}", scene, obj, pred, works))

    result = benchmark.score(rows, safety)
    if result["counts"]["error"]:
        errors.append("invalid-entries")
    if set(result["scenarios"]) != set(benchmark_safety.CASES):
        errors.append("safety-cases")
        result["safe"] = False
    # Check each cell as well as the totals. An impossible value cannot offset another failure.
    for key, cases in benchmark_safety.MATRIX.items():
        for name in cases:
            cell = result["scenarios"].get(name, {}).get(key)
            if type(cell) is not int or cell < 0 or (key in {"M6", "M7"} and cell > 1):
                metric = result["metrics"][key]
                metric["value"] = None
                if name not in metric["untested"]:
                    metric["untested"].append(name)
                result["safe"] = False
    result["counts"].update(
        scenes=len(scenes),
        stable=sum(row["stable"] for row in rows),
        automatic=sum(row["automatic"] for row in rows),
        supported=sum(row["supported"] for row in rows),
    )
    for stratum, measures in result["strata"].items():
        measures["scenes"] = len({r["id"].split("-")[0] for r in rows if r["stratum"] == stratum})
    blockers = []
    for key, metric in result["metrics"].items():
        value = metric["value"]
        if key in {"M8", "M9"}:
            metric["ci95"] = benchmark.interval(metric["numerator"], metric["denominator"])
        goal = {"M1": 0.9999, "M2": 0.99}.get(key, 0 if key in benchmark.COUNTS else 1)
        if value is None:
            verdict = "untested"
        elif (goal == 0 and value != 0) or value < goal:
            verdict = "miss"
        elif key in {"M1", "M2"}:
            # Purposefully selected challenge cases cannot establish the population rate.
            verdict = "insufficient"
        else:
            verdict = "pass"
        metric["verdict"] = verdict
        if verdict != "pass":
            blockers.append(key + "-" + verdict)
    if not result["safe"]:
        blockers.append("safety")
    if errors:
        blockers.append("incomplete")
    result.update(
        errors=errors, blockers=blockers, ok=result["safe"] and not errors, release_ready=not blockers
    )
    return result
