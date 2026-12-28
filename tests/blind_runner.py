"""Run unlabeled scenes offline. Feed a JSON array to python -m tests.blind_runner."""

import hashlib
import json
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from reelnester import inventory, pipeline
from reelnester.config import Settings
from reelnester.io import write
from reelnester.providers import cache_name
from reelnester.signals import extract
from reelnester.tree import digest, require
from tests.test_planner import snapshot


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _index(scene):
    require(scene.keys() == {"files", "works", "nfo"}, "unexpected scene fields")
    files = scene["files"]
    require(files and len(set(files)) == len(files), "missing or repeated files")
    for work in scene["works"]:
        require(work.keys() == {"id", "kind", "name", "year", "seasons"}, "unexpected work fields")
    index = snapshot(*sorted(files))
    for path, fields in scene["nfo"].items():
        require(fields.keys() == {"type", "title", "year", "tmdb"}, "unexpected NFO fields")
        require(
            path in files and path.lower().endswith(".nfo") and fields["type"] == "movie", "invalid NFO"
        )
        root = ET.Element("movie")
        for tag in ("title", "year", "tmdb"):
            ET.SubElement(root, "tmdbid" if tag == "tmdb" else tag).text = str(fields[tag])
        index["rows"][path]["nfo"] = inventory._metadata(ET.tostring(root))
    index["scan_id"] = digest(dict(rows=index["rows"], missing=[]))
    return index


def _name(text):
    return unicodedata.normalize("NFC", text).casefold()


def _seed(folder, works, queries):
    """Only the public title and kind select hits. Year changes the cache key, never the results."""

    def save(key, value):
        write(folder / cache_name(key), dict(key=key, value=value))

    titles = defaultdict(list)
    for work in sorted(works, key=lambda w: w["id"]):
        ident, kind, name = work["id"], work["kind"], work["name"]
        item = dict(id=ident, kind=kind, name=name, original="", year=work["year"])
        titles[kind, _name(name)].append(item)
        save(
            ("detail", kind, ident),
            dict(item, en="", imdb="", aliases=[], runtime=0, seasons=work["seasons"]),
        )
        for key, count in work["seasons"].items():
            season = int(key)
            save(
                ("season", ident, season),
                [
                    dict(
                        id=ident * 1000 + season * 100 + episode,
                        season=season,
                        episode=episode,
                        name="",
                        en="",
                        year="",
                        air_date="",
                        runtime=0,
                    )
                    for episode in range(1, count + 1)
                ],
            )
    for kind, term, year in sorted(queries):
        hits = titles[kind, _name(term)]
        save(("search", kind, term, year, 1), dict(pages=int(bool(hits)), items=hits))


def _files(result):
    return {p: e for p, e in result.plan["entries"].items() if e["kind"] == "file"}


def predict(scene):
    """Keep the original plan available to the scorer even if the independent replay fails."""
    output = dict(entries={}, replay={}, stable=False, evidence="", error="input")
    try:
        index = _index(scene)
        output["error"] = "acquire"
        queries = {
            (sig.kind, term, sig.year if sig.kind == "movie" else "")
            for sig in extract(index["rows"], {}).values()
            if not sig.blocked
            for term in sig.titles
        }
        with TemporaryDirectory() as state:
            settings = Settings(state=Path(state))
            _seed(settings.state / "cache", scene["works"], queries)
            bundle, _ = pipeline.collect(index, settings, online=False)
            output["evidence"] = hashlib.sha256(_canonical([index, bundle])).hexdigest()
            output["error"] = "plan"
            first = pipeline.calculate(index, bundle)
            output["entries"] = _files(first)
            output["error"] = "replay"
            repeat = pipeline._replay(index, bundle, settings)
            output["replay"] = _files(repeat)
            output["stable"] = first == repeat
        output["error"] = "" if output["stable"] else "mismatch"
        if any(q["error"] for q in bundle["queries"]):
            output["error"] = "acquire"
    except Exception:
        # Publish only the failing stage, never a path or a provider exception.
        return output
    return output


def main():
    scenes = json.load(sys.stdin.buffer)
    require(isinstance(scenes, list), "expected an array of scenes")
    sys.stdout.buffer.write(_canonical([predict(scene) for scene in scenes]))


if __name__ == "__main__":
    main()
