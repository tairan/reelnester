"""Versioned public fixtures. Only the synthetic snapshot and provider data reach the planner."""

from pathlib import Path
from tempfile import TemporaryDirectory

from reelnester import pipeline
from reelnester.catalog import Catalog
from reelnester.config import Settings
from reelnester.io import write
from reelnester.providers import Store, cache_name
from tests.test_planner import snapshot

VERSION = "synthetic-1"


def _batch(split, base, titles, copy_tag):
    remake, show, cuts, local, disc, copies = titles
    # Provider responses are independent of file assignments. Both namesakes are
    # returned even for year-filtered queries, in the same order for both years.
    cache = []

    def seed(key, value):
        cache.append(dict(key=list(key), value=value))

    for name, works in (
        (remake, [(1, "1981"), (2, "2020")]),
        (show, [(3, "2019")]),
        (cuts, [(4, "2021")]),
        (local, [(5, "2022")]),
        (copies, [(6, "2018")]),
    ):
        kind = "tv" if name == show else "movie"
        items = [dict(name=name, original=name, kind=kind, id=base + n, year=y) for n, y in works]
        for item in items:
            year = "" if kind == "tv" else item["year"]
            seed(("search", kind, name, year, 1), dict(pages=1, items=items))
            seasons = {"1": 1, "2": 1} if kind == "tv" else {}
            seed(
                ("detail", kind, item["id"]),
                dict(item, aliases=[], en=name, imdb="", seasons=seasons, runtime=95),
            )
    for season in (1, 2):
        seed(
            ("season", base + 3, season),
            [
                dict(
                    id=base + 10 + season,
                    season=season,
                    episode=1,
                    runtime=40,
                    name="Fog",
                    en="Fog",
                    year="2019",
                    air_date="2019-07-01",
                )
            ],
        )

    objects = []

    def add(
        key, family, stratum, paths, *, work=None, targets=(), version="", status="move", winner=None
    ):
        # The intended archive identity survives a policy hold. Replay instead
        # requires the frozen action and actual destination of every file.
        media = None
        if work:
            ident, year = work
            tv = family == show
            media = dict(
                kind="tv" if tv else "movie",
                id=base + ident,
                name=family,
                year=year,
                season=1 if tv else None,
                episode=1 if tv else None,
                episode_id=base + 11 if tv else None,
                version=version,
            )
        action = "duplicate" if winner else "keep" if paths == targets else "move"
        truth = dict(media=media, targets=list(targets), winner=winner, status=action if work else None)
        expected = dict(status=status, targets=list(targets))
        if status == "review":
            expected["targets"] = [
                p if stratum == "disc" else "_Review/NeedsIdentification/" + p for p in paths
            ]
            expected["reason"] = {
                "disc": "原盘结构整体保留，等待整盘复核",
                "sample": "样片或花絮",
                "wrong-season": "季目录与文件冲突，缺少充分佐证",
            }[stratum]
        objects.append(
            dict(
                id=f"{split}-{key}",
                family=family,
                stratum=stratum,
                paths=paths,
                supported=stratum not in {"disc", "sample"},
                truth=truth,
                expected=expected,
            )
        )

    for year, ident in (("1981", 1), ("2020", 2)):
        label = f"{remake} ({year})"
        target = f"Movies/{label}/{label}.mkv"
        archived = year == "1981"
        add(
            year,
            remake,
            "remake",
            [target if archived else f"_Incoming/{remake}.{year}.mkv"],
            work=(ident, year),
            targets=[target],
            status="keep" if archived else "move",
        )
    add("sample", remake, "sample", [f"_Incoming/{remake}.2020.sample.mkv"], status="review")
    prefix = f"_Incoming/{disc}/"
    members = (
        "BDMV/index.bdmv",
        "BDMV/STREAM/00001.m2ts",
        "BDMV/STREAM/00002.m2ts",
        "CERTIFICATE/id.bdmv",
    )
    add(
        "disc",
        disc,
        "disc",
        [prefix + p for p in members],
        status="review",
    )
    src = f"_Incoming/{show}.S01E01"
    dst = f"TV Shows/{show} (2019)/Season 01/{show} (2019) - S01E01"
    suffixes = [".mkv", ".zh-Hans.forced.srt", ".en.sdh.ass", "-thumb.jpg"]
    add(
        "episode",
        show,
        "attachments",
        [src + s for s in suffixes],
        work=(3, "2019"),
        targets=[dst + s for s in suffixes],
    )
    add(
        "conflict",
        show,
        "wrong-season",
        [f"_Incoming/{show}/Season 02/{show}.S01E01.mp4"],
        work=(3, "2019"),
        targets=[dst + ".mp4"],
        status="review",
    )
    for cut in ("Theatrical", "Extended"):
        add(
            cut.lower(),
            cuts,
            "cuts",
            [f"_Incoming/{cuts}.2021.{cut}.mkv"],
            work=(4, "2021"),
            version=cut,
            targets=[f"Movies/{cuts} (2021)/{cuts} (2021) [{cut}].mkv"],
        )
    add(
        "unicode",
        local,
        "unicode",
        [f"_Incoming/待整理/{local}.2022.mp4"],
        work=(5, "2022"),
        targets=[f"Movies/{local} (2022)/{local} (2022).mp4"],
    )

    probes = {}
    primary = f"_Incoming/{copies}.2018.1080p.mkv"
    for height in (1080, 720):
        version = f"{height}p"
        path = f"_Incoming/{copies}.2018.{version}.mkv"
        probes[path] = dict(
            width=height * 16 // 9,
            height=height,
            seconds=5700,
            codec="h264",
            audio=[dict(codec="aac", channels=2, language="en")],
            subtitles=[],
        )
        root = f"Movies/{copies} (2018)/{copies} (2018) [{version}]"
        target = root + ".mkv" if height == 1080 else f"_Review/Duplicates/{root} [copy-{copy_tag}].mkv"
        add(
            version,
            copies,
            "versions",
            [path],
            work=(6, "2018"),
            version=version,
            targets=[target],
            status="move" if height == 1080 else "duplicate",
            winner=None if height == 1080 else primary,
        )
    index = snapshot(*(p for obj in objects for p in obj["paths"]))
    return dict(
        index=index,
        cache=cache,
        streams=probes,
        quality=dict(policy="best-v1", probes=probes, alignments=[]),
        objects=objects,
    )


def manifest():
    dev = ("Slate Harvest", "Ivory Beacon", "Tidal Loom", "霜月小站", "Rose Quartz", "Linen Gleam")
    holdout = ("Ember Crossing", "Delta Garden", "Amber Fern", "波の手紙", "Lilac Maze", "Fallow Topaz")
    return dict(
        version=VERSION,
        sets={
            "dev": _batch("dev", 100, dev, "f2a3be36d9"),
            "holdout": _batch("holdout", 200, holdout, "ce2871dd09"),
        },
    )


def _matches(obj, entries, expected):
    truth = obj["truth"]
    media = truth["media"]
    first = entries[0]
    if any(e.get("kind") != "file" or e.get("status") != expected["status"] for e in entries):
        return False
    if [e.get("target") for e in entries] != expected["targets"]:
        return False
    if expected["status"] == "review":
        return all(
            not e.get("media") and not e.get("related") and e.get("reason") == expected["reason"]
            for e in entries
        )
    return (
        media is not None
        and all((first.get("media") or {}).get(k) == v for k, v in media.items())
        and first.get("winner") == truth["winner"]
        and all(e.get("related") == obj["paths"][0] for e in entries[1:])
    )


def _explained(obj, entries):
    main = entries[0]
    media = main.get("media") or {}
    proof = main.get("evidence") or []
    truth = obj["truth"]
    if (
        not truth["media"]
        or not truth["media"].keys() <= media.keys()
        or main.get("winner") != truth["winner"]
        or [e.get("target") for e in entries] != truth["targets"]
    ):
        return False
    required = [
        f"精确片名或已核实别名 {media['name']}",
        f"TMDB {media['kind']}/{media['id']} · {media['name']} ({media['year']})",
    ]
    reason = "作品与元数据一致"
    if media["kind"] == "tv":
        if not all(isinstance(media[key], int) for key in ("season", "episode", "episode_id")):
            return False
        code = f"S{media['season']:02}E{media['episode']:02}"
        required.append(f"{code}，分集 ID {media['episode_id']}，全季 1 集")
    if obj["stratum"] == "cuts":
        required.append(f"片源版本标记 {media['version']}")
    if obj["stratum"] == "versions":
        reason = "保留副本，主版按实测画面像素优先" if truth["winner"] else "保留主版，实测画面像素优先"
        required.append("实测画面像素优先")
        if not any(f"分辨率标记 {media['version']}" in line for line in proof):
            return False
    return (
        main.get("reason") == reason
        and all(line in proof for line in required)
        and all(
            e.get("reason") == "关联同名视频"
            and e.get("related") == obj["paths"][0]
            and "视频原名唯一匹配，保留附件类型和语言标记" in (e.get("evidence") or [])
            for e in entries[1:]
        )
    )


def _score(split, obj, first, repeat):
    paths = obj["paths"]
    entries = [first.get(p, {}) for p in paths]
    automatic = any(
        e.get("status") in {"move", "duplicate"} or (e.get("status") == "keep" and e.get("media"))
        for e in entries
    )
    error = any(
        p not in repeat or e.get("status") not in {"move", "duplicate", "review", "keep"}
        for p, e in zip(paths, entries, strict=True)
    )
    expected = obj["expected"]
    correct = automatic and obj["supported"] and _matches(obj, entries, obj["truth"])
    replayed = not error and entries == [repeat[p] for p in paths] and _matches(obj, entries, expected)
    return dict(
        id=obj["id"],
        split=split,
        stratum=obj["stratum"],
        supported=obj["supported"],
        automatic=automatic,
        correct=correct,
        replayed=replayed,
        explained=automatic and _explained(obj, entries),
        error=error,
        review=any(e.get("status") == "review" for e in entries),
        files=len(paths),
    )


def evaluate():
    results = []
    for split, batch in manifest()["sets"].items():
        first, repeat = {}, {}
        try:
            with TemporaryDirectory() as state:
                settings = Settings(state=Path(state))
                cache = settings.state / "cache"
                for entry in batch["cache"]:
                    write(cache / cache_name(tuple(entry["key"])), entry)
                index = batch["index"]
                bundle = pipeline._bundle(
                    index, batch["streams"], Catalog(), {}, {}, Store(True, cache), False
                )
                if any(q["error"] for q in bundle["queries"]):
                    raise ValueError("incomplete synthetic cache")
                bundle["quality"] = batch["quality"]
                first = pipeline.calculate(index, bundle).plan["entries"]
                repeat = pipeline._replay(index, bundle, settings).plan["entries"]
        except Exception:
            # Preserve every denominator and any first-pass decisions. Exception
            # text can contain private absolute paths, so publish only the flag.
            pass
        results.extend(_score(split, obj, first, repeat) for obj in batch["objects"])
    return results
