"""Deterministic identity policies. No paths are chosen in this module."""

from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import Any

from .catalog import title_key, work_key, work_titles
from .episodes import Episodes, Fit, Missing
from .orders import applies
from .signals import Signal
from .tree import digest
from .versions import has_marker


@dataclass(frozen=True)
class Decision:
    reason: str
    media: dict[str, Any] | None = None
    evidence: tuple[str, ...] = ()
    rejected: dict[int, str] = field(default_factory=dict)


def _metadata(work, ep=None):
    return dict(
        kind=work["kind"],
        id=work["id"],
        name=work["name"],
        original=work.get("original", ""),
        imdb=work.get("imdb", ""),
        **({"tvdb": work["tvdb"]} if "tvdb" in work else {}),
        aliases=work.get("aliases", []),
        episode_name=ep.name if ep else "",
        episode_en=ep.en if ep else "",
        year=work["year"],
        season=ep.season if ep else None,
        episode=ep.number if ep else None,
        season_size=ep.count if ep else None,
        episode_id=ep.ident if ep else None,
    )


def _crosscheck(subject, work):
    imdb = work["imdb"]
    if not imdb or work["id"] not in subject["external"].get(imdb, []):
        return None
    return next(
        (
            hit
            for hit in subject["web"]
            if hit["imdb"] == imdb
            and title_key(hit["name"]) in work_titles(work)
            and (not hit["year"] or hit["year"] == work["year"])
        ),
        None,
    )


def _title_proof(sig, work, subject):
    """A directory cannot overrule an explicit, incompatible file title."""
    names = work_titles(work)
    matches = [t for t in sig.titles if title_key(t) in names]
    proof = []
    for key, ref in sorted(subject["refs"].items()):
        if title_key(ref["title"]) in names and (
            not ref.get("year") or str(ref["year"]) == work["year"]
        ):
            matches.append(key)
            proof.append(f"别名 {key} → {ref['title']}，{ref['source']}")
    if sig.file_names and not set(sig.file_names).intersection(matches):
        return None, "文件片名与作品信息不一致"
    title_groups = sig.nfo_titles or (sig.required_titles,)
    if any(not set(group).intersection(matches) for group in title_groups if group):
        return None, "同名 NFO 标题冲突"
    if not matches and not sig.nfo_id and not sig.nfo_imdb:
        return None, "未核实片名或别名"
    if matches:
        proof.append("精确片名或已核实别名 " + " / ".join(dict.fromkeys(matches)))
    if sig.nfo_id or sig.nfo_imdb:
        proof.append("同范围作品 NFO 标识一致")
    if work["id"] in subject["local"]:
        proof.append("已整理作品标识一致")
    hit = _crosscheck(subject, work)
    if hit:
        proof.append(f"{hit['source']} 与 TMDB 交叉核实 {hit['imdb']}")
    return proof, ""


def _movie(sig, work, proof, ref):
    if not (sig.year or sig.nfo_id or sig.nfo_imdb or ref):
        return None, "电影缺少年份或权威标识"
    seconds = sig.stream.get("seconds")
    minutes = work["runtime"]
    if ref and ref.get("edition"):
        if not seconds or abs(seconds - ref["minutes"] * 60) > 2 * 60:
            return None, "发行版本片长无法核实"
        proof.append(
            f"{ref['edition']}，实测 {seconds} 秒，发行资料 {ref['minutes']} 分钟，TMDB 默认 {minutes} 分钟"
        )
        return dict(_metadata(work), edition=ref["edition"]), ""
    if seconds and minutes:
        expected = minutes * 60
        if abs(seconds - expected) > max(6 * 60, expected * 8 // 100):
            return None, "影片时长不符，可能为不同剪辑"
        proof.append(f"实测 {seconds} 秒，TMDB {minutes} 分钟")
    return _metadata(work), ""


def _evaluate(sig, work, subject, episodes, ref):
    if not work:
        return None, Missing.WORK
    if sig.nfo_id and sig.nfo_id != work["id"]:
        return None, "作品 NFO 标识冲突"
    for label, expected in (("IMDb", sig.nfo_imdb), ("TVDB", sig.nfo_tvdb)):
        if expected:
            actual = work.get(label.lower())
            if not actual:
                return None, Missing.EXTERNAL
            if expected != actual:
                return None, f"作品 NFO 的 {label} 标识冲突"
    if ref:
        proof = ["文件指纹与复核记录一致", ref["source"]]
    else:
        if sig.year and work["year"] and sig.year != work["year"]:
            return None, "年份与 TMDB 不一致"
        proof, why = _title_proof(sig, work, subject)
        if proof is None:
            return None, why
    if sig.nfo_tvdb:
        proof.append(f"作品 NFO 与 TMDB 外部标识一致，TVDB {sig.nfo_tvdb}")
    if not work["year"]:
        return None, Missing.YEAR
    proof.append(f"TMDB {work['kind']}/{work['id']} · {work['name']} ({work['year']})")
    if work["kind"] == "movie":
        media, why = _movie(sig, work, proof, ref)
    else:
        episode, why = episodes.verify(sig, work, ref)
        if episode is None:
            return None, why
        proof.extend(episode.proof)
        media = _metadata(work, episode)
    if not media:
        return None, why
    # Preserve only the file-specific, corroborated spellings needed to distinguish
    # title words from release labels. Never promote a local alias to a catalog alias.
    if subject and any(has_marker(t) for t in sig.file_names):
        names = work_titles(media)
        extra = sorted(
            name
            for name in _supported_names(sig, work, subject)
            if title_key(name) not in names and has_marker(name)
        )
        if extra:
            media["source_titles"] = extra
    return (media, tuple(proof)), ""


def _reason(rejected):
    reasons = set(rejected.values())
    if len(reasons) == 1:
        return next(iter(reasons))
    for issue in (
        "TMDB 作品详情不可用",
        "TMDB 分集数据不全",
        "分集 NFO 的 TMDB 编号冲突",
        Missing.CONFLICT,
        "分集时长不符",
        "影片时长不符，可能为不同剪辑",
        "季集号超出 TMDB 范围",
        "电影缺少年份或权威标识",
    ):
        if issue in reasons:
            return issue
    return "未找到可核实的唯一作品"


def _reference_matches(subject, work):
    return any(
        title_key(ref["title"]) in work_titles(work) and str(ref.get("year", "")) == work["year"]
        for ref in subject["refs"].values()
    )


def _disambiguate(sig, valid, facts, subject, episodes, rejected):
    """Use all independent titles plus a second source, never a provider's rank."""
    terms = {title_key(t) for t in sig.titles}
    supported = []
    for media, proof in valid:
        work = facts["works"][work_key(media["kind"], media["id"])]
        if not (_crosscheck(subject, work) or _reference_matches(subject, work)):
            continue
        names = terms & work_titles(work)
        others = [facts["works"][work_key(v["kind"], v["id"])] for v, _ in valid if v != media]
        unique_names = len(names) >= 2 and all((terms & work_titles(w)) < names for w in others)
        unique_ref = _reference_matches(subject, work) and not any(
            _reference_matches(subject, w) for w in others
        )
        if unique_names or unique_ref:
            supported.append((media, proof))
        elif (
            media["kind"] == "tv"
            and sig.season is not None
            and not sig.competing_seasons
            and episodes.profile(sig, work, sig.season) is Fit.AGREES
            and all(episodes.profile(sig, w, sig.season) is Fit.CONFLICTS for w in others)
        ):
            supported.append((media, proof))
    if len(supported) != 1:
        return valid
    for media, _ in valid:
        if media != supported[0][0]:
            rejected[media["id"]] = "不具备同等的独立片名与交叉佐证"
    media, proof = supported[0]
    return [(media, proof + ("多候选中仅此项具备完整的独立佐证",))]


def _supported_names(sig, work, subject):
    titles = work_titles(work)
    matched = set()
    for name in sig.file_names:
        ref = subject["refs"].get(name)
        if title_key(name) in titles or (
            ref
            and title_key(ref["title"]) in titles
            and (not ref.get("year") or str(ref["year"]) == work["year"])
        ):
            matched.add(name)
    return matched


def _weaker_title(sig, work, subject, facts):
    """A duration match must not discard a conflicting translation or fuller title."""
    matched = _supported_names(sig, work, subject)
    if not sig.file_names or matched == set(sig.file_names):
        return False
    for ident in subject["ids"]:
        other = facts["works"].get(work_key(sig.kind, ident))
        if other and (not sig.year or other["year"] == sig.year):
            if _supported_names(sig, other, subject) - matched:
                return True
    return False


def _failure(job, error):
    cause = "离线缓存缺失" if error.startswith("offline cache miss") else "检索失败"
    return f"{job[0]} · {cause}"


def _retrieval(subject):
    if not subject["errors"]:
        return None
    failures = sorted({_failure(job, error) for job, error in subject["errors"]})
    remaining = [f"待核候选 TMDB {subject['kind']}/{i}" for i in subject["ids"]]
    return Decision("检索未完成，无法排除其他候选", evidence=tuple(failures + remaining))


def _decide(sig: Signal, facts, episodes, *, nominated=None):
    ref = facts["corrections"].get(sig.path)
    if ref and ref.get("hold"):
        return Decision("复核记录要求保留", evidence=(ref["source"],))
    if sig.blocked or (not ref and sig.conflicts):
        return Decision("、".join(sig.conflicts))
    subject = nominated or facts["subjects"].get(digest(sig.key))
    if not subject and not ref:
        return Decision("缺少检索记录")
    if ref and applies(sig, facts.get("orders", ())):
        return Decision("发行顺序与逐文件更正需分别核实", evidence=(ref["source"],))
    if not ref and (failed := _retrieval(subject)):
        return failed
    direct = ref or sig.nfo_id or sig.nfo_imdb
    if not direct and subject["crowded"]:
        return Decision("同名作品过多，需指定标识")
    kind = ref["kind"] if ref else sig.kind
    ids = [ref["id"]] if ref else subject["ids"]
    if not ids and subject["truncated"]:
        return Decision(
            "检索结果截断，未能核实作品详情",
            evidence=(f"检索返回 {len(subject['results'])} 个不同作品，缺少可入选的唯一标识",),
        )
    if not ids:
        return Decision(
            "未找到可核实的唯一作品",
            evidence=("检索成功，无候选" if subject["queries"] else "没有可查询的片名或编号",),
        )
    rejected = {}
    observations = [ref["source"]] if ref else []
    valid = []
    for ident in ids:
        work = facts["works"].get(work_key(kind, ident))
        result, why = _evaluate(sig, work, subject, episodes, ref)
        if result is None:
            rejected[ident] = why
            if kind == "tv" and work:
                observations.extend(episodes.review_evidence(sig, work, why, ref))
            elif why == "电影缺少年份或权威标识":
                observations.append(f"片名候选 TMDB movie/{ident} · {work['name']} ({work['year']})")
            elif why == "影片时长不符，可能为不同剪辑":
                observations.append(
                    f"TMDB movie/{ident} · {work['name']} ({work['year']})，"
                    f"实测 {sig.stream['seconds']} 秒，TMDB {work['runtime']} 分钟"
                )
        else:
            valid.append(result)
    if not valid:
        return Decision(_reason(rejected), evidence=tuple(observations), rejected=rejected)
    # A learned alias is not independent evidence against a second valid work.
    if len(valid) > 1 and not direct and not nominated:
        valid = _disambiguate(sig, valid, facts, subject, episodes, rejected)
    if len(valid) > 1:
        return Decision(
            "多个候选均符合，需确认版本或年份",
            evidence=tuple(f"TMDB {m['kind']}/{m['id']} · {m['name']} ({m['year']})" for m, _ in valid),
            rejected=rejected,
        )
    media, proof = valid[0]
    work = facts["works"][work_key(kind, media["id"])]
    if not ref and _weaker_title(sig, work, subject, facts):
        return Decision(
            "片名候选存在冲突，需确认发行顺序或版本",
            evidence=(*observations, *proof),
            rejected=rejected,
        )
    if not direct:
        if any(isinstance(v, Missing) for v in rejected.values()):
            return Decision(
                "候选详情不全，无法排除同名作品", evidence=tuple(observations), rejected=rejected
            )
        if subject["truncated"] and not (
            media["id"] in subject["local"]
            or (
                len({title_key(t) for t in sig.titles} & work_titles(work)) >= 2
                and _crosscheck(subject, work)
                and any(
                    r["id"] == work["id"] and work_titles(r) & {title_key(t) for t in sig.titles}
                    for r in subject["results"]
                )
            )
            or _reference_matches(subject, work)
        ):
            return Decision("检索结果截断，缺少独立佐证", rejected=rejected)
    return Decision("已核对复核记录与 TMDB" if ref else "作品与元数据一致", media, proof, rejected)


def resolve(signals, facts, *, feedback=None):
    if feedback:
        from . import feedback_rules

    episodes = Episodes(signals, facts)
    failures = defaultdict(list)
    for job, error in facts.get("unavailable", ()):
        op, first, second = job
        if op == "season":
            failures["tv", first].append(f"候选剧集 tv/{first} S{second:02} · " + _failure(job, error))
        else:
            failures[first, second].append(f"候选作品 {first}/{second} · " + _failure(job, error))
    decisions = {}
    for path, sig in sorted(signals.items()):
        decision = _decide(sig, facts, episodes)
        if (
            feedback
            and feedback["version"] == feedback_rules.VERSION
            and not feedback["blockers"]
            and not decision.media
            and path in feedback["matches"]
            and path not in facts["corrections"]
            and feedback["matches"][path]["episode"] == sig.episode
            and feedback_rules.in_scope(path, feedback["scope"])
        ):
            subject, source = feedback_rules.nomination(sig, facts, feedback)
            if subject:
                trial, _ = feedback_rules.check_match(sig, facts, episodes, feedback, subject)
                if trial:
                    decision = replace(trial, evidence=(source, *trial.evidence))
        kind = facts["corrections"].get(path, {}).get("kind", sig.kind)
        alternatives = tuple(f"TMDB {kind}/{i} · {why}" for i, why in sorted(decision.rejected.items()))
        missing = tuple(
            line
            for i, why in sorted(decision.rejected.items())
            if isinstance(why, Missing)
            for line in failures.get((kind, i), ())
        )
        decisions[path] = replace(
            decision, evidence=sig.provenance + decision.evidence + alternatives + missing
        )
    return decisions
