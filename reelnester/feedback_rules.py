"""Learn one literal, episode-preserving alias from a frozen preview. No I/O."""

import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath as Path

from .catalog import check_references, fingerprint, title_key, work_key, work_titles
from .episodes import Episodes
from .layout import incomplete_members
from .orders import applies
from .resolve import _decide, _evaluate
from .signals import EXTRA_EPISODE, SEASON, VIDEO, extract
from .tree import digest, norm, parent, path_key, require

VERSION = "tv-alias-v2"
_FILENAME = re.compile(r"(.+?)( - |[. _-])S([0-9]{2})E([0-9]{2})")


def _pattern(path):
    item = Path(path)
    match = _FILENAME.fullmatch(item.stem)
    if not match or not int(match[3]) or not int(match[4]) or item.suffix.lower() not in VIDEO:
        return None
    # Preserve punctuation, case and the extension. A parsed search term alone
    # would also match different releases after bracket or release-tag removal.
    if SEASON.search(match[1]) or EXTRA_EPISODE.search(match[1]):
        return None
    label = re.sub("[._ ]+", " ", norm(match[1]))
    return dict(
        folder=parent(path),
        title=label,
        season=int(match[3]),
        pattern=item.stem[:-2] + "{episode:02}" + item.suffix,
    )


def in_scope(path, scope):
    """Check the literal filename scope. The caller binds the inventory separately."""
    if parent(path) != scope["folder"]:
        return False
    parsed = _pattern(path)
    return bool(parsed and all(scope[k] == v for k, v in parsed.items()))


def nomination(sig, facts, rule):
    """Return a file-local search subject, or the reason the alias cannot be used."""
    scope = rule["scope"]
    if sig.flags:
        return None, "、".join(sig.flags)
    if applies(sig, facts.get("orders", ())):
        return None, "发行顺序需另行核实"
    if (
        sig.kind != "tv"
        or sig.file_names != (scope["title"],)
        or sig.season != scope["season"]
        or not sig.episode
        or sig.competing_seasons
    ):
        return None, "原片名或季集编号与适用范围不一致"
    subject = facts["subjects"].get(digest(sig.key))
    if not subject:
        return None, "缺少检索记录"
    work = facts["works"].get(rule["work"])
    if not work or not work["name"] or not work["year"]:
        return None, "缺少已核实的作品、片名或年份"
    # Reject independently retrieved alternatives even if the spelling that
    # motivated this rule was itself why the original resolver rejected them.
    competitors = sorted(set(subject["ids"]) - {work["id"]})
    if competitors:
        labels = [work_key("tv", i) for i in competitors]
        return None, "原检索包含竞争作品 " + "、".join(
            key if key in facts["works"] else key + "（缺少详情）" for key in labels
        )
    if subject["errors"] or subject["crowded"] or subject["truncated"]:
        return None, "检索失败、候选过多或结果截断"
    title = scope["title"]
    existing = subject["refs"].get(title)
    if existing and (
        title_key(existing["title"]) not in work_titles(work)
        or existing.get("year")
        and str(existing["year"]) != work["year"]
    ):
        return None, "原有别名指向不同片名或年份"
    source = f"复核规则 {VERSION} · {rule['work']} · {rule['example']}"
    refs = dict(subject["refs"])
    refs.setdefault(title, dict(title=work["name"], year=work["year"], source=source))
    return dict(subject, refs=refs, ids=sorted({*subject["ids"], work["id"]})), source


def check_match(sig, facts, episodes, rule, subject):
    """Use the same full identity check when proposing and replaying a match."""
    trial = _decide(sig, facts, episodes, nominated=subject)
    media = trial.media
    if not media:
        return None, trial.reason
    if (
        work_key(media["kind"], media["id"]) != rule["work"]
        or media["season"] != rule["scope"]["season"]
        or media["episode"] != sig.episode
    ):
        return None, "核实的作品、季或集号与规则不一致"
    return trial, ""


def _conflict(sig, ref, ident):
    if ref.get("hold"):
        return "人工记录要求保留"
    if (ref.get("kind"), ref.get("id")) != ("tv", ident):
        return "同一范围存在其他作品的更正"
    if (ref.get("season"), ref.get("episode")) != (sig.season, sig.episode):
        return "更正修改了原季集号"
    return ""


def _validate_source(sig, work, entry, subject, episodes):
    # A direct correction bypasses normal year and title tests. Repeat them
    # with only the proposed alias before letting this correction count.
    result, why = _evaluate(sig, work, subject, episodes, None)
    if not result:
        return why
    media = entry.get("media", {})
    if entry["status"] not in ("move", "keep") or any(
        media.get(k) != result[0][k] for k in ("kind", "id", "year", "season", "episode", "episode_id")
    ):
        return "原预览未核实同一作品及分集"
    return ""


def _copies(plan, scope):
    # Only the episode number varies within this exact filename scope.
    # Include measured incumbents even when this scan did not need to resolve them.
    groups = defaultdict(list)
    for path, value in plan.get("content", {}).get("digests", {}).items():
        if in_scope(path, scope) and isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value):
            groups[value].append(path)
    return {p for group in groups.values() if len(group) > 1 for p in group}


def derive(index, bundle, plan, example, exclude, *, inactive=None):
    """Every correction in scope is checked, including holds and dissenting IDs."""
    from . import clues

    rows, facts = index["rows"], bundle["facts"]
    require(index["scan_id"] == bundle["scan_id"] == plan["scan_id"], "different feedback snapshots")
    inactive = inactive or {}
    check_references({}, inactive, rows)
    active = facts["corrections"]
    require(active.keys().isdisjoint(inactive), "ambiguous correction status")
    signals = extract(rows, bundle["streams"], include=inactive, orders=facts.get("orders", ()))
    notes = active | inactive
    require(
        isinstance(example, str) and example in signals and example in active,
        "expected a reviewed episode in this preview",
    )
    seed = notes[example]
    scope = _pattern(example)
    require(
        scope and seed.get("kind") == "tv" and not seed.get("hold"),
        "expected an explicit, reviewed SxxExx episode",
    )
    scope["library"] = digest([index["root"], index["root_inode"], index["baseline_fingerprint"]])
    key = work_key("tv", seed["id"])
    rule = dict(
        version=VERSION,
        scope=scope,
        example=example,
        work=key,
        sources={},
        matches={},
        exceptions={},
        blockers=[],
    )
    members = {p for p in signals if in_scope(p, scope)}
    require(
        isinstance(exclude, dict)
        and exclude.keys() <= members - notes.keys()
        and all(isinstance(v, str) and v.strip() for v in exclude.values()),
        "exclude needs uncorrected files in scope and nonempty reasons",
    )
    copies = _copies(plan, scope)
    episodes = Episodes(signals, facts)
    incomplete = incomplete_members(rows)
    files = [p for p, row in rows.items() if row["kind"] == "file" and Path(p).suffix.lower() in VIDEO]
    inodes = Counter(rows[p]["inode"] for p in files)
    stems = defaultdict(set)
    for p in files:
        if parent(p) == scope["folder"]:
            stems[path_key(Path(p).stem)].add(p)

    def block(code, p, reason):
        rule["blockers"].append(dict(code=code, source=p, reason=reason))

    for p in sorted(members):
        sig, row, entry = signals[p], rows[p], plan["entries"][p]
        subject, detail = nomination(sig, facts, rule)
        why = "" if subject else detail
        siblings = stems[path_key(Path(p).stem)]
        # A different container never supplies a vote, but a dissenting
        # correction on that same original episode cannot be ignored.
        for other in sorted((siblings & notes.keys()) - {p}):
            if conflict := _conflict(sig, notes[other], seed["id"]):
                block("conflict", other, conflict)
        if p in incomplete or clues._temporary(p) or clues._supplement(p):
            why = "未完成素材、样片或花絮"
        elif inodes[row["inode"]] > 1:
            why = "同一物理文件有多条路径"
        elif len(siblings) > 1:
            why = "同一集存在其他容器版本"
        if p in copies:
            why = "同一范围内不同集号的文件具有相同 SHA-256，请复核集号和文件内容"
            block("content", p, why)
            why = exclude.get(p, why)
        elif p in inactive:
            if conflict := _conflict(sig, notes[p], seed["id"]):
                block("conflict", p, conflict)
            why = conflict or why or "原预览未采纳该校正"
        elif p in notes:
            ref = notes[p]
            try:
                check_references({}, {p: ref}, rows)
            except ValueError as error:
                why = str(error)
            else:
                why = _conflict(sig, ref, seed["id"]) or why
            if not why:
                why = _validate_source(sig, facts["works"][key], entry, subject, episodes)
            if why:
                block("conflict", p, why)
            else:
                rule["sources"][p] = dict(ref)
                continue
        elif p in exclude:
            why = exclude[p]
        elif not why:
            if entry["status"] != "review" or _decide(sig, facts, episodes).media:
                why = "原预览已有身份或不参与复核"
            else:
                _, why = check_match(sig, facts, episodes, rule, subject)
        if why:
            rule["exceptions"][p] = dict(fingerprint=fingerprint(row), reason=why, manual=p in exclude)
        else:
            rule["matches"][p] = dict(fingerprint=fingerprint(row), episode=sig.episode)

    if len({ref["episode"] for ref in rule["sources"].values()}) < 2:
        block("insufficient", example, "需至少两个独立文件、两个不同原集号的一致更正")
    return rule
