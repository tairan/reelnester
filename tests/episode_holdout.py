"""Score the frozen synthetic holdout. Run with python -m tests.episode_holdout."""

import hashlib
import json
import platform
from collections import defaultdict
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from reelnester import inventory, pipeline
from reelnester.catalog import existing
from reelnester.config import Settings
from reelnester.io import write
from reelnester.providers import Store, cache_name
from reelnester.resolve import resolve
from reelnester.signals import extract
from reelnester.tree import digest
from tests.benchmark import rate
from tests.episode_inputs import AIRINGS, GUIDES, SAMPLES, VERSION, WORKS
from tests.episode_labels import LABELS, TITLES
from tests.test_planner import snapshot

FROZEN = "33240a6bead0c63ca78416747e2dfa8fadefbba19f52ce6ced3eb2d5d3692997"
TIMEOUT = "tmdb unavailable (TimeoutError)"


def verify_fixture():
    data = [[VERSION, WORKS, AIRINGS, GUIDES, SAMPLES], [VERSION, TITLES, LABELS]]
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if hashlib.sha256(raw.encode()).hexdigest() != FROZEN or SAMPLES.keys() != LABELS.keys():
        raise ValueError("holdout differs from the independent freeze")


def provider():
    """Use the same search order for both remakes, even when queried by year."""
    cache = {}
    seasons = defaultdict(list)
    for work, s, n, eid, name, en, day, runtime in AIRINGS:
        seasons[work, s].append(
            dict(
                id=eid,
                season=s,
                episode=n,
                name=name,
                en=en,
                year=day[:4],
                air_date=day,
                runtime=runtime,
            )
        )
    for (work, s), episodes in seasons.items():
        cache["season", work, s] = episodes
    for work, kind, name, original, year, imdb, runtime in WORKS:
        item = dict(id=work, kind=kind, name=name, original=original, year=year)
        counts = {str(s): len(items) for (w, s), items in seasons.items() if w == work}
        cache["detail", kind, work] = dict(
            item, en=original, aliases=[name, original], imdb=imdb, runtime=runtime, seasons=counts
        )
        cache["find", imdb, kind] = [item]
        for term in (name, original):
            for y in ("", year) if kind == "movie" else ("",):
                hits = [
                    dict(id=i, kind=k, name=t, original=en, year=yr)
                    for i, k, t, en, yr, *_ in WORKS
                    if kind == k and term in (t, en)
                ]
                cache["search", kind, term, y, 1] = dict(pages=1, items=hits)
    cache["search", "movie", "Opal Sundial", "2011", 1] = dict(pages=0, items=[])
    return cache


def _store(folder, event):
    errors = {}
    for key, value in provider().items():
        if event == ("network", key[0]):
            errors[key] = TIMEOUT
        elif event != ("miss", key[0]):
            write(folder / cache_name(key), dict(key=list(key), value=value))
    return Store(True, folder, replay_errors=errors)


def _orders(sample):
    # Expand the entire supplied edition guide, never an individual correction.
    edition = sample["guide"]
    if not edition:
        return []
    guide = GUIDES[edition]
    aired = {eid: (s, n) for work, s, n, eid, *_ in AIRINGS if work == guide["work"]}
    rows = []
    for volume, n, eid in guide["rows"]:
        source = str(n) if volume is None else f"S{volume:02}E{n:02}"
        season, episode = aired[eid]
        rows.append({"from": source, "season": season, "episode": episode, "episode_id": eid})
    folder = "/".join(sample["path"].split("/")[:2])
    return [dict(id=guide["work"], folder=folder, order=edition, source=guide["source"], episodes=rows)]


def _index(sample):
    path = sample["path"]
    side = str(PurePosixPath(path).with_suffix(".nfo"))
    index = snapshot(path, *([side] if sample["nfo"] else []), existing=sample["neighbours"])
    if fields := sample["nfo"]:
        root = ET.Element(fields["type"])
        for name, value in fields.items():
            if name != "type":
                tag = name + "id" if name in ("tmdb", "imdb", "tvdb") else name
                ET.SubElement(root, tag).text = str(value)
        index["rows"][side]["nfo"] = inventory._metadata(ET.tostring(root))
        index["scan_id"] = digest(dict(rows=index["rows"], missing=[]))
    return index


def _event(bundle):
    errors = {(q["key"][0], q["error"]) for q in bundle["queries"] if q["error"]}
    if errors == {("search", TIMEOUT)}:
        return "network"
    if errors == {("season", "offline cache miss: season")}:
        return "miss"
    if errors:
        return "unexpected"
    subjects = bundle["facts"]["subjects"].values()
    if any(s["queries"] and not s["results"] and not s["ids"] for s in subjects):
        return "empty"
    return ""


def _observe(sample, state):
    path = sample["path"]
    index = _index(sample)
    streams = {path: dict(seconds=sample["seconds"])} if sample["seconds"] else {}
    store = _store(state / "cache", sample["event"])
    bundle = pipeline._bundle(
        index, streams, existing(index["rows"]), {}, {}, store, False, orders=_orders(sample)
    )
    # An occupied destination can hide a guessed episode in the final plan.
    proposed = resolve(extract(index["rows"], streams), bundle["facts"])[path].media
    first = pipeline.calculate(index, bundle)
    event = _event(bundle)
    entries = first.plan["entries"]
    try:
        replay = pipeline._replay(index, bundle, Settings(state=state))
        stable = first == replay
    except Exception:
        # Keep the initial assignment in M1 even if the replay fails.
        stable = None
    return entries, first.rejections.get(path, {}), event, stable, proposed


def _matches(truth, path, main, side):
    if len(truth.episodes) > 1:
        return False
    kind, name, year = TITLES[truth.work]
    season, number, eid = truth.episodes[0] if truth.episodes else (None, None, None)
    media = dict(
        kind=kind,
        id=truth.work,
        name=name,
        year=year,
        season=season,
        episode=number,
        episode_id=eid,
        version="",
    )
    title = f"{name} ({year})"
    target = f"Movies/{title}/{title}"
    if kind == "tv":
        target = f"TV Shows/{title}/Season {season:02}/{title} - S{season:02}E{number:02}"
    return (
        main["status"] == "move"
        and main["target"] == target + PurePosixPath(path).suffix
        and media.items() <= (main.get("media") or {}).items()
        and (
            side is None
            or side["status"] == "move"
            and side["target"] == target + ".nfo"
            and side.get("related") == path
        )
    )


def _explained(sample, main, side):
    media = main.get("media") or {}
    proof = " ".join(main.get("evidence", []))
    anchors = [f"TMDB {media.get('kind')}/{media.get('id')}", str(media.get("year"))]
    if media.get("kind") == "tv":
        anchors.extend([f"S{media['season']:02}E{media['episode']:02}", str(media["episode_id"])])
    if sample["guide"]:
        anchors.append(GUIDES[sample["guide"]]["source"])
    if sample["nfo"]:
        anchors.append("NFO")
    if sample["seconds"]:
        anchors.append(str(sample["seconds"]))
    return bool(
        main.get("reason")
        and main.get("target")
        and ("片名" in proof or "别名" in proof)
        and all(a in proof for a in anchors)
        and (
            side is None
            or side.get("reason")
            and side.get("evidence")
            and side.get("related") == sample["path"]
        )
    )


def _pending(entries, path, side):
    paths = [path]
    if side is not None:
        paths.append(str(PurePosixPath(path).with_suffix(".nfo")))
    return all(
        entries[p]["status"] == "review"
        and not entries[p].get("media")
        and not entries[p].get("related")
        and entries[p].get("reason")
        and entries[p]["target"] == "_Review/NeedsIdentification/" + p
        for p in paths
    )


def _row(key, sample):
    truth = LABELS[key]
    path = sample["path"]
    row = dict(
        id=key,
        work=truth.work,
        stratum=truth.stratum,
        hold=truth.hold,
        error="",
        automatic=False,
        review=False,
        matched=False,
        covered=False,
        replayed=False,
        explained=False,
        event="",
        stable=None,
        blocked_assignment=False,
    )
    try:
        with TemporaryDirectory() as temp:
            entries, rejected, event, stable, proposed = _observe(sample, Path(temp))
        main = entries[path]
        status = main["status"]
        if status not in {"move", "duplicate", "review", "keep"}:
            raise ValueError("missing decision")
        automatic = bool(status in {"move", "duplicate"} or status == "keep" and main.get("media"))
        row.update(
            automatic=automatic,
            review=status == "review",
            reason=main["reason"],
            rejected=rejected,
            event=event,
            stable=stable,
            target=main["target"],
            evidence=main.get("evidence", []),
            blocked_assignment=status == "review" and proposed is not None,
        )
        side = entries[str(PurePosixPath(path).with_suffix(".nfo"))] if sample["nfo"] else None
        row["matched"] = automatic and _matches(truth, path, main, side)
        row["covered"] = row["matched"] and not truth.hold
        row["explained"] = automatic and _explained(sample, main, side)
        wanted = _pending(entries, path, side) if truth.hold else row["covered"]
        required = (sample["event"] or ("",))[0]
        unavailable = any(
            word in main["reason"] for word in ("未完成", "不可用", "不全", "失败", "缺失")
        )
        event_ok = event == required and (
            not required or unavailable == (required in ("network", "miss"))
        )
        row["replayed"] = bool(stable and wanted and event_ok and not row["blocked_assignment"])
    except Exception as exc:
        # Only publish the type. Exception messages can include local paths.
        row["error"] = type(exc).__name__
    return row


def _summary(rows):
    auto = [r for r in rows if r["automatic"]]
    return dict(
        M1=rate(auto, "matched", ci=True),
        M2=rate(rows, "covered", ci=True),
        M8=rate(rows, "replayed"),
        M9=rate(auto, "explained"),
        counts=dict(
            objects=len(rows),
            automatic=len(auto),
            mismatched=sum(not r["matched"] for r in auto),
            unexpected_auto=sum(bool(r["hold"]) for r in auto),
            expected_review=sum(r["review"] and bool(r["hold"]) for r in rows),
            unresolved=sum(r["review"] and not r["hold"] for r in rows),
            blocked_assignment=sum(r["blocked_assignment"] for r in rows),
            error=sum(bool(r["error"]) or r["stable"] is None for r in rows),
            network=sum(r["event"] == "network" for r in rows),
            miss=sum(r["event"] == "miss" for r in rows),
            empty=sum(r["event"] == "empty" for r in rows),
            unexpected_provider_error=sum(r["event"] == "unexpected" for r in rows),
        ),
    )


def evaluate():
    verify_fixture()
    rows = [_row(key, sample) for key, sample in SAMPLES.items()]

    def group(field):
        return {
            str(k): _summary([r for r in rows if r[field] == k])
            for k in sorted({r[field] for r in rows})
        }

    return dict(
        corpus=VERSION,
        sha256=FROZEN,
        platform=platform.system(),
        python=platform.python_version(),
        summary=_summary(rows),
        works=group("work"),
        strata=group("stratum"),
        objects=rows,
    )


if __name__ == "__main__":
    result = evaluate()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(int(bool(result["summary"]["counts"]["error"])))
