"""Compile immutable observations to one complete, non-executable manifest."""

from collections import Counter, defaultdict
from pathlib import PurePosixPath as Path

from . import disc_layout
from .batch_decisions import apply_choices
from .catalog import work_key
from .companions import _PAIR, complete_pairs, release_folder, resolve_companions, subtitle_sources
from .discs import discover
from .layout import component, incomplete_members, preserves_edition, videos
from .naming import check_naming
from .policy_rules import applies, naming_for
from .projection import validate
from .quality import DUPLICATES
from .review import checklist
from .signals import AREA, TYPES, VIDEO, eligible, in_review
from .tree import digest, parent, path_key


def _ancestors(p):
    while p := parent(p):
        yield p


def _conflicts(rows, proposals):
    """Detect collisions as a set. Never let iteration order pick a winner."""
    occupied = {path_key(p): p for p in rows}
    targets = defaultdict(set)
    parents = defaultdict(set)
    bad = set()
    for p, e in proposals.items():
        dst = e["target"]
        if p == dst:
            continue
        key = path_key(dst)
        targets[key].add(p)
        if key in occupied:
            bad.add(p)
        for d in _ancestors(dst):
            key = path_key(d)
            prior = occupied.get(key)
            if prior is not None:
                if prior != d or rows[prior]["kind"] != "dir":
                    bad.add(p)
                break
            parents[key].add((d, p))
    for k, entries in parents.items():
        if k in targets or len({d for d, _ in entries}) > 1:
            bad.update(p for _, p in entries)
            bad.update(targets[k])
    for paths in targets.values():
        if len(paths) > 1:
            bad.update(paths)
    return bad


def _pending(src, why, proof=(), *, stay=False):
    target = src
    evidence = list(proof)
    if not stay and not in_review(src):
        candidate = AREA + "/" + "/".join(component(c, 255) for c in src.split("/"))
        if src.endswith((" ", ".")) or Path(src).suffix != Path(candidate).suffix:
            evidence.append("无法保留原始后缀，原位复核")
        else:
            target = candidate
    return dict(kind="file", status="review", target=target, reason=why, evidence=evidence)


def _protected(path, row):
    system = row["change"] == "system"
    reason = "保留目录、特殊节点或非增量项"
    if system:
        reason = "系统元数据"
    elif row["kind"] == "file" and not in_review(path) and path.casefold().startswith("_review/"):
        if path.casefold().startswith(DUPLICATES.casefold() + "/"):
            reason = "副本区原位保留，本轮未核验主版"
        else:
            reason = "此复核分区不参与自动识别，原位保留"
    return dict(kind=row["kind"], target=path, status="system" if system else "keep", reason=reason)


def _empty_dirs(rows, entries, groups):
    """Classify advisory cleanup candidates without proposing any deletions."""
    now = set()
    after = {d for group in groups for d in group.dirs}
    children = set()
    for p, row in rows.items():
        children.add(parent(p))
        if row["kind"] != "dir" and row["change"] != "system":
            now.update(_ancestors(p))
            after.update(_ancestors(entries[p]["target"]))
    return {
        p: ("after_moves" if p in now else "system_only" if p in children else "empty")
        for p, r in sorted(rows.items())
        if r["kind"] == "dir"
        and r["change"] != "system"
        and p not in after
        and "/" in p
        and p.split("/")[0] in TYPES
    }


def _withdraw(selections, blocked):
    """Withdraw every comparison containing a blocked video."""
    withdrawn = set()
    for primary, group in list(selections.items()):
        if blocked.intersection(group["members"]):
            withdrawn.update(group["members"])
            del selections[primary]
    return withdrawn


def _subtitle_blocks(sources, subtitles):
    """Content evidence may veto an association, never choose another owner."""
    blocked = {}
    for path, check in (subtitles or {}).get("external", {}).items():
        if path not in sources:
            continue
        reason = check.get("reason") or "字幕内容待核实"
        if check.get("owner") != sources[path]["owner"]:
            blocked[path] = "字幕检查与当前视频归属不一致，" + reason
        elif check.get("block"):
            blocked[path] = reason
    for path, reason in list(blocked.items()):
        if partner := sources[path]["pair"]:
            blocked.setdefault(partner, "配对字幕需一起复核，" + reason)
    return blocked


def _attachments(rows, entries, proposals, excluded, sources, blocked, *, shared=None):
    attachments, owners = resolve_companions(
        rows,
        {p: e for p, e in entries.items() if e["kind"] == "file" and Path(p).suffix.lower() in VIDEO},
        excluded=excluded,
        sources=sources,
        blocked=blocked,
        shared=shared,
    )
    conflicts = _conflicts(rows, {**proposals, **attachments})
    safe = {p: e for p, e in attachments.items() if p not in conflicts}
    return complete_pairs(safe, sources), owners


def _assemble(rows, signals, decisions, catalog, quality, discs, subtitles, naming):
    excluded = discs | incomplete_members(rows, subtitles_only=quality is None and subtitles is None)
    sources = subtitle_sources(rows, excluded=discs, decisions=decisions)
    blocks = _subtitle_blocks(sources, subtitles)
    proposals, held, selections = videos(
        rows,
        signals,
        {p: d for p, d in decisions.items() if p not in excluded},
        catalog,
        quality=quality,
        naming=naming,
    )
    bad = _conflicts(rows, proposals)
    rules = (quality or {}).get("rules")
    denied = set()
    if naming or rules:
        invalid = {
            p
            for p, item in proposals.items()
            if item["status"] == "move"
            and (
                preset := naming_for(naming, rules, work_key(item["media"]["kind"], item["media"]["id"]))
            )
            and not preserves_edition(p, item, preset)
        }
        invalid.update(_withdraw(selections, invalid))
        held.update(dict.fromkeys(invalid & decisions.keys(), "命名模板无法完整保留版本或剪辑"))
        bad.update(invalid)
    bad.update(_withdraw(selections, bad))
    for p in bad:
        media = proposals[p]["media"]
        if applies(rules, work_key(media["kind"], media["id"])):
            denied.add(p)
        if p in decisions:
            held.setdefault(p, "文件目标或上级路径冲突")
        del proposals[p]
    entries = {}
    for p, row in sorted(rows.items()):
        if p in excluded and row["kind"] == "file" and eligible(p, row):
            why = (
                "原盘结构整体保留，等待整盘复核" if p in discs else "素材未完成，等待下载结束后重新扫描"
            )
            entries[p] = _pending(p, why, stay=True)
        elif p in proposals:
            entries[p] = proposals[p]
        elif p in held:
            entries[p] = _pending(p, held[p], decisions[p].evidence)
        elif row["kind"] == "file" and eligible(p, row):
            entries[p] = _pending(p, "附件或其他资源缺少唯一关联")
        else:
            entries[p] = _protected(p, row)
    shared = {} if rules else None
    attachments, owners = _attachments(
        rows, entries, proposals, excluded, sources, blocks, shared=shared
    )
    rejected = {owner for p, owner in owners.items() if p not in attachments}
    if rules:
        for path, key in shared.items():
            if path not in attachments and applies(rules, key):
                entries[path]["policy_block"] = "已确认的作品或季附件与目标路径冲突"
                entries[path]["policy_work"] = key
        for owner in rejected:
            item = entries.get(owner, {}).get("media")
            if item and applies(rules, work_key(item["kind"], item["id"])):
                denied.add(owner)
    withdrawn = _withdraw(selections, rejected)
    if withdrawn:
        reason = "版本附件目标或上级路径冲突"
        for p in withdrawn:
            del proposals[p]
            entries[p] = (
                _pending(p, reason, decisions[p].evidence) if p in decisions else _protected(p, rows[p])
            )
        # Work-level artwork also depends on the original set of confirmed videos.
        affected = {p for p, owner in owners.items() if owner in withdrawn}
        attachments, _ = _attachments(rows, entries, proposals, excluded | affected, sources, blocks)
        for p in affected:
            entries[p] = _pending(p, reason)
    entries.update(attachments)
    for p, source in sources.items():
        if p in excluded or entries[p]["status"] != "review":
            continue
        pair = Path(p).suffix.lower() in _PAIR
        if pair or p in blocks:
            why = "IDX/SUB 配对字幕无法安全地一起归档" if source["pair"] else source["reason"]
            check = (subtitles or {}).get("external", {}).get(p, {})
            stay = pair or check.get("status") != "unbound" or bool(source["owner"])
            entries[p] = _pending(p, blocks.get(p, why), (source["reason"],), stay=stay)
        elif not source["owner"]:
            entries[p]["reason"] = source["reason"]
        # An unchanged in-place hold can lose its owner when the video is archived.
        if rows[p]["change"] == "pending":
            entries[p]["target"] = p
    # New arrivals sometimes have the same path as an older review item.
    # Use a stable, distinct review root and preserve the full relative name.
    occupied = {path_key(p) for p in rows}
    occupied.update(path_key(e["target"]) for e in entries.values())
    blocked = any(
        path_key(d) in occupied and rows.get(d, {}).get("kind") != "dir" for d in (AREA, parent(AREA))
    )
    for p in sorted(_conflicts(rows, entries)):
        e = entries[p]
        if e["status"] == "review" and p != e["target"]:
            if blocked:
                e["target"] = p
                e["evidence"].append("复核区路径不可用，原位复核")
                continue
            label = "pending-" + digest(p)[:12]
            prefix = label
            i = 1
            while path_key(f"{AREA}/{prefix}") in occupied:
                i += 1
                prefix = f"{label}-{i}"
            occupied.add(path_key(f"{AREA}/{prefix}"))
            e["target"] = f"{AREA}/{prefix}/" + e["target"][len(AREA) + 1 :]
            e["evidence"].append("复核区同名，按来源路径区分")
    for p in denied:
        entries[p]["policy_block"] = "版本、附件或命名模板与目标路径冲突"
    return entries, selections


def plan_library(
    index,
    signals,
    decisions,
    catalog,
    *,
    evidence_id="",
    quality=None,
    content=None,
    review_hints=None,
    corrections=None,
    works=None,
    orders=(),
    subtitles=None,
    naming="",
    choices=None,
    batch_review=None,
    policy=None,
    feedback=None,
    policy_holds=None,
):
    check_naming(naming)
    rows = index["rows"]
    groups = discover(rows)
    discs = {p for group in groups for p in group.members.keys() | group.guarded}
    rules = policy["rules"] if policy else None
    if rules:
        quality = dict(quality, rules=rules)
    entries, selections = _assemble(
        rows, signals, decisions, catalog, quality, discs | set(policy_holds or ()), subtitles, naming
    )
    # A held release must not lose its folder-bound numbering on the next scan.
    if orders:
        folders = {o["folder"] for o in orders}
        for p, entry in entries.items():
            if entry["status"] == "review" and release_folder(p) in folders and entry["target"] != p:
                entry["target"] = p
                entry["evidence"].append("保留发行目录，原位核对顺序与附件")
    if policy_holds or (rules and rules["preference"] == "original"):
        from . import disc_preference

        disc_dirs = disc_preference.place(
            groups,
            rows,
            entries,
            catalog,
            works or {},
            corrections or {},
            selections,
            rules,
            holds=policy_holds,
            decisions=decisions,
        )
    else:
        disc_dirs = disc_layout.place(groups, rows, entries, catalog, works or {}, corrections or {})
    if choices:
        apply_choices(rows, entries, selections, groups, disc_dirs, choices)
    new_dirs = {
        d
        for p, e in entries.items()
        if p != e["target"]
        for d in _ancestors(e["target"])
        if d not in rows
    }
    for dst in disc_dirs.values():
        new_dirs.add(dst)
        new_dirs.update(d for d in _ancestors(dst) if d not in rows)
    review = checklist(rows, entries, signals, review_hints, corrections=corrections)
    file_counts = Counter(e["status"] for e in entries.values() if e["kind"] == "file")
    video_counts = Counter(entries[p]["status"] for p in signals)
    stats = dict(
        entries=len(rows),
        files=sum(file_counts.values()),
        files_by_status=dict(file_counts),
        proposed_moves=sum(p != e["target"] for p, e in entries.items()),
        video_candidates=len(signals),
        videos_by_status=dict(video_counts),
        create_dirs=len(new_dirs),
        review_reasons=dict(Counter(e["reason"] for e in review.values())),
    )
    plan = dict(
        schema=1,
        mode="dry-run",
        scan_id=index["scan_id"],
        evidence_id=evidence_id,
        stats=stats,
        entries=entries,
        create_dirs=sorted(new_dirs, key=lambda p: (p.count("/"), p)),
        empty_dirs=_empty_dirs(rows, entries, groups),
    )
    if naming:
        plan["naming"] = naming
    if disc_dirs:
        plan["disc_dirs"] = disc_dirs
    if quality is not None:
        plan["selections"] = selections
        stats["version_groups"] = len(selections)
        stats["version_members"] = sum(len(group["members"]) for group in selections.values())
    if content is not None:
        plan["content"] = content
        stats["content_pairs"] = len(content["pairs"])
        stats["content_limited"] = content["limited"]
    if subtitles is not None:
        plan["subtitles"] = subtitles
    if batch_review:
        plan["batch_review"] = batch_review
    if policy:
        plan["policy"] = policy
    if feedback:
        plan["feedback"] = feedback
    validate(index, plan)
    plan["plan_id"] = digest(plan)
    return plan, dict(plan_id=plan["plan_id"], items=review)
