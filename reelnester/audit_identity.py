"""Cross-check archived works and count only unambiguous, collected seasons."""

import re
from collections import defaultdict
from datetime import date
from pathlib import PurePosixPath as Path

from .audit_types import finding
from .catalog import title_key, work_titles
from .episodes import Episodes
from .providers import ProviderError
from .research import PAGE_LIMIT
from .signals import TYPES, VIDEO, context
from .tree import path_key, require


def _label(name):
    match = re.match(r"^(.+?)\s+\(([0-9]{4})\)(?:$|[ ._-])", name)
    return match.groups() if match else (name, "")


def _matches(work, title, year):
    return title_key(title) in work_titles(work) and (not year or year == str(work["year"]))


def _search(store, kind, title, year):
    """An incomplete set of cached search pages cannot prove uniqueness."""
    query = (kind, title, year if kind == "movie" else "")
    try:
        first = store.search(*query, 1)
        if first["pages"] > PAGE_LIMIT:
            return
        pages = [first] + [store.search(*query, i) for i in range(2, first["pages"] + 1)]
        hits = [w for page in pages for w in page["items"] if title_key(title) in work_titles(w)]
        if year and any(not w["year"] for w in hits):
            return
        matches = {w["id"] for w in hits if not year or w["year"] == year}
        if len(matches) == 1:
            work = store.detail(kind, matches.pop())
            if _matches(work, title, year):
                return work
    except ProviderError:
        return


def _work(root, videos, nfos, prior, store, has_seasons):
    """Choose the directory identity before considering a possibly foreign file."""
    category, label = root.split("/", 1)
    title, year = _label(label)
    kind = TYPES[category]
    if category == "Anime & Variety" and not has_seasons and all(s.kind == "movie" for s in videos):
        kind = "movie"
    tag = "tvshow" if kind == "tv" else "movie"
    meta = nfos.get(path_key(f"{root}/{tag}.nfo"), {})
    if meta and (meta.get("type") != tag or meta.get("error") or meta.get("conflicts")):
        return
    trusted = {
        old["id"]: old
        for sig in videos
        if (old := prior.get(sig.path)) and old["kind"] == kind and _matches(old, title, year)
    }
    ident = meta.get("tmdb")
    if not ident and len(trusted) == 1:
        ident = next(iter(trusted))
    if ident:
        try:
            work = store.detail(kind, ident)
        except ProviderError:
            # An applied match or a corroborated directory NFO can still identify the work.
            work = trusted.get(ident)
            if not work and year and str(meta.get("year")) == year and meta.get("title"):
                work = dict(meta, kind=kind, name=meta["title"], id=ident, year=year)
    else:
        work = _search(store, kind, title, year)
        if not work:
            ids = {s.nfo_id for s in videos if s.nfo_id and s.kind == kind}
            if len(ids) == 1:
                try:
                    work = store.detail(kind, ids.pop())
                except ProviderError:
                    return
    if not work or not _matches(work, title, year):
        return
    labels = [meta[k] for k in ("title", "originaltitle") if meta.get(k)]
    if labels and all(title_key(t) not in work_titles(work) for t in labels):
        return
    if any(meta.get(k) and str(meta[k]) != str(work.get(k)) for k in ("year", "imdb", "tvdb")):
        return
    return work


def _identity(sig, work, old, store):
    if old and (old["kind"], old["id"]) != (work["kind"], work["id"]):
        return "cross_work", f"已核实记录为 TMDB {old['kind']}/{old['id']}"
    if sig.kind != work["kind"] or "样片或花絮" in sig.flags:
        return "identity_unknown", "文件类型或花絮标记不足以确认归属"
    for key, ident in (("id", sig.nfo_id), ("imdb", sig.nfo_imdb), ("tvdb", sig.nfo_tvdb)):
        if ident and work.get(key) and work[key] != ident:
            return "cross_work", f"作品 NFO {key}={ident}，目录作品 {key}={work[key]}"
        if ident and not work.get(key):
            return "identity_unknown", f"离线详情缺少 {key}，无法核实 NFO 标识"
    if {"同名 NFO 无法核验", "作品 NFO 标识冲突", "NFO 与类型冲突"} & set(sig.flags):
        return "identity_unknown", "同范围 NFO 不可用或标识矛盾"
    _, year = _label(Path(sig.path).stem)
    for group in (sig.file_names, *sig.nfo_titles):
        if not group or any(_matches(work, name, year) for name in group):
            continue
        for name in group:
            other = _search(store, sig.kind, name, year)
            if other and other["id"] != work["id"]:
                return (
                    "cross_work",
                    f"独立检索 {name} ({year}) 唯一命中 TMDB {other['kind']}/{other['id']}",
                )
        return "identity_unknown", "文件或 NFO 片名无法与目录作品交叉核实"
    if "年份冲突" in sig.flags:
        return "identity_unknown", "文件和目录年份不一致"


def _tables(store, work, seasons):
    raw = {}
    ident = work["id"]
    for season in seasons:
        if work.get("seasons", {}).get(str(season)):
            try:
                raw[f"{ident}/{season}"] = store.season(ident, season)
            except ProviderError:
                pass
    index = Episodes({}, dict(seasons=raw, corrections={}))
    tables = {}
    owners = defaultdict(set)
    for season in seasons:
        table = index.seasons.get(f"{ident}/{season}", {})
        count = work.get("seasons", {}).get(str(season))
        if table and len(table) == count and set(table) == set(range(1, count + 1)):
            tables[season] = table
            for item in table.values():
                owners[item["id"]].add(season)
    for claims in owners.values():
        if len(claims) > 1:
            for season in claims:
                tables.pop(season, None)
    return index, tables


def _episode(sig, work, old, index, tables):
    if sig.order or "合并集号" in sig.flags:
        return "episode_unknown", "合并集或发行顺序未核实"
    if sig.competing_seasons or "分集 NFO 编号冲突" in sig.flags or "季目录编号冲突" in sig.flags:
        return "episode_mismatch", "季目录、文件或同名 NFO 编号冲突"
    if sig.season is None or not sig.episode or sig.conflicts:
        return "episode_unknown", "不能确认唯一季集号"
    if old and (old.get("season"), old.get("episode")) != (sig.season, sig.episode):
        return "episode_mismatch", f"已核实记录为第 {old.get('season')} 季第 {old.get('episode')} 集"
    if sig.season in tables:
        episode, why = index.verify(sig, work)
        if not episode:
            return "episode_mismatch", "，".join((why, *index.review_evidence(sig, work, why)))
        if old.get("episode_id") and old["episode_id"] != episode.ident:
            return "episode_mismatch", f"原分集 ID {old['episode_id']}，离线分集 ID {episode.ident}"


def _gap(path, ident, item, as_of):
    raw = item["air_date"]
    try:
        aired = date.fromisoformat(raw)
    except ValueError:
        aired = None
    if not aired or aired.isoformat() != raw or aired == as_of:
        code = "date_unknown"
    else:
        code = "missing_episode" if aired < as_of else "unreleased"
    return finding(
        code,
        path,
        f"TMDB tv/{ident}，分集 ID {item['id']}，季表完整，归档未找到对应视频",
        f"首播日期 {raw or '未知'}，审计截止日 {as_of}",
        work=ident,
        season=item["season"],
        episode=item["episode"],
    )


def inspect(rows, signals, store, as_of, prior, *, excluded=()):
    """Check occupied slots before reporting gaps, even across multiple release folders."""
    require(store.offline, "library audit requires offline metadata")
    videos = defaultdict(list)
    scopes = defaultdict(dict)
    skipped = defaultdict(set)
    # A disc may contain the whole season. It occupies the scope even though its
    # files are deliberately absent from ordinary video and attachment checks.
    discs = defaultdict(set)
    for path in excluded:
        parts = path.split("/", 3)
        if len(parts) >= 3 and parts[0] != "Movies":
            root = "/".join(parts[:2])
            season = context(root + "/" + parts[2] + "/_")[1] if len(parts) == 4 else None
            discs[root].add(season)
    nfos = {}
    issues, expected = [], {}
    for path, row in sorted(rows.items()):
        parts = path.split("/")
        if len(parts) < 3 or parts[0] not in TYPES:
            continue
        root = "/".join(parts[:2])
        if row.get("nfo"):
            key = path_key(path)
            nfos[key] = row["nfo"] if key not in nfos else {"error": "multiple_nfo"}
        if row["kind"] == "dir" and len(parts) == 3 and parts[0] != "Movies":
            _, season = context(path + "/_")
            if season is not None:
                scopes[root][season] = path
        if row["kind"] == "special":
            _, branch = context(path + "/_")
            if branch is not None or not Path(path).suffix or Path(path).suffix.lower() in VIDEO:
                skipped[root].add(branch if branch is not None else context(path)[1])
    for path, sig in sorted(signals.items()):
        parts = path.split("/")
        if len(parts) < 3 or parts[0] not in TYPES:
            issues.append(finding("identity_unknown", path, "缺少作品目录"))
            continue
        root = "/".join(parts[:2])
        videos[root].append(sig)
        if (
            parts[0] != "Movies"
            and sig.kind == "tv"
            and sig.season is not None
            and not sig.competing_seasons
        ):
            scopes[root].setdefault(sig.season, root)

    held, occupied, pending = set(), set(), {}
    for root in sorted(videos.keys() | scopes.keys() | discs.keys()):
        group, places = videos[root], scopes[root]
        work = _work(root, group, nfos, prior, store, places)
        if not work:
            for path in [s.path for s in group] or [root]:
                issues.append(finding("identity_unknown", path, f"{root} 缺少一致且唯一的作品证据"))
            continue
        ident = work["id"]
        proof = f"目录 {root} · TMDB {work['kind']}/{ident}"
        index, tables = _tables(store, work, places)
        if work["kind"] == "tv":
            held.update((ident, s) for s in skipped[root])
            for season in sorted(discs[root], key=lambda s: -1 if s is None else s):
                held.add((ident, season))
                issues.append(
                    finding(
                        "season_unknown",
                        places.get(season, root),
                        proof,
                        "原盘内容未展开，暂停缺集判断",
                        work=ident,
                        season=season,
                    )
                )
        for sig in group:
            path = sig.path
            old = prior.get(path, {})
            conflict = _identity(sig, work, old, store)
            if not conflict and work["kind"] == "tv":
                conflict = _episode(sig, work, old, index, tables)
            if conflict:
                code, reason = conflict
                ctx = dict(work=ident)
                if sig.season is not None and sig.episode:
                    ctx.update(season=sig.season, episode=sig.episode)
                issues.append(finding(code, path, proof, *sig.provenance, reason, **ctx))
                if work["kind"] != "tv":
                    continue
                seasons = {
                    sig.season,
                    *sig.competing_seasons,
                    sig.ep_nfo.get("season"),
                    old.get("season"),
                }
                if "季目录编号冲突" in sig.flags:
                    seasons.update(context(str(p) + "/_")[1] for p in Path(path).parents)
                held.update((ident, s) for s in seasons - {None} or {None})
                continue
            item = work
            if work["kind"] == "tv":
                occupied.add((ident, sig.season, sig.episode))
                item = tables.get(sig.season, {}).get(sig.episode, {})
            seconds = old.get("stream", {}).get("seconds") or item.get("runtime", 0) * 60
            if type(seconds) is int and seconds > 0:
                expected[path] = seconds
        for season, path in places.items():
            if (ident, None) in held or (ident, season) in held:
                continue
            meta = nfos.get(path_key(path + "/season.nfo"), {})
            if (
                season not in tables
                or meta
                and (
                    meta.get("type") != "season"
                    or meta.get("error")
                    or meta.get("conflicts")
                    or meta.get("season", season) != season
                    or meta.get("showtitle")
                    and title_key(meta["showtitle"]) not in work_titles(work)
                )
            ):
                issues.append(
                    finding(
                        "season_unknown",
                        path,
                        proof,
                        "季归属或完整分集表无法核实",
                        work=ident,
                        season=season,
                    )
                )
                held.add((ident, season))
                continue
            pending.setdefault((ident, season), (path, tables[season]))
    for (ident, season), (path, table) in sorted(pending.items()):
        if (ident, None) in held or (ident, season) in held:
            continue
        for number, item in sorted(table.items()):
            if (ident, season, number) not in occupied:
                issues.append(_gap(path, ident, item, as_of))
    return issues, expected
