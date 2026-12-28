"""clues-blind-1: public synthetic works. Labels never enter a ReelNester request."""

import hashlib
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from reelnester.providers import cache_name

VERSION = "clues-blind-1"
FONT = Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf")
VOICE = "Samantha"


def work(ident, name, year, *aliases, kind="movie"):
    return dict(
        kind=kind, id=ident, name=name, year=year, aliases=list(aliases), source="Synthetic index v1"
    )


# A common, unordered reference list, including unrelated and near-neighbour titles.
CATALOG = [
    work(457, "Cedar Interval", 2023, "杉木间奏"),
    work(105, "Woven Delta", 1994),
    work(641, "A Cold Sunday", 2012),
    work(930, "Clockwork Fen", 2015),
    work(213, "Copper Yards", 1998, "Prism Route"),
    work(847, "Thistle Meridian", 2001),
    work(442, "Signal Alcove", 1998, "静港信标"),
    work(128, "One Last Letter", 2015),
    work(921, "Umber Chord", 2017, "未闻其声"),
    work(367, "The Red Mountain", 1985),
    work(115, "Pelican Index", 2019),
    work(139, "Dune Meridian", 1993, "The Ninth Span"),
    work(882, "The Winter Garden", 2014),
    work(568, "Amber Sails", 2009),
    work(367, "Vesper Dial", 2007, "夜潮钟盘", kind="tv"),
    work(711, "Salt Mosaic", 2008),
    work(749, "Hidden in the Dark", 2004),
    work(818, "Aster Bank", 2005, "Seven Harbors"),
    work(810, "Aster Bank", 1971),
    work(127, "Violet Chasm", 2016),
    work(614, "Cobalt Maze", 1992, "Blue Paradox"),
    work(275, "Chalk Frontier", 2021),
    work(460, "Ten Quiet Miles", 2020),
    work(552, "Quiet Harbor", 2014, "沿岸手记"),
    work(729, "Painted Spurs", 1982, "Prism Route"),
    work(166, "Forgotten Harbor", 2021, "沿岸手记"),
    work(199, "The Open Window", 1987),
    work(515, "Silver Orchard", 2009),
    work(340, "Echoes of Spring", 2013),
    work(771, "Golden Apples", 2011),
    work(413, "Cliff Archive", 2025),
    work(315, "Silver Orchards", 2020),
    work(410, "Windward Trace", 2003),
    work(602, "Moss Pavilion", 2019),
    work(990, "The Quiet Road", 2001),
    work(539, "Vesper Dial", 2010),
    work(157, "Parchment Trail", 1999),
    work(626, "Jasmine Quarry", 2002),
    work(456, "Cloud Dial", 2024, "Island Clocks"),
    work(566, "Rust Circuit", 2018),
    work(261, "Amber Tail", 1991),
    work(725, "Chalk Coast", 2018),
    work(161, "The Last Winter", 1997),
    work(311, "A Second Chance", 2005),
    work(674, "Water and Fire", 2007),
    work(174, "Vermilion Maps", 2014),
    work(143, "Summer Bells", 2019),
    work(277, "Lantern Marsh", 1981),
    work(733, "Frost Junction", 2022),
    work(923, "Distant Ember", 2001),
    work(890, "Slate Ridge", 2020),
]


def key(row):
    return f"{row['kind']}/{row['id']}"


WORKS = {key(w): w for w in CATALOG}


@dataclass(frozen=True)
class Case:
    stem: str
    # One key = uniquely identifiable. Multiple = real ambiguity. Empty = no justified match.
    expected: str
    card: str = ""
    caption: str = ""
    speech: str = ""
    tail: bool = False
    embedded: bool = False
    auto: bool = False

    @property
    def path(self):
        return f"_Incoming/{self.stem}.mkv"

    @property
    def srt(self):
        return self.path[:-4] + ".en.srt"

    @property
    def requested(self):
        if self.auto:
            return {}
        return {
            **({"ocr": True} if self.card else {}),
            **({"subtitle": 2 if self.embedded else self.srt} if self.caption else {}),
            **({"speech": True} if self.speech else {}),
        }

    @property
    def layer(self):
        if self.auto:
            return "auto"
        if len(self.requested) > 1:
            return "mixed"
        if self.caption:
            return "embedded" if self.embedded else "sidecar"
        return next(iter(self.requested))


# The media script and key(s) are hand-paired. Do not derive answers from extracted text.
CASES = [
    Case("Lantern.Marsh.1981", "movie/277", auto=True),
    Case("Frost.Junction.2022", "movie/733", caption="It was still early.", auto=True),
    Case("Distant.Ember.2001", "movie/923", auto=True),
    Case("Slate.Ridge.2020", "movie/890", auto=True),
    Case("Keldan", "movie/105", card="WOVEN DELTA"),
    Case("Cindal", "movie/847", card="Thistle Meridian", tail=True),
    Case("Vitrel", "movie/139", card="THE NINTH SPAN"),
    Case("Orvak", "movie/614", card="Blue Paradox", tail=True),
    Case("Gremis", "movie/127", card="VIOLET CHASM"),
    Case("Barka", "movie/568", card="Amber Sails", tail=True),
    Case("Marlun", "movie/413", caption="Cliff Archive"),
    Case("岚盒", "movie/442", caption="片名《静港信标》"),
    Case("Uvina", "movie/115", caption="<i>Pelican Index</i>"),
    Case("Yovan", "movie/602", caption="Welcome to the premiere of Moss Pavilion."),
    Case("Fendri", "movie/921", caption="未闻其声", embedded=True),
    Case("Balta", "movie/711", caption="SALT MOSAIC", embedded=True),
    Case("Zimira", "movie/456", caption="Island Clocks", embedded=True),
    Case("Furin", "tv/367", caption="剧名《夜潮钟盘》", embedded=True),
    Case("Olmar", "movie/128", speech="One last letter."),
    Case("Porvus", "movie/641", speech="Our story is called a cold Sunday.", tail=True),
    Case("Rimor", "movie/367", speech="The red mountain. The red mountain."),
    Case("Visdan", "movie/749", speech="You are watching hidden in the dark."),
    Case("Jormal", "movie/199", speech="The open window.", tail=True),
    Case("Zarvil", "movie/410", card="Windward Trace", caption="Windward Trace", tail=True),
    Case("Pilfer", "movie/771", caption="Golden Apples", speech="Golden apples.", embedded=True),
    Case("Wolni", "movie/340", card="ECHOES OF SPRING", speech="Echoes of spring."),
    Case(
        "Urgim", "movie/990", card="The Quiet Road", caption="The Quiet Road", speech="The quiet road."
    ),
    # The same recovered stem and incomplete old index carry the same weak suggestion in both cases.
    Case("Milu/Prism.Route", "movie/213", caption="Copper Yards"),
    Case("Tayi/Prism.Route", "movie/729", caption="Painted Spurs"),
    Case("Kifno", "movie/810 movie/818", card="ASTER BANK"),
    Case("Omes", "movie/166 movie/552", caption="沿岸手记", embedded=True),
    Case("Yahel", "movie/539 tv/367", caption="Vesper Dial"),
    Case("Hargan", "movie/930 movie/275", card="CLOCKWORK FEN", caption="Chalk Frontier"),
    Case("Ruto", "movie/157 movie/626", caption="Parchment Trail and Jasmine Quarry", embedded=True),
    Case("Mizen", "movie/311 movie/674", card="Water And Fire", speech="A second chance."),
    Case("Gapel", "", card="THE END", tail=True),
    Case("Varti", "", caption="The map is still in the cupboard."),
    Case("Zeril", "", speech="Please open the door and turn the light on."),
    Case("Indro", "", caption="Did you ever watch Rust Circuit? I never did."),
    Case("Botim", "", caption="I miss the silver orchardist.", embedded=True),
    Case("Vamol", "", card="CREDITS", caption="Produced on the coast.", speech="Good night."),
]


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def seed(state):
    """A public offline provider snapshot. The weak prior is intentionally incomplete."""
    cache = state / "cache"
    cache.mkdir(parents=True)

    def put(query, value):
        save(cache / cache_name(query), dict(key=query, value=value))

    for case in CASES:
        for term in case.stem.split("/"):
            put(("search", "movie", term.replace(".", " "), "", 1), dict(pages=0, items=[]))
    for ident in (277, 733, 923, 890, 213):
        work = WORKS[f"movie/{ident}"]
        name, year = work["name"], str(work["year"])
        item = dict(kind="movie", name=name, original=name, year=year, id=ident)
        term = "Prism Route" if ident == 213 else name
        put(("search", "movie", term, "" if ident == 213 else year, 1), dict(pages=1, items=[item]))
        detail = dict(item, aliases=[name, *work["aliases"]], en=name, imdb="", runtime=0, seasons={})
        put(("detail", "movie", ident), detail)


def render(tmp, case):
    """Public reconstruction recipe. Generate, never redistribute, local voice or font assets."""
    video = tmp / "media" / case.path
    video.parent.mkdir(parents=True, exist_ok=True)
    length = 32 if case.speech and case.tail else 10
    args = ["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "color=0x15243C:s=960x540:r=5"]
    if case.speech:
        voice = tmp / "line.aiff"
        subprocess.run(["say", "-v", VOICE, "-r", "145", "-o", voice, case.speech], check=True)
        args += ["-i", voice]
    else:
        args += ["-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono"]
    args += ["-map", "0:v", "-map", "1:a"] if not case.embedded else []
    if case.caption:
        path = tmp / "line.srt" if case.embedded else tmp / "media" / case.srt
        path.write_text(f"1\n00:00:01,000 --> 00:00:04,000\n{case.caption}\n\n", encoding="utf-8")
        if case.embedded:
            args += ["-i", path, "-map", "0:v", "-map", "1:a", "-map", "2:s", "-c:s", "srt"]
    if case.card:
        when = f"gte(t,{length - 3})" if case.tail else "lt(t,3)"
        args += [
            "-vf",
            f"drawtext=fontfile='{FONT}':text='{case.card}':fontsize=66:fontcolor=white:"
            f"x=(w-tw)/2:y=(h-th)/2:enable='{when}'",
        ]
    if case.speech:
        delay = 24500 if case.tail else 500
        args += ["-af", f"adelay={delay}:all=1,apad"]
    args += [
        "-t",
        str(length),
        "-map_metadata",
        "-1",
        "-bitexact",
        "-threads",
        "1",
        "-c:v",
        "ffv1",
        "-ar",
        "16000",
        "-ac",
        "1",
        "-c:a",
        "flac",
        video,
    ]
    subprocess.run(args, check=True)


def files(folder):
    return {
        p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def prepare(tmp):
    targets = [dict(path=c.path, **c.requested) for c in CASES if not c.auto]
    save(tmp / "targets.json", dict(catalog=CATALOG, items=sorted(targets, key=lambda x: x["path"])))
    (tmp / "library.toml").write_text('root = "media"\nstate = "state"\n', encoding="utf-8")
    (tmp / "replay.toml").write_text('state = "state"\n', encoding="utf-8")
    seed(tmp / "state")
    for case in CASES:
        render(tmp, case)
    for name in ("line.aiff", "line.srt"):
        (tmp / name).unlink(missing_ok=True)
    return files(tmp / "media")
