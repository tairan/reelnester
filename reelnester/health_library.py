"""Library identities and measured upgrade gaps, independent of proposed moves."""

import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from . import arrival_groups, audit, audit_types, batch_review, discs, execution, layout, pipeline
from .catalog import work_key
from .io import check_database, read
from .signals import SKIP_SAMPLE, TYPES, VIDEO
from .tree import require

WIDTHS = {720: 1280, 1080: 1920, 2160: 3840}


def pending(settings):
    """Only a current, reproducible plan can supply the same groups as batch review."""
    folder = settings.state
    database = folder / "catalog.sqlite"
    if not database.is_file() or not (folder / "plan.json").is_file():
        return dict(reason="没有活动预览。运行 all 生成计划后重新检查。", groups=[])
    try:
        check_database(database, "catalog")
        for suffix in ("-journal", "-wal"):
            side = database.with_name(database.name + suffix)
            require(not side.exists() or not side.stat().st_size, "catalog busy")
        uri = database.resolve().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            index, plan, bundle = pipeline.published(db, folder)
            require(index["root"] == settings.source.root, "different library")
            execution.check_inputs(db, settings, index, plan, bundle, reviewing=True)
            report = pipeline.verify(db, settings, live=True, publish=False)
            require(report["ok"] and report["plan_id"] == plan["plan_id"], "stale plan")
            _, _, groups = batch_review._base(index, bundle)
            require(read(folder / "plan.json") == plan, "preview changed")
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RuntimeError):
        return dict(reason="预览与现场不符或无法核验。检查来源和配置后重新运行 all。", groups=[])
    found = []
    for group in groups:
        members = []
        for member in group["members"]:
            path = member["source"]
            entry = plan["entries"][path]
            members.append(dict(source=path, status=entry["status"], reason=entry["reason"]))
        if any(m["status"] == "review" for m in members):
            found.append(dict(title=group["title"], label=group["label"], members=members))
    return dict(reason="", groups=found, plan_id=plan["plan_id"])


def incomplete_media(rows):
    """Use the same download markers in the main library and the quarantine."""
    incomplete = layout.incomplete_members(rows)
    folders = {
        p for p, row in rows.items() if row["kind"] == "dir" and arrival_groups._temporary(p, file=False)
    }
    for path, row in rows.items():
        if row["kind"] != "file" or Path(path).suffix.lower() not in VIDEO:
            continue
        if arrival_groups._temporary(path) or any(str(d) in folders for d in Path(path).parents):
            incomplete.add(path)
    return incomplete


def feature(path):
    return not audit._bonus(path) and not any(SKIP_SAMPLE.search(part) for part in Path(path).parts)


def _identify(scanned, verified, paths, findings, naming, incomplete):
    """Bind ordinary features to confirmed slots and count a verified optical set once."""
    candidates = {}
    unresolved = {}
    for item in findings:
        if item["code"] in {"cross_work", "episode_mismatch", "identity_unknown", "episode_unknown"}:
            if item["path"] in paths:
                unresolved[item["path"]] = item["title"]
    for path in sorted(paths):
        if path in incomplete:
            unresolved[path] = "空文件或下载尚未完成"
            findings.append(
                dict(
                    path=path,
                    code="incomplete_media",
                    risk="P1",
                    title="正片未完成",
                    evidence=["空文件或有未完成标记，不计为已补齐"],
                    advice="等待写入结束并核实片源后重新扫描。",
                )
            )
            continue
        media = verified.get(path)
        if not media:
            unresolved.setdefault(path, "未核实正片归属")
            continue
        if media["kind"] == "tv" and not media["episode_id"]:
            unresolved[path] = "只有集号，缺少完整季表"
            findings.append(
                dict(
                    code="unverified_episode",
                    path=path,
                    risk="P2",
                    title="分集身份未核实",
                    evidence=["编号可以占位，完整分集表尚未确认"],
                    advice="补全离线季表后复查。",
                )
            )
            continue
        cut = layout.edition(path, media) or layout.archived_edition(path, naming)
        candidates[path] = dict(media, edition=cut, disc=False)
    for group in discs.discover(scanned):
        if group.work and incomplete.isdisjoint(group.members):
            candidates[group.anchor] = dict(
                group.work, season=None, episode=None, episode_id=None, edition="", disc=True
            )
        else:
            reason = group.reason or "缺少整盘电影证据"
            unresolved[group.anchor] = reason
            findings.append(
                dict(
                    code="disc_unknown",
                    path=group.anchor,
                    risk="P2",
                    title="整盘归属未核实",
                    evidence=[reason],
                    advice="核实完整盘结构和同盘电影 NFO。",
                )
            )

    aliases = defaultdict(list)
    for path, item in candidates.items():
        item["work"] = work_key(item["kind"], item["id"])
        aliases[scanned[path]["inode"]].append(path)
    for members in aliases.values():
        slots = {
            (
                candidates[p]["work"],
                candidates[p]["season"],
                candidates[p]["episode"],
                candidates[p]["edition"],
            )
            for p in members
        }
        if len(slots) > 1:
            for path in members:
                unresolved[path] = "同一文件存在相互矛盾的归属"
                del candidates[path]
            findings.append(
                dict(
                    code="identity_conflict",
                    path=members[0],
                    risk="P1",
                    title="硬链接归属冲突",
                    evidence=members,
                    advice="逐个核实这些路径对应的实际作品、季集和剪辑。",
                )
            )
    return candidates, [dict(path=p, reason=v) for p, v in sorted(unresolved.items())]


def _titles(items):
    works, episodes = {}, {}
    for path, item in sorted(items.items()):
        key = item["work"]
        title = item["name"]
        works.setdefault(key, dict(work=key, title=title, paths=[]))["paths"].append(path)
        if item["kind"] == "tv":
            season, episode = item["season"], item["episode"]
            slot = (key, season, episode)
            episodes.setdefault(
                slot,
                dict(
                    work=key,
                    title=title,
                    season=season,
                    episode=episode,
                    episode_id=item["episode_id"],
                    paths=[],
                ),
            )["paths"].append(path)
    return list(works.values()), list(episodes.values())


def usable(check):
    return (
        check.get("status") in {"ok", "wrong_resolution", "resolution_unknown"}
        and check["deep"] not in {"failed", "unavailable"}
        and all(check["headers"].get(k) for k in ("width", "height", "seconds"))
    )


def upgrades(report):
    """A complete width or height suffices for a cropped release. Ignore filename claims."""
    items, checks, target = report["identities"], report["checks"], report["target_height"]
    overdue = {i["path"] for i in report["trend"]["unverified"] if i.get("recheck")}
    overdue.update(p for p, check in checks.items() if check["deep"] == "failed")
    for file in report["storage"]["files"]:
        if not overdue.isdisjoint(file["paths"]):
            overdue.update(file["paths"])
    groups, skip, proposals = defaultdict(list), {}, []
    for p in checks:
        if p not in items:
            skip[p] = "附属视频或归属未核实"
    for p, m in items.items():
        if m["disc"]:
            skip[p] = "原盘仅核实结构和作品，不比较单个片段"
        else:
            groups[m["work"], m["season"], m["episode"], m["edition"]].append(p)
    for (work, season, episode, cut), paths in groups.items():
        if not overdue.isdisjoint(paths):
            for p in paths:
                skip[p] = "该版本组此前发现损坏，请重新解码或核实原件后再评估"
            continue
        observed = []
        for p in paths:
            check = checks[p]
            h = check["headers"]
            if not usable(check):
                break
            observed.append((h["width"], h["height"], p))
        if len(observed) != len(paths):
            for p in paths:
                skip[p] = "该版本组存在损坏或缺测，先核实原件和文件头"
            continue
        if any(w >= WIDTHS[target] or h >= target for w, h, _ in observed):
            continue
        w, h, p = max(observed, key=lambda row: row[0] * row[1])
        proposals.append(
            dict(
                work=work,
                title=items[p]["name"],
                season=season,
                episode=episode,
                edition=cut,
                width=w,
                height=h,
                path=p,
                evidence=[f"{len(paths)} 个同剪辑路径均低于 {target}p 档，最高像素数版本实测 {w}×{h}"],
                advice=f"核对裁边和片源，按需补充同剪辑的 {target}p 或更高档版本。",
            )
        )
    return proposals, dict(
        target_height=target, not_measured=[dict(path=p, reason=r) for p, r in sorted(skip.items())]
    )


def inspect(settings, data, as_of, deep, now):
    archive = {p: r for p, r in data["rows"].items() if p.partition("/")[0] in TYPES}
    scanned = {p: dict(row, change="unchanged") for p, row in archive.items()}
    incomplete = incomplete_media(scanned)
    require(incomplete.isdisjoint(deep), "cannot decode an incomplete video")
    verified = {}
    audit_report = audit.assess(
        settings, dict(data, rows=archive), as_of, deep, now, verified=verified, incomplete=incomplete
    )
    findings = [dict(item, advice=audit_types.advice(item)) for item in audit_report["findings"]]
    checks = audit_report["checks"]
    paths = {p for p in checks if feature(p)}
    items, unresolved = _identify(scanned, verified, paths, findings, settings.naming, incomplete)
    works, episodes = _titles(items)
    report = dict(
        works=works,
        episodes=episodes,
        unresolved=unresolved,
        videos=len(paths),
        findings=findings,
        checks=checks,
        identities=items,
        partial=bool(unresolved or audit_report["partial"]),
    )
    return report, paths - incomplete
