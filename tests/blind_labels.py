"""Pre-run annotations for the fictional distributor's deliveries, under the default naming policy."""

import re

from .blind_inputs import _catalogue, inputs

_STRATA = {
    "film": "movie",
    "episode": "tv",
    "seasons": "cross-season",
    "misfiled": "season-conflict",
    "remakes": "remake",
    "editions": "cut",
    "bd": "bluray",
    "dvd": "dvd",
    "fragment": "disc-fragment",
    "sample": "sample",
    "extras": "movie-sidecars",
    "episode-extras": "tv-sidecars",
    "shelved-film": "movie-in-place",
    "shelved-tv": "tv-in-place",
}


def _groups(form, works, files):
    if form == "remakes":
        for work in works:
            (path,) = [p for p in files if f"({work['year']})" in p]
            yield work, [path], ""
    elif form == "editions":
        for cut in ("Extended", "Theatrical"):
            (path,) = [p for p in files if f"[{cut}]" in p]
            yield works[0], [path], cut
    elif form == "seasons":
        for path in files:
            yield works[0], [path], ""
    else:
        yield works[0] if works else None, files, ""


def _object(form, work, files, version):
    disc = form in {"bd", "dvd", "fragment"}
    if disc:
        (main,) = [p for p in files if p.endswith(("/BDMV/index.bdmv", "/VIDEO_TS/VIDEO_TS.IFO"))]
    else:
        (main,) = [p for p in files if p.endswith((".mkv", ".mp4", ".m4v", ".avi"))]
    paths = [main, *sorted(p for p in files if p != main)]
    season = episode = None
    if work is not None:
        title = f"{work['name']} ({work['year']})"
        if work["kind"] == "tv":
            # The distributor stamped each master before the receiving clerk filed it.
            ((season_code, episode_code),) = re.findall(r"S(\d{2})E(\d{2})", main)
            season, episode = int(season_code), int(episode_code)

    if form in {"sample", "fragment", "misfiled"}:
        status = "review"
        targets = paths.copy() if disc else [f"_Review/NeedsIdentification/{p}" for p in paths]
    elif form in {"shelved-film", "shelved-tv"}:
        status = "keep"
        targets = paths.copy()
    elif disc:
        status = "move"
        base = main.rsplit("/", 2)[0] + "/"
        targets = [f"Movies/{title}/{p.removeprefix(base)}" for p in paths]
    else:
        status = "move"
        if season is None:
            target = f"Movies/{title}/{title}"
            if version:
                target += f" [{version}]"
        else:
            target = f"TV Shows/{title}/Season {season:02d}/{title} - S{season:02d}E{episode:02d}"
        stem = main.rsplit(".", 1)[0]
        targets = [target + p.removeprefix(stem) for p in paths]

    return dict(
        paths=paths,
        stratum=_STRATA[form],
        supported=form not in {"sample", "fragment"},
        work=work["id"] if work else None,
        season=season,
        episode=episode,
        version=version,
        status=status,
        targets=targets,
        disc=disc,
    )


def labels():
    result = []
    for (form, _, works), scene in zip(_catalogue(), inputs(), strict=True):
        batch = [_object(form, *group) for group in _groups(form, works, scene["files"])]
        result.append(sorted(batch, key=lambda obj: obj["paths"][0]))
    return result
