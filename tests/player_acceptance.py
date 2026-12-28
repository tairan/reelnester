"""Compare four player presets to fixed labels on actual files, without a server."""

import json
import os
import re
import subprocess
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reelnester import demo, execution, pipeline
from reelnester.io import read, write
from reelnester.providers import cache_name
from reelnester.tree import require
from tests.arrivals_acceptance import snapshot
from tests.benchmark import interval

MOVIE = "Blue Observatory (2020)"
SHOW = "Night Ferry (2019)"
PROFILES = {
    "plex-v1": ("{tmdb-902}", "{tmdb-901}", " {edition-%s}"),
    "jellyfin-v1": ("[tmdbid-902]", "[tmdbid-901]", " - %s"),
    "emby-v1": ("[tmdbid=902]", "[tmdbid=901]", " - %s"),
    "kodi-v1": ("{tmdb=902}", "{tmdb=901}", " [%s]"),
}
CASES = (
    ("Blue.Observatory.2020.Theatrical", "Theatrical", None, "blue"),
    ("Blue.Observatory.2020.Extended", "Extended", None, "red"),
    ("Night.Ferry.S00E01", "", 0, "gray"),
    ("Night.Ferry.S01E01", "", 1, "green"),
)


def _sources(base):
    """Create media from colors and silence. IDs only refer to the synthetic cache."""
    root = base / "library"
    incoming = root / "_Incoming"
    incoming.mkdir(parents=True)
    seed = demo.prepare(base / "state")
    cache = seed.state / "cache"
    detail = cache / cache_name(("detail", "tv", 901))
    series = read(detail)
    series["value"]["seasons"]["0"] = 1
    write(detail, series)
    key = ("season", 901, 0)
    episode = read(cache / cache_name(("season", 901, 1)))["value"][0]
    write(cache / cache_name(key), dict(key=key, value=[dict(episode, season=0, id=904, name="Pier")]))
    for name, cut, season, color in CASES:
        seconds = 2400 if season is not None else 5700
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=c={color}:size=160x90:rate=1/10",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=8000:cl=mono",
                "-t",
                str(seconds),
                "-c:v",
                "mpeg4",
                "-c:a",
                "aac",
                "-threads",
                "1",
                str(incoming / (name + ".mkv")),
            ],
            check=True,
            timeout=60,
        )
        subtitle = "1\n00:00:05,000 --> 00:00:07,000\n"
        (incoming / (name + ".en.srt")).write_text(subtitle + "Hello\n", encoding="utf-8")
        if cut == "Extended":
            (incoming / (name + ".fr.forced.srt")).write_text(subtitle + "Bonjour\n", encoding="utf-8")
    return replace(seed, root=str(root), best_version=True)


def _expected(naming):
    film, series, suffix = PROFILES[naming]
    movie = f"{MOVIE} {film}"
    for name, cut, season, _ in CASES:
        if season is None:
            dest = f"Movies/{movie}/{movie}" + suffix % cut
            media = dict(id=902, kind="movie", year="2020", season=None, episode=None, version=cut)
            evidence = [f"TMDB movie/902 · {MOVIE}", f"片源版本标记 {cut}"]
        else:
            code = f"S{season:02}E01"
            dest = f"TV Shows/{SHOW} {series}/Season {season:02}/{SHOW} - {code}"
            episode = 903 if season else 904
            media = dict(id=901, kind="tv", year="2019", season=season, episode=1, episode_id=episode)
            evidence = [f"TMDB tv/901 · {SHOW}", f"{code}，分集 ID {episode}，全季 1 集"]
        extensions = [".mkv", ".en.srt"]
        if cut == "Extended":
            extensions.append(".fr.forced.srt")
        yield f"_Incoming/{name}", dest, extensions, media, evidence


def _check(plan, naming):
    mapping = {}
    require(plan["naming"] == naming, "wrong preset")
    for source, target, extensions, identity, evidence in _expected(naming):
        video = source + ".mkv"
        primary = plan["entries"][video]
        require(identity.items() <= primary["media"].items(), "wrong work, edition or episode")
        require(set(evidence) <= set(primary["evidence"]), "missing decision evidence")
        for suffix in extensions:
            path = source + suffix
            item = plan["entries"][path]
            mapping[path] = target + suffix
            require(item["status"] == "move" and item["target"] == mapping[path], "unexpected target")
            require(item["reason"] and item.get("evidence"), "unexplained decision")
            if suffix != ".mkv":
                require(item["related"] == video, "subtitle attached to wrong release")
    return mapping


def simulated_scan(root, naming):
    """Read player-1 back from disk only. This checks a naming convention, not a server."""
    identifier, edition = {
        "plex-v1": (r"\{tmdb-(\d+)\}", r" \{edition-([^}]+)\}"),
        "jellyfin-v1": (r"\[tmdbid-(\d+)\]", r" - (.+)"),
        "emby-v1": (r"\[tmdbid=(\d+)\]", r" - (.+)"),
        "kodi-v1": (r"\{tmdb=(\d+)\}", r" \[([^\]]+)\]"),
    }[naming]
    records = {}
    for file in sorted(root.rglob("*.mkv")):
        parts = file.relative_to(root).parts
        label = re.fullmatch(r"(.+) \((\d{4})\) " + identifier, parts[1])
        require(label, "unreadable work name")
        title, year, ident = label.groups()
        if parts[0] == "Movies":
            match = re.fullmatch(re.escape(parts[1]) + edition, file.stem)
            require(len(parts) == 3 and match, "unreadable movie edition")
            version = match[1]
        else:
            match = re.search(r" - S(\d+)E(\d+)$", file.stem)
            require(
                parts[0] == "TV Shows" and match and parts[2] == "Season " + match[1],
                "inconsistent episode number",
            )
            version = f"S{match[1]}E{match[2]}"
        key = f"{ident}/{version}"
        require(key not in records, "duplicate edition or episode")
        tracks = sorted(
            side.stem[len(file.stem) + 1 :]
            for side in file.parent.glob("*.srt")
            if side.stem.startswith(file.stem + ".")
        )
        records[key] = [title, year, tracks]
    require(
        records
        == {
            "902/Extended": ["Blue Observatory", "2020", ["en", "fr.forced"]],
            "902/Theatrical": ["Blue Observatory", "2020", ["en"]],
            "901/S00E01": ["Night Ferry", "2019", ["en"]],
            "901/S01E01": ["Night Ferry", "2019", ["en"]],
        },
        "unexpected simulated recognition",
    )
    return records


def stage(base: Path, naming: str) -> Path:
    """Build a new, checked library for optional integration with an isolated player."""
    base = base.resolve()
    require(naming in PROFILES and (not base.exists() or not any(base.iterdir())), "use a fresh folder")
    with patch.dict(os.environ, HOME=str(base)):
        settings = replace(_sources(base), naming=naming)
        root = Path(settings.root)
        before = snapshot(root)
        result = pipeline.run("all", settings)
        require(result["verification"]["ok"] and not result["unavailable"], "failed replay")
        mapping = _check(read(settings.state / "plan.json"), naming)
        proof = execution.run("preflight", settings)
        receipt = execution.run("apply", settings, fingerprint=proof["fingerprint"])
        require(receipt["ok"] and receipt["moved_files"] == len(mapping), "unexpected move count")
        after = snapshot(root)
        require({p for p, node in after.items() if node.digest} == set(mapping.values()), "wrong files")
        for src, dst in mapping.items():
            require(
                after[dst].identity == before[src].identity and after[dst].digest == before[src].digest,
                "file identity or contents changed",
            )
        repeated = pipeline.run("all", replace(settings, baseline_scan=receipt["baseline_scan"]))
        require(
            repeated["verification"]["ok"]
            and not repeated["stats"]["proposed_moves"]
            and not read(settings.state / "plan.json")["create_dirs"]
            and snapshot(root) == after,
            "repeat changed the library",
        )
        return root


def main():
    reports = {}
    for naming in PROFILES:
        with TemporaryDirectory() as temp:
            root = stage(Path(temp), naming)
            records = simulated_scan(root, naming)
            n = len(records)
            reports[naming] = dict(
                M1=[n, n],
                M2=[n, n],
                ci95=interval(n, n),
                M5=[0, 1],
                M9=[n, n],
                files=len([p for p in root.rglob("*") if p.is_file()]),
                simulated=records,
            )
    print(json.dumps(dict(sample="player-1", scope="filesystem", profiles=reports), indent=2))


if __name__ == "__main__":
    main()
