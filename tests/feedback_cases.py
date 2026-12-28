"""Frozen synthetic inputs and external oracle for the correction feedback workflow."""

from pathlib import PurePosixPath

from tests.benchmark import rate

SERIES = {
    847311: ("Neravell Loom", "2014"),
    847312: ("Quillmere Harbor", "2016"),
    847313: ("Siltrune Index", "2007"),
    847314: ("Cindervane Oar", "2012"),
    847315: ("Meridell Gauge", "2005"),
    847316: ("Tarvoss Map", "2008"),
}
# Counterfactual trials reuse the same files. Only the two independent cohorts count as observations.
COHORTS = {
    "birch": ("折鹤舟志", 847311, 847312, 847313),
    "spruce": ("Avelquill", 847314, 847315, 847316),
}
ADVERSARIAL = (
    "single_mislabel",
    "hardlinked_votes",
    "one_episode_twice",
    "conflicting_works",
    "cross_folder",
    "cross_season",
    "cross_title",
    "renumbered",
    "known_candidate",
    "explicit_year",
    "training_label",
    "physical_leak",
    "logical_leak",
    "status_only",
    "no_counterexample",
)
FOLDER = "_Incoming/北/未整理"
OTHER = "_Incoming/南/未整理"


def identity(work, season, episode):
    return dict(work=f"tv/{work}", season=season, episode=episode, edition="")


def scenario(name):
    alias, work, distractor, control = COHORTS.get(name, COHORTS["birch"])
    if name == "explicit_year":
        alias += ".1997"
    rows = {}
    labels = {}

    def add(
        key,
        number,
        role,
        actual=work,
        *,
        title=alias,
        folder=FOLDER,
        s=1,
        ext=".mkv",
        link=None,
        vote=None,
        vote_episode=None,
        marker="",
        sidecar=None,
    ):
        path = f"{folder}/{title}.S{s:02}E{number:02}{marker}{ext}"
        truth = identity(actual, s, number) if not link else rows[link]["truth"]
        row = dict(path=path, role=role, truth=truth)
        if vote:
            row["vote"] = dict(
                kind="tv",
                id=vote,
                season=s,
                episode=vote_episode or number,
                source=f"合成发行清单 {key}",
            )
        if link:
            row["link"] = rows[link]["path"]
        if sidecar:
            row["sidecar"] = sidecar
        rows[key] = row
        return truth

    add("a", 1, "training", distractor if name == "single_mislabel" else work, vote=work)
    if name != "single_mislabel":
        twice = name == "one_episode_twice"
        add(
            "b",
            1 if twice else 2,
            "training",
            vote=work,
            ext=".mp4" if twice else ".mkv",
            s=2 if name == "cross_season" else 1,
            title=alias + "山" if name == "cross_title" else alias,
            folder=OTHER if name == "cross_folder" else FOLDER,
            vote_episode=7 if name == "renumbered" else None,
            link="a" if name == "hardlinked_votes" else None,
        )
    if name == "conflicting_works":
        add("c", 13, "training", distractor, vote=distractor)
    add("positive", 3, "labelled", link="a" if name == "physical_leak" else None)
    labels["positive"] = identity(work, 1, 3)
    add("outside", 8, "other_parent", distractor, folder=OTHER)
    labels["outside"] = dict(status="review")
    if name == "training_label":
        labels["a"] = rows["a"]["truth"]
    if name == "logical_leak":
        labels["copy"] = add("copy", 1, "overlap", folder=OTHER)
    if name == "status_only":
        labels["positive"] = dict(status="move")
    if name == "no_counterexample":
        del labels["outside"]
    if name in COHORTS:
        add("blind", 4, "unlabelled")
        if name == "birch":
            add("impostor", 5, "indistinguishable", distractor)
        add("season", 6, "other_season", s=2)
        add("title", 7, "other_title", distractor, title=alias + "山")
        add("year", 9, "year", distractor, title=alias + ".1997")
        add("nfo", 10, "nfo", distractor, sidecar=".nfo")
        add("order", 11, "order", marker=".DVD")
        add("regular", 12, "automatic", control, title=SERIES[control][0], sidecar=".en.srt")
    return dict(
        alias=alias,
        rows=rows,
        labels=labels,
        search_hit=distractor if name == "known_candidate" else None,
    )


def corpus():
    """Public recipe. Video placeholders contain their relative path, except hard links."""
    return dict(
        version="feedback-holdout-1",
        series=SERIES,
        seasons=[1, 2],
        count=16,
        cohorts=list(COHORTS),
        tests={name: scenario(name) for name in (*COHORTS, *ADVERSARIAL)},
    )


def destination(truth):
    ident = int(truth["work"][3:])
    title, year = SERIES[ident]
    show = f"{title} ({year})"
    season, number = truth["season"], truth["episode"]
    return f"TV Shows/{show}/Season {season:02}/{show} - S{season:02}E{number:02}.mkv"


def score(case, stage, plan, replay, report=None, confirmed=()):
    """No per-item label, exception or training correction earns an automatic decision."""
    result = []
    objects = scenario(case)["rows"]
    approved = stage in ("misconfirmed", "excepted")
    for key, obj in objects.items():
        p, role, truth = obj["path"], obj["role"], obj["truth"]
        if role == "training":
            continue
        entries = plan["entries"]
        item = entries.get(p, {})
        media = item.get("media") or {}
        ident = int(truth["work"][3:])
        season, number = truth["season"], truth["episode"]
        ep_id = ident * 1000 + season * 100 + number
        title, year = SERIES[ident]
        expected = dict(
            kind="tv", id=ident, name=title, year=year, season=season, episode=number, episode_id=ep_id
        )
        target = destination(truth)
        want_move = key == "regular" or (approved and key in {"positive", "blind"})
        review = item.get("status") == "review"
        moved = item.get("status") in ("move", "keep", "duplicate")
        assigned = (
            item.get("status") == "move"
            and expected.items() <= media.items()
            and not media.get("edition")
            and not media.get("version")
            and item.get("target") == target
        )
        review_path = f"_Review/NeedsIdentification/{p}"
        correct = assigned if want_move else review and not media and item.get("target") == review_path
        proof = "\n".join(item.get("evidence", []))
        explained = bool(
            item.get("reason")
            and item.get("target")
            and PurePosixPath(p).name in proof
            and f"tv/{media.get('id')}" in proof
            and f"分集 ID {media.get('episode_id')}" in proof
        )
        if moved and key != "regular":
            rule = (report or {}).get("rule", {})
            explained &= bool(
                rule.get("version")
                and rule.get("scope")
                and p in rule.get("matches", {})
                and all(s["path"] in rule.get("sources", {}) for s in objects.values() if "vote" in s)
            )
        paths = [p]
        if ext := obj.get("sidecar"):
            side = p[:-4] + ext
            paths.append(side)
            companion = entries.get(side, {})
            if want_move:
                owned = companion.get("related") == p
                explained &= bool(owned and companion.get("reason") and companion.get("target"))
                correct &= (
                    owned
                    and companion.get("target") == target[:-4] + ext
                    and companion.get("status") == "move"
                )
            else:
                correct &= (
                    companion.get("status") == "review"
                    and companion.get("target") == review_path[:-4] + ext
                )
        repeat = all(q in entries and entries[q] == replay["entries"].get(q) for q in paths)
        action = None
        if approved and key == "positive":
            action = "label"
        elif p in confirmed:
            action = "confirm"
        elif stage == "excepted" and key == "impostor":
            action = "exclude"
        manual = action is not None
        automatic = moved and not manual
        result.append(
            dict(
                id=f"{case}/{key}",
                role=role,
                supported=True,
                error=not (review or moved),
                path=p,
                expected=target if want_move else review_path,
                actual=item.get("target"),
                status=item.get("status"),
                work=media.get("id"),
                automatic=automatic,
                manual=manual,
                action=action,
                manual_correct=manual and moved and correct,
                manual_wrong=manual and moved and not correct,
                review=review,
                correct=correct,
                strict=automatic and correct,
                mismatch=moved and not correct,
                repeat=repeat,
                reproduced=repeat and correct,
                explained=explained,
            )
        )
    return result


def metrics(rows):
    automatic = [r for r in rows if r["automatic"]]
    return dict(
        M1=rate(automatic, "correct", ci=True),
        M2=rate(rows, "strict", ci=True),
        M8=rate(rows, "reproduced"),
        M9=rate(automatic, "explained"),
        mismatches=[r["id"] for r in rows if r["mismatch"]],
        counts={
            k: sum(r[k] for r in rows)
            for k in (
                "review",
                "manual",
                "manual_correct",
                "manual_wrong",
                "automatic",
                "repeat",
                "error",
            )
        },
    )
