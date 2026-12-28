"""Fictional media, catalogue and provider availability for episode holdout v1.

Every record starts with a fresh library, except for the specified unchanged
neighbours. The catalogue is shared across records, independent of assignments.
"""

VERSION = "episode-holdout-1"

# ID, kind, local title, original title, release year, IMDb ID, typical minutes.
WORKS = (
    (7831, "movie", "雁桥织历", "Tern Almanac", "1977", "tt96077031", 101),
    (7845, "movie", "雁桥织历", "Tern Almanac", "2024", "tt96077032", 101),
    (8653, "tv", "粉蕊图志", "Pollen Atlas", "2017", "tt96077033", 42),
    (8687, "tv", "琉璃邮戳", "Glass Postmark", "2020", "tt96077034", 42),
)

# Show, season, episode, provider episode ID, local and English titles, air date, minutes.
AIRINGS = (
    (8653, 0, 1, 99172, "雨夜造纸", "Night Paper", "2017-12-09", 18),
    (8653, 0, 2, 99179, "绿铜信箱", "Copper Inbox", "2018-11-24", 24),
    (8653, 1, 1, 99057, "春尺", "Spring Ruler", "2017-05-09", 42),
    (8653, 1, 2, 99018, "弦梯", "String Ladder", "2017-05-16", 42),
    (8653, 1, 3, 99060, "沙漏铃", "Hourglass Bell", "2017-05-23", 42),
    (8653, 2, 1, 99215, "白蝶窗", "Moth Pane", "2018-04-07", 42),
    (8653, 2, 2, 99201, "林边墨", "Grove Ink", "2018-04-14", 42),
    (8653, 2, 3, 99237, "石镜井", "Mirror Well", "2018-04-21", 42),
    (8687, 1, 1, 99362, "三点雾", "Three O'Clock Mist", "2020-01-05", 42),
    (8687, 1, 2, 99364, "蜂巢灯", "Hive Lamp", "2020-01-12", 42),
    (8687, 1, 3, 99367, "纸篷", "Paper Tent", "2020-01-19", 42),
)

# Independent release guides in provider episode IDs. DVD volume one swaps the
# last two entries. The continuous edition inserts a special after season one.
# Rows are (volume or None, release number, provider episode ID).
GUIDES = {
    "dvd": {
        "work": 8653,
        "source": "Synthetic volume booklet A, p. 7",
        "rows": ((1, 1, 99057), (1, 2, 99060), (1, 3, 99018)),
    },
    "absolute": {
        "work": 8653,
        "source": "Synthetic continuous edition listing B, p. 2",
        "rows": (
            (None, 1, 99057),
            (None, 2, 99018),
            (None, 3, 99060),
            (None, 4, 99172),
            (None, 5, 99215),
            (None, 6, 99201),
            (None, 7, 99237),
        ),
    },
}


def clip(path, *, nfo=None, seconds=None, guide=None, event=None, neighbours=()):
    return dict(
        path="_Incoming/" + path,
        nfo=nfo,
        seconds=seconds,
        guide=guide,
        event=event,
        neighbours=neighbours,
    )


SAMPLES = {
    "q01": clip("雁桥织历.Tern.Almanac.1977.mkv"),
    "q02": clip("Tern Almanac (2024)/雁桥织历.2024.mp4"),
    "q03": clip("Tern.Almanac.mkv", seconds=6060),
    "q04": clip(
        "Tern.Almanac.2024.mkv",
        nfo=dict(type="movie", title="雁桥织历", year=2024, tmdb=7845, imdb="tt96077032"),
    ),
    "q05": clip(
        "Tern.Almanac.1977.mp4",
        nfo=dict(type="movie", title="雁桥织历", year=1977, tmdb=7831, imdb="tt96077032"),
    ),
    "q06": clip(
        "雁桥织历.2024.mov",
        nfo=dict(type="movie", title="雁桥织历", year=2024, imdb="tt96077032"),
    ),
    "q07": clip("粉蕊图志/Season 02/Pollen.Atlas.S02E03.mkv", seconds=2520),
    "q08": clip("Pollen Atlas/第二季/粉蕊图志.Pollen.Atlas.第二季第2集.mp4"),
    "q09": clip(
        "粉蕊图志/Season 01/Pollen.Atlas.S01E02.mp4",
        nfo=dict(
            type="episodedetails", showtitle="粉蕊图志", title="弦梯", season=1, episode=2, tmdb=99018
        ),
    ),
    "q10": clip("Pollen Atlas/Season 02/Pollen.Atlas.S01E02.mkv", seconds=2520),
    "q11": clip(
        "琉璃邮戳/Season 01/Glass.Postmark.S01E02.mkv",
        nfo=dict(type="episodedetails", showtitle="琉璃邮戳", season=1, episode=3, tmdb=99367),
    ),
    "q12": clip("粉蕊图志/特别篇/Pollen.Atlas.S00E02.mkv", seconds=1440),
    "q13": clip("Pollen Atlas/Specials/Pollen.Atlas.Special.mkv"),
    "q14": clip("粉蕊图志/Season 01/Pollen.Atlas.S00E01.mp4"),
    "q15": clip("Glass Postmark/Season 01/Glass.Postmark.S01E01-E02.mkv", seconds=5040),
    "q16": clip("粉蕊图志/第二季/粉蕊图志.第2至3集.mkv", seconds=5040),
    "q17": clip("Pollen Atlas/Season 01/Pollen.Atlas.S01E02.DVD.mkv", guide="dvd"),
    "q18": clip("Pollen Atlas/Season 01/Pollen.Atlas.S01E02.DVD.mkv"),
    "q19": clip("Pollen Atlas/Pollen.Atlas.EP005.mkv", guide="absolute"),
    "q20": clip("Pollen Atlas/Pollen.Atlas.EP005.mkv"),
    "q21": clip(
        "琉璃邮戳/Season 01/Glass.Postmark.mkv",
        seconds=2520,
        neighbours=(
            "TV Shows/琉璃邮戳 (2020)/Season 01/琉璃邮戳 (2020) - S01E01.mkv",
            "TV Shows/琉璃邮戳 (2020)/Season 01/琉璃邮戳 (2020) - S01E03.mkv",
        ),
    ),
    "q22": clip("Glass.Postmark.S01E02.mkv", event=("network", "search")),
    "q23": clip("Glass.Postmark.S01E02.mkv", event=("miss", "season")),
    "q24": clip("Opal.Sundial.2011.mp4", event=("empty", "search")),
    "q25": clip("Glass.Postmark.S01E02.mkv"),
    "q26": clip(
        "Pollen Atlas/Season 01/Pollen.Atlas.S01E02.mp4",
        nfo=dict(type="episodedetails", showtitle="粉蕊图志", season=1, episode=2, tmdb=99364),
    ),
    "q27": clip("Pollen Atlas/Season 01/Pollen.Atlas.S01E02.mkv", seconds=1170),
    "q28": clip("琉璃邮戳.Pollen.Atlas.S01E02.mp4"),
}
