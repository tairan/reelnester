"""Optional cross-check of disc membership after neighboring resources leave."""

from itertools import combinations, product

from reelnester.projection import project
from reelnester.tree import require
from tests.test_disc_planner import FILES, NFO
from tests.test_planner import build, snapshot

NEIGHBORS = (
    "Other.Movie.2018.mkv",
    "August (2020).iso",
    "August (2020).nfo",
    "movie.nfo",
    "poster.jpg",
    "Aurora (2020).nfo",
    "Extras/Clip.mp4",
    "Disc 1/Other.2018.mp4",
    "Disc 2/VIDEO_TS/VIDEO_TS.IFO",
    "Extras/One/BDMV/index.bdmv",
    "BDMV/extra.iso",
    "Subs/zh.srt",
    "Sample.mp4",
    "Aurora (2020).en.srt",
    "Other.Movie.2018.srt",
)


def check(folder, files):
    index = snapshot(*(f"{folder}/Aurora (2020)/{f}" for f in files))
    for p, row in index["rows"].items():
        if folder == "Shelf" and p.endswith((".jpg", "movie.nfo", ".mkv", ".srt", "Clip.mp4")):
            row["change"] = "unchanged"
        if p.endswith(".nfo"):
            row["nfo"] = NFO.copy() if "August" not in p else dict(NFO, tmdb=113, title="August")
    plan, first = build(index, {})
    again, second = build(project(index, plan), {})
    require(not again["stats"]["proposed_moves"] and not again["create_dirs"], "extra operation")
    old = {e["target"]: e.get("disc", {}).get("members") for e in first["items"].values()}
    new = {p: e.get("disc", {}).get("members") for p, e in second["items"].items()}
    require(old == new, "review membership changed")
    for src, entry in plan["entries"].items():
        if "Other.Movie.2018" in src:
            require(not entry["target"].startswith("Movies/"), "unrelated neighbor was archived")


def main():
    roots = ("_Incoming", "_Review/NeedsIdentification", "Shelf")
    sources = (FILES, ("Aurora (2020).iso", "Aurora (2020).nfo"), ("Aurora (2020).iso",))
    cases = {
        (root, tuple(sorted(set(source + neighbors))))
        for root, source, neighbors in product(roots, sources, combinations(NEIGHBORS, 3))
    }
    for folder, files in sorted(cases):
        try:
            check(folder, files)
        except Exception as exc:
            raise AssertionError((folder, files)) from exc
    print(f"{len(cases)} unique disc scenarios passed")


if __name__ == "__main__":
    main()
