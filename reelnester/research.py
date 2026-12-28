"""Bounded, staged acquisition. A frozen bundle can be resolved with no I/O."""

import re
from collections import defaultdict

from .catalog import title_key, work_key, work_titles
from .orders import applies, check_orders, lookup
from .signals import disc_members
from .tree import digest

# Fetch the first page and bound the cost of ambiguous/common names explicitly.
PAGE_LIMIT = 3
DETAIL_LIMIT = 12
INFER_SEASON_LIMIT = 6


def _subjects(signals, catalog, aliases, corrections):
    subjects = {}
    for sig in signals.values():
        if sig.blocked or corrections.get(sig.path, {}).get("hold"):
            continue
        key = digest(sig.key)
        if key in subjects:
            continue
        refs = {name: aliases[name] for name in sig.titles if name in aliases}
        terms = list(dict.fromkeys([*sig.titles, *(ref["title"] for ref in refs.values())]))
        subjects[key] = dict(
            kind=sig.kind,
            terms=terms,
            year=sig.year,
            nfo=sig.nfo_id,
            imdb=sig.nfo_imdb,
            local=catalog.candidates(sig.kind, terms),
            refs=refs,
            web=[],
            ids=[],
            errors=[],
            queries=[],
        )
    return subjects


def _execute(store, jobs):
    """Collect results once. Failure and an empty result are distinct evidence."""
    keys = sorted(set(jobs))
    failed = store.prefetch(keys)
    return {key: getattr(store, key[0])(*key[1:]) for key in keys if key not in failed}, failed


def _consult(store, subjects, requests):
    data, failed = _execute(store, (k for requests_ in requests.values() for k in requests_))
    for key, jobs in requests.items():
        subject = subjects[key]
        for job in sorted(set(jobs)):
            subject["queries"].append(list(job))
            if job in failed:
                subject["errors"].append([list(job), failed[job]])
            else:
                yield key, subject, job, data[job]


def _web(store, subjects):
    requests = {s: [("web", name, q["kind"]) for name in q["terms"]] for s, q in subjects.items()}
    for _, subject, key, items in _consult(store, subjects, requests):
        # Only a public title is sent. The hit itself never authorizes a match.
        for item in items[:3]:
            subject["web"].append(dict(item, term=key[1]))


def _search_jobs(subject):
    kind = subject["kind"]
    year = subject["year"] if kind == "movie" else ""
    for name in subject["terms"]:
        yield ("search", kind, name, year, 1)
    ids = [subject["imdb"]]
    for hit in subject["web"]:
        if not subject["year"] or hit["year"] == subject["year"]:
            if title_key(hit["name"]) == title_key(hit["term"]) or hit is subject["web"][0]:
                ids.append(hit["imdb"])
    for imdb in dict.fromkeys(ids):
        if imdb and re.fullmatch(r"tt[0-9]+", imdb):
            yield ("find", imdb, kind)


def _shortlist(subject):
    terms = {title_key(t) for t in subject["terms"]}
    direct = {i for i in [subject["nfo"], *subject["local"]] if i}
    year = subject["year"]
    exact = set()
    other = []
    for result in subject["results"]:
        if year and result["year"] and result["year"] != year:
            continue
        if terms & work_titles(result):
            exact.add(result["id"])
        else:
            other.append(result["id"])
    found = {i for hits in subject["external"].values() for i in hits}
    # Do not use the truncated ordering to break an identity tie.
    subject["crowded"] = len(direct | exact | found) > DETAIL_LIMIT
    possible = direct | exact | found | set(other)
    subject["truncated"] |= len(possible) > DETAIL_LIMIT
    # Every plausible returned alias is examined within budget. A broad search
    # can only contribute exact or independently identified candidates.
    preferred = list(dict.fromkeys(sorted(direct) + sorted(exact) + sorted(found)))
    subject["ids"] = preferred[:DETAIL_LIMIT] if subject["truncated"] else sorted(possible)


def _search(store, subjects):
    requests = {key: list(_search_jobs(q)) for key, q in subjects.items()}
    more = defaultdict(list)
    for q in subjects.values():
        q.update(results=[], external={}, truncated=False)
    for ref, q, job, data in _consult(store, subjects, requests):
        if job[0] == "find":
            q["external"][job[1]] = [item["id"] for item in data]
        else:
            q["results"].extend(data["items"])
            if data["pages"] > PAGE_LIMIT:
                q["truncated"] = True
            for page in range(2, min(data["pages"], PAGE_LIMIT) + 1):
                more[ref].append((*job[:-1], page))
    for ref, q, job, data in _consult(store, subjects, more):
        q["results"].extend(data["items"])
    for q in subjects.values():
        q["results"] = list({r["id"]: r for r in q["results"]}.values())
        _shortlist(q)


def _seasons(signals, subjects, corrections, works, orders):
    for sig in signals.values():
        ordered = applies(sig, orders)
        if sig.path in corrections:
            review = corrections[sig.path]
            if not ordered and review.get("kind") == "tv":
                yield ("season", review["id"], review["season"])
            continue
        if sig.kind != "tv" or sig.blocked:
            continue
        subject = subjects.get(digest(sig.key))
        if not subject:
            continue
        terms = {title_key(t) for t in subject["terms"]}
        for ident in subject["ids"]:
            work = works.get(work_key("tv", ident))
            if not work:
                continue
            # Include alternate titles and externally cross-referenced candidates.
            if not (
                terms & work_titles(work)
                or ident == sig.nfo_id
                or ident in subject["local"]
                or any(ident in ids for ids in subject["external"].values())
            ):
                continue
            if ordered:
                mapping, _ = lookup(sig, ident, orders)
                if mapping and work["seasons"].get(str(mapping["season"])):
                    yield ("season", ident, mapping["season"])
                continue
            seasons = [int(k) for k, v in work["seasons"].items() if v and int(k) > 0]
            if sig.season is not None:
                # A missing or announced file season must not hide a real folder season.
                for season in sorted({sig.season, *sig.competing_seasons}):
                    if work["seasons"].get(str(season)):
                        yield ("season", ident, season)
            elif sig.episode and len(seasons) <= INFER_SEASON_LIMIT:
                for season in seasons:
                    if work["seasons"][str(season)] >= sig.episode:
                        yield ("season", ident, season)


def active_corrections(signals, corrections, rows=None):
    """Freeze disc notes as local constraints, never as per-clip provider requests."""
    notes = corrections or {}
    active = {p: r for p, r in notes.items() if p in signals and not signals[p].blocked}
    if rows is not None and notes.keys() - active.keys():
        members = disc_members(rows)
        active.update((p, r) for p, r in notes.items() if p in members)
    return active


def acquire(signals, store, catalog, *, aliases=None, corrections=None, web=False, orders=None):
    """The only node allowed to call the provider port. Commands opt into networking separately."""
    if orders is None:
        orders = []
    check_orders(orders)
    aliases = aliases or {}
    corrections = active_corrections(signals, corrections)
    subjects = _subjects(signals, catalog, aliases, corrections)
    if web:
        _web(store, subjects)
    _search(store, subjects)
    jobs = {("detail", s["kind"], ident) for s in subjects.values() for ident in s["ids"]}
    jobs.update(
        ("detail", r["kind"], r["id"])
        for path, r in corrections.items()
        if not r.get("hold") and not applies(signals[path], orders)
    )
    data, failed = _execute(store, jobs)
    works = {work_key(kind, ident): value for (_, kind, ident), value in data.items()}
    episodes, errors = _execute(store, _seasons(signals, subjects, corrections, works, orders))
    failed.update(errors)
    facts = dict(
        subjects=subjects,
        works=works,
        seasons={f"{i}/{s}": v for (_, i, s), v in episodes.items()},
        corrections=corrections,
        unavailable=[[list(k), e] for k, e in sorted(failed.items())],
    )
    if orders:
        facts["orders"] = orders
    return facts
