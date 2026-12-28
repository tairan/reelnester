"""Project a frozen, unreviewed plan into disjoint units for offline batch review."""

from collections import defaultdict
from pathlib import PurePosixPath as Path

from . import companions, layout
from .catalog import Catalog, fingerprint, work_key
from .resolve import resolve
from .signals import VIDEO, context, disc_members, extract
from .tree import digest, parent, path_key

_CUTS = {
    "director cut": "导演剪辑版",
    "extended": "加长版",
    "final cut": "终极剪辑版",
    "theatrical": "院线版",
    "uncut": "未删减版",
    "nc-17": "NC-17",
}


def _label(media, edition):
    episode = ""
    if media["season"] is not None:
        episode = f"S{media['season']:02}E{media['episode']:02}"
    cut = _CUTS.get(edition, edition)
    return " · ".join(filter(None, (episode, cut))) or "电影"


def _components(active, links):
    """A shared attachment makes all the linked comparisons one action."""
    neighbours = defaultdict(set)
    for left, right in links:
        neighbours[left].add(right)
        neighbours[right].add(left)
    visited = set()
    for start in sorted(active):
        if start in visited:
            continue
        cluster, pending = set(), [start]
        while pending:
            path = pending.pop()
            if path not in cluster:
                cluster.add(path)
                pending.extend(neighbours[path] - cluster)
        visited.update(cluster)
        yield sorted(cluster)


def _versions(rows, bundle, entries, decisions, discs, links):
    """Recover comparisons withdrawn before publication, including unchanged incumbents."""
    quality = bundle.get("quality") is not None
    naming = bundle.get("naming", "")
    if "subtitles" in bundle and not quality:
        incomplete = layout.incomplete_members(rows)
        decisions = {p: d for p, d in decisions.items() if p not in incomplete}
    catalog = Catalog.from_records(bundle["catalog"])
    works, labels, conflicts = {}, {}, set()
    rules = bundle.get("policy", {}).get("rules")
    for group in layout.groups(rows, decisions, catalog, best=quality, naming=naming, rules=rules):
        sample = decisions[group.incoming[0]].media
        cuts = defaultdict(list)
        previous = set(group.incumbents)
        for path in group.members:
            # Without ranking, layout also reserves unverified occupants, including
            # unrelated new videos in the destination. They are not incumbents.
            if (
                path in previous
                and not quality
                and (
                    path in decisions
                    or path in discs
                    or rows[path]["change"] != "unchanged"
                    or not group.root
                    or not layout.canonical_incumbent(path, group.root, *group.slot[1:], naming=naming)
                )
            ):
                continue
            if quality:
                cut = group.edition
            elif path in decisions:
                cut = layout.edition(path, decisions[path].media)
            else:
                cut = layout.archived_edition(path, naming)
            cuts[cut].append(path)
            works[path] = sample
            labels[path] = _label(sample, cut)
        for paths in cuts.values():
            links.extend((paths[0], p) for p in paths[1:])
            if len(paths) > 1 and any(entries[p]["status"] == "review" for p in paths):
                conflicts.update(paths)
    return works, labels, conflicts


def _attachments(rows, entries, decisions, discs, links):
    """Follow confirmed bindings. A tentative link for review never changes a target."""
    subtitles = companions.subtitle_sources(rows, excluded=discs, decisions=decisions)
    stems, shared, external = defaultdict(list), defaultdict(list), defaultdict(list)
    for p, e in entries.items():
        if (
            p in discs
            or e["kind"] != "file"
            or e["status"] == "system"
            or Path(p).suffix.lower() not in VIDEO
        ):
            continue
        stems[parent(p), path_key(Path(p).stem)].append(p)
        if e["status"] in ("move", "keep") and e.get("media"):
            # Match the exact release scope and the confirmed work/season destination.
            dst = e["target"]
            for folder in {parent(p), context(p)[0]}:
                for target in {parent(dst), "/".join(dst.split("/")[:2])}:
                    shared[folder, target].append(p)
    for p, e in entries.items():
        if p in discs or e["kind"] != "file" or e["status"] == "system":
            continue
        if "related" in e and e["related"] is None:
            links.extend((p, owner) for owner in shared[parent(p), parent(e["target"])])
            continue
        source = subtitles.get(p, {})
        if pair := source.get("pair"):
            links.append((p, pair))
        owner = e.get("related") or source.get("owner")
        if not owner and e["status"] == "review":
            # An NFO can contradict its uniquely named video. Keep both pieces of
            # evidence together, even though the planner rejected the attachment.
            item = Path(p)
            ext = item.suffix.lower()
            if ext == ".nfo" or ext in companions._IMAGES:
                matches = [
                    video
                    for stem, _ in companions._names(item.stem, ext)
                    for video in stems.get((parent(p), stem), ())
                ]
                if len(matches) == 1:
                    owner = matches[0]
        if owner:
            links.append((p, owner))
            if source:
                external[owner].append(p)
    return external


def _member(path, entry, item, role, label, external, bundle):
    proof = list(entry.get("evidence") or item.get("evidence", ()))
    for field, name in (("related", "关联视频"), ("winner", "主版来源")):
        if entry.get(field):
            proof.append(name + " " + entry[field])
    if detail := entry.get("disc", {}).get("reason"):
        proof.append(detail)
    if item.get("check"):
        proof.append(item["check"])
    proof.extend("待核对的视频目标 " + dst for dst in item.get("possible_video_targets", ()))
    light = bundle["streams"].get(path) or entry.get("media", {}).get("stream", {})
    probe = (bundle.get("quality") or {}).get("probes", {}).get(path) or light
    for key, name in (
        ("width", "宽度"),
        ("height", "高度"),
        ("codec", "编码"),
        ("seconds", "时长（秒）"),
    ):
        if light.get(key) and key in probe and light[key] != probe[key]:
            proof.append(f"首次探测{name} {light[key]}，版本探测 {probe[key]}")
    return dict(
        source=path,
        target=entry["target"],
        role=role,
        label=label,
        status=entry["status"],
        reason=entry["reason"],
        evidence=list(dict.fromkeys(proof)),
        probe=probe,
        external=sorted(external.get(path, ())),
    )


def build(index, bundle, plan, review):
    """Use only frozen observations and the original planner's paths and dispositions."""
    rows, entries, facts = index["rows"], plan["entries"], bundle["facts"]
    signals = extract(rows, bundle["streams"], orders=facts.get("orders", ()))
    decisions = resolve(signals, facts)
    for p in bundle.get("policy_holds", {}):
        decisions.pop(p, None)
    active = {
        p
        for p, e in entries.items()
        if e["status"] == "review" or p != e["target"] or "media" in e or "related" in e
    }
    links = []
    reserved = disc_members(rows)
    works, labels, conflicts = _versions(rows, bundle, entries, decisions, reserved, links)
    external = _attachments(rows, entries, decisions, reserved, links)
    roles, discs = {}, {}
    for primary, selected in plan.get("selections", {}).items():
        for p in selected["members"]:
            links.append((primary, p))
            roles[p] = "primary" if p == primary else "candidate"
    for p, e in entries.items():
        if disc := e.get("disc"):
            discs[p] = disc
            for source, role in disc["members"].items():
                if entries[source]["kind"] != "file" or entries[source]["status"] == "system":
                    continue
                links.append((p, source))
                roles[source] = "disc"
                if role == "subtitle":
                    external[p].append(source)
        elif p in conflicts:
            roles[p] = "candidate"
        elif e["status"] == "review" and ("冲突" in e["reason"] or "多个候选" in e["reason"]):
            conflicts.add(p)

    # Keep identity independent of display order, translated labels and plan IDs.
    probes = (bundle.get("quality") or {}).get("probes", {})
    groups = []
    for paths in _components(active, links):
        items = []
        for p in paths:
            video = Path(p).suffix.lower() in VIDEO
            role = roles.get(p, "video" if video else "attachment")
            if role == "disc":
                label = "原盘复核项" if p in discs else "随盘文件"
            elif role == "attachment":
                ext = Path(p).suffix.lower()
                label = "外挂字幕" if ext in companions._SUBS else "NFO" if ext == ".nfo" else "附件"
            else:
                label = labels.get(p, entries[p]["reason"])
            items.append(
                _member(p, entries[p], review["items"].get(p, {}), role, label, external, bundle)
            )
        items.sort(
            key=lambda m: (m["role"] == "attachment", m["label"], m["role"] != "primary", m["source"])
        )
        winners = [m["source"] for m in items if m["role"] == "primary"]
        media = next((works[p] for p in paths if p in works), None)
        title = Path(items[0]["source"]).name
        label = "、".join(sorted({labels[p] for p in paths if p in labels})) or items[0]["label"]
        if anchor := next((p for p in paths if p in discs), None):
            kind, label = "disc", "整盘"
            media = discs[anchor].get("work")
            title = Path(discs[anchor]["root"]).name or Path(anchor).name
        elif winners:
            kind = "selection"
        elif conflicts.intersection(paths):
            kind = "conflict"
        elif any(m["status"] == "review" for m in items):
            kind = "review"
        else:
            kind = "single"
        key = "unresolved/" + digest(paths)
        if media:
            key = work_key(media["kind"], media["id"])
            title = f"{media['name']} ({media['year']})"
        groups.append(
            dict(
                id=digest(
                    [
                        [p, fingerprint(rows[p]), entries[p], bundle["streams"].get(p), probes.get(p)]
                        for p in paths
                    ]
                ),
                work_id=key,
                title=title,
                label=label,
                kind=kind,
                primary=winners[0] if len(winners) == 1 else None,
                members=items,
            )
        )
    return sorted(groups, key=lambda g: (g["work_id"], g["label"], g["members"][0]["source"]))
