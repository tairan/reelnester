"""Compare a bounded title nomination with an immutable control and independent labels."""

from pathlib import PurePosixPath as Path

from . import feedback_rules, layout
from .catalog import fingerprint, title_key, work_titles
from .companions import resolve_companions, subtitle_sources
from .planner import _conflicts, _subtitle_blocks
from .policy_compare import _decisions, _matches
from .resolve import Decision, resolve
from .signals import SEASON, VIDEO, _series, code, extract, names
from .tree import parent


def _video(path):
    return Path(path).suffix.lower() in VIDEO


def _numbers(nfo, key, default=None):
    """Duplicate tags are retained as raw claims by the inventory parser."""
    conflict = nfo.get("conflicts", {}).get(key)
    if not conflict:
        return {nfo.get(key, default)}
    values = set()
    for raw in conflict:
        if key in ("season", "episode") and raw[:1].lower() == key[0]:
            raw = raw[1:]
        if raw.isascii() and raw.isdigit() and len(raw) <= 12:
            values.add(int(raw))
    return values


def _same_episode(path, sig, work, titles, season, episodes):
    """Check original path and sidecar pairs separately, even if they disagree."""
    stem = Path(path).stem
    number, episode, cut, _ = code(stem)
    if (
        number == season
        and episode in episodes
        and any(title_key(name) in titles for name in names(stem[:cut]))
    ):
        return True
    if not sig:
        return False
    # An explicit show title in the NFO is meaningful even when the file
    # itself is named after the episode. A parent folder alone is weaker.
    labels = set(sig.file_names or sig.titles)
    if not sig.file_names and sig.outer_season is not None:
        labels.update(names(SEASON.sub(" ", Path(sig.folder).name)))
    for group in sig.nfo_titles:
        labels.update(group)
    if f"tv/{sig.nfo_id}" != work and not any(title_key(t) in titles for t in labels):
        return False
    # Only fill missing sidecar fields. The resolver can otherwise pair
    # a season from the NFO with an unrelated episode from the filename.
    nfo = sig.ep_nfo
    if season in _numbers(nfo, "season", sig.season) and episodes & _numbers(
        nfo, "episode", sig.episode
    ):
        return True
    # Preserve nested season directories even when a nearer directory
    # or a conflicting sidecar supplied the primary season.
    return episode in episodes and season in (number, sig.outer_season, *_series(path)[1])


def _overlap(rows, bundle, base, rule, truth, before, reviewed):
    """Exclude corrections, their observed copies and other cuts of a training episode."""
    inodes = {rows[p]["inode"] for p in reviewed}
    digests = base.get("content", {}).get("digests", {})
    copies = {digests[p] for p in reviewed if p in digests}
    scope = rule["scope"]
    episodes = {source["episode"] for source in rule["sources"].values()}
    episode_ids = {
        m["episode_id"]
        for p in rule["sources"]
        if (m := base["entries"][p].get("media")) and m.get("episode_id")
    }
    signals = extract(rows, bundle["streams"], include=truth, orders=bundle["facts"].get("orders", ()))
    titles = {title_key(scope["title"])}
    if work := bundle["facts"].get("works", {}).get(rule["work"]):
        titles.update(work_titles(work))
    for path, ref in truth.items():
        if path in reviewed or rows[path]["inode"] in inodes or digests.get(path) in copies:
            yield path
            continue
        sig = signals.get(path)
        if sig and episode_ids & _numbers(sig.ep_nfo, "tmdb"):
            yield path
            continue
        identity = ref if "work" in ref else before[path]
        if "work" in identity:
            if (
                identity["work"] == rule["work"]
                and identity.get("season") == scope["season"]
                and identity.get("episode") in episodes
            ):
                yield path
        elif _video(path) and _same_episode(path, sig, rule["work"], titles, scope["season"], episodes):
            yield path


def _category(path, old, new, ref, correct, prior, rule, promoted):
    if not correct:
        if new["status"] == "review":
            return "regression" if prior else "unresolved"
        return "known_error" if new == old else "new_error"
    if path in promoted and "work" in ref:
        return "new_correct"
    if prior:
        if (
            _video(path)
            and not rule["exceptions"].get(path, {}).get("manual")
            and (
                ref.get("status") == "review"
                or "work" in ref
                and (ref["work"], ref["season"]) != (rule["work"], rule["scope"]["season"])
            )
        ):
            return "counterexample"
        return "known_correct"
    return "related_correct" if "related" in ref else "status_only"


def _attachments(rows, candidate):
    """Recheck unique owners, including bindings dropped by destination checks."""
    videos = {p: e for p, e in candidate["entries"].items() if e["kind"] == "file" and _video(p)}
    decisions = {p: Decision("", e["media"]) for p, e in videos.items() if "media" in e}
    sources = subtitle_sources(rows, decisions=decisions)
    blocked = _subtitle_blocks(sources, candidate.get("subtitles"))
    proposals, owners = resolve_companions(
        rows, videos, sources=sources, blocked=blocked, excluded=layout.incomplete_members(rows)
    )
    return proposals, {p: owner for p, owner in owners.items() if p not in blocked}


def compare(index, bundle, base, candidate, rule, truth):
    rows = index["rows"]
    before, after = _decisions(base), _decisions(candidate)
    changes = {
        p: dict(before=before[p], after=after[p]) for p in sorted(before) if before[p] != after[p]
    }
    blockers, labels = {}, {}
    promoted = set()
    matches = rule["matches"]
    scope = rule["scope"]
    reviewed = rule["sources"].keys() | bundle["facts"]["corrections"].keys()
    reviewed.update(candidate.get("feedback", {}).get("inactive_corrections", {}))

    def block(code, source, reason):
        blockers.setdefault((code, source), dict(code=code, source=source, reason=reason))

    # A matching name is only a nomination. A failed identity check can remain
    # pending. A verified identity withdrawn by layout must stop approval.
    pending = [p for p in matches if after[p]["status"] == "review"]
    if pending:
        facts = bundle["facts"]
        signals = extract(rows, bundle["streams"], orders=facts.get("orders", ()))
        decisions = resolve(signals, facts, feedback=rule)
        for path in sorted(pending):
            if decisions[path].media:
                block("destination", path, after[path]["reason"])

    folders = {parent(before[p]["target"]) for p in rule["sources"]}
    conflicts = _conflicts(rows, candidate["entries"]) & changes.keys()
    for path in sorted(conflicts):
        block("destination", path, "文件目标或上级路径冲突")
    for path, pair in changes.items():
        old, new = pair["before"], pair["after"]
        if old["status"] != "review":
            block("regression", path, "已确定的处置发生变化")
        elif _video(path):
            if (
                path not in matches
                or path in rule["exceptions"]
                or path in reviewed
                or not feedback_rules.in_scope(path, scope)
                or matches[path]["fingerprint"] != fingerprint(rows[path])
            ):
                block("scope", path, "改变了候选范围之外或未经提名的视频")
            elif new["status"] == "review" and new["target"] == old["target"]:
                continue
            elif not (
                new.get("primary")
                and new["work"] == rule["work"]
                and new["season"] == scope["season"]
                and new["episode"] == matches[path]["episode"] == code(Path(path).stem)[1]
            ):
                block("identity", path, "候选未保留指定的作品、季或原集号")
            elif folders != {parent(new["target"])} or not layout.preserves_edition(
                path, candidate["entries"][path], candidate.get("naming", "")
            ):
                block("destination", path, "目标目录、分集名或剪辑版与已核实的归属不符")
            elif path not in conflicts:
                promoted.add(path)

    proposals, owners = _attachments(rows, candidate)
    for path, owner in sorted(owners.items()):
        if owner in promoted and (path not in proposals or after[path]["status"] == "review"):
            block("destination", path, "命中视频的唯一附件未能安全归档")
    for path, pair in changes.items():
        if not _video(path):
            owner = pair["after"].get("related")
            if owner not in promoted or owners.get(path) != owner:
                block("owner", path, "附件未唯一关联到本次新核实的视频")
            elif path not in proposals or not _matches(
                pair["after"], {k: proposals[path][k] for k in ("target", "status")}
            ):
                block("destination", path, "附件未随对应视频归档")

    excluded = set(_overlap(rows, bundle, base, rule, truth, before, reviewed))
    for path, ref in sorted(truth.items()):
        old, new = before[path], after[path]
        prior, correct = _matches(old, ref), _matches(new, ref)
        if "work" in ref and path in matches and new.get("primary") and path not in promoted:
            correct = False
        category = _category(path, old, new, ref, correct, prior, rule, promoted)
        if category in ("new_error", "regression"):
            block("truth", path, "新增误配或已正确的处置退化")
        if path in excluded:
            block("overlap", path, "留出标注包含人工校正、训练副本或同一剧集")
            if category not in ("new_error", "regression"):
                category = "excluded"
        labels[path] = dict(before=prior, after=correct, expected=ref, category=category)
    categories = {item["category"] for item in labels.values()}
    if "new_correct" not in categories:
        block("positive", "", "缺少独立标注且新核实的作品、季、集、剪辑版正例")
    if "counterexample" not in categories:
        block("negative", "", "缺少正确保留复核或既有无关作品的独立反例")
    unlabelled = sorted(p for p in matches if p not in truth or labels[p]["category"] == "status_only")
    return dict(changes=changes, labels=labels, unlabelled=unlabelled, blockers=list(blockers.values()))
