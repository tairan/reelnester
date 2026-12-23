"""Create a fully synthetic, network-free library for the first-run walkthrough."""

from pathlib import Path

from .config import Settings
from .io import write
from .providers import cache_name
from .tree import require


def prepare(state: Path):
    state = state.expanduser().resolve()
    require(not state.exists() or not any(state.iterdir()), "demo needs a new or empty state directory")
    root = state / "sample-media"
    for relative in (
        "_Incoming/Night.Ferry.S01E01.mkv",
        "_Incoming/Night.Ferry.S01E01.en.srt",
        "_Incoming/Box/Leaf/Blue.Observatory.2020.mp4",
        "_Incoming/Box/Leaf/Unknown.mkv",
    ):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=False)

    def seed(key, value):
        write(state / "cache" / cache_name(key), dict(key=key, value=value))

    for ident, kind, title, year in (
        (901, "tv", "Night Ferry", "2019"),
        (902, "movie", "Blue Observatory", "2020"),
    ):
        item = dict(name=title, original=title, id=ident, kind=kind, year=year)
        seed(("search", kind, title, year if kind == "movie" else "", 1), dict(pages=1, items=[item]))
        seed(
            ("detail", kind, ident),
            dict(
                item,
                aliases=[title],
                en=title,
                imdb="",
                language="en",
                seasons={"1": 1} if kind == "tv" else {},
                runtime=40 if kind == "tv" else 95,
            ),
        )
    seed(
        ("season", 901, 1),
        [
            dict(
                id=903,
                episode=1,
                season=1,
                name="Crossing",
                en="Crossing",
                air_date="2019-01-01",
                year="2019",
                runtime=40,
            )
        ],
    )
    for year in ("", "2020"):
        seed(("search", "movie", "Leaf", year, 1), dict(pages=0, items=[]))
    return Settings(state=state, root=str(root)).check()
