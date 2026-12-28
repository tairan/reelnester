"""Build a public offline metadata example in a new directory and check the full CLI loop."""

import argparse
import base64
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

from reelnester.io import write

# A synthetic 32x48 solid background with a border, encoded with FFmpeg's mjpeg encoder.
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAgAAAQABAAD//gAQTGF2YzYzLjI0LjEwMAD/2wBDAAgEBAQEBAUFBQUFBQYGBgYGBgYGBgYGBgYHB"
    "wcICAgHBwcGBgcHCAgICAkJCQgICAgJCQoKCgwMCwsODg4RERT/xABxAAEBAQAAAAAAAAAAAAAAAAAFBAABAQEBAQAAAA"
    "AAAAAAAAAAAAACBAUQAAADBQYHAQAAAAAAAAAAAAARBgUSEwMCFLSFBDYXFTOkVTLUIyERAAMAAgICAwEBAAAAAAAAAAM"
    "BAgQRADESBXRBtDQz/8AAEQgAMAAgAwEiAAIRAAMRAP/aAAwDAQACEQMRAD8AAYqabaij8Mytps8ON9pEpyI+5z5sszcq"
    "8TIv0XbaLbtXWZD2hmBolZ4HfawENaJ7HIycuQmxRQA0ilExilt7AIrbqcsS7I0l49LnNcYYg49EGe6KOrbk0DlaKSNJM"
    "FvqN78vvju2i27V1mQ9oQtpNNtOwOJ5WzWiJB+0ia/Dcf5E2YRP0+RGf4IA639EozHL7QDJ7HHycSTGxSwc1CpDxiitaA"
    "Uqaqssq7Gk149PhRhlDkUMZ4oQ5tOjQSXso400gQ+r3vy+uZgaJWeB32sBB1gaJWeB32sBCsL+n2fy4/Fi8nJ/xwvj1+k"
    "/MHW/olGY5faAEHW/olGY5faAzf6fWfLv8WVxjf45vx5/SDmYGiVngd9rAQvYqlbadj8MzVmtEON8ZE1+G+5z5Uwifq8S"
    "M/0XblrbuvR5D1RKH7HHycughxSwc0llkySitaAITTmcQq7G2n5dPlO8MoceSEPFCHUNSGCS9lJe02eH1eteP1wIOt/RK"
    "Mxy+0DblrbuvR5D1RC2lK21FA4nmrTZ4kH4yJTkRx/kSpZm5T5GRfgMfscjJxKMHFFADUWmPJKW3sBRJKaxBLsibfl0uF"
    "eGIORIyHuijmEqDA5WijvbaPb6jWvH75//2Q=="
)
MOVIE = "Movies/Clay Shore (2020)"
SHOW = "TV Shows/Glass Tide (2022)"
ZERO = SHOW + "/Season 00"
ONE = SHOW + "/Season 01"
SET = "Collections/Coastal Seasons"
MANUAL = "Movies/River Bell (2021)"
CONFLICT = "Movies/Fog Gate (2019)"


def record(kind, ident, season, language, title, poster=b""):
    return dict(
        kind=kind,
        id=ident,
        season=season,
        language=language,
        source="synthetic",
        fields={"title": title},
        members=[301, 303] if kind == "collection" else [],
        poster=base64.b64encode(poster).decode("ascii"),
        poster_sha256=hashlib.sha256(poster).hexdigest() if poster else "",
        poster_path="",
    )


def sample(base, *, artwork=True):
    base.mkdir()
    library = base / "library"
    records, items = [], []
    for kind, ident, season, folder, title, english in (
        ("movie", 301, None, MOVIE, "陶岸", "Clay Shore"),
        ("tvshow", 302, None, SHOW, "琉璃潮", "Glass Tide"),
        ("season", 302, 0, ZERO, "特别篇", "Specials"),
        ("season", 302, 1, ONE, "第一季", "Season one"),
        ("collection", 304, None, SET, "海岸四季", "Coastal Seasons"),
        ("movie", 303, None, MANUAL, "河铃", "River Bell"),
        ("movie", 305, None, CONFLICT, "雾门", "Fog Gate"),
    ):
        (library / folder).mkdir(parents=True, exist_ok=True)
        items.append(dict(kind=kind, id=ident, season=season, directory=folder))
        records.append(record(kind, ident, season, "zh-CN", title))
        second = record(kind, ident, season, "en-US", english, JPEG if artwork else b"")
        second["fields"].update(
            plot=f"{english} · A fictional story about the coast.", originaltitle=english
        )
        records.append(second)
    (library / MANUAL / "movie.nfo").write_text(
        '<movie><tmdbid>303</tmdbid><title>手工标题</title><plot locked="true"/><custom>42</custom></movie>',
        encoding="utf-8",
    )
    (library / MANUAL / "River Bell-poster.jpg").write_bytes(JPEG)
    (library / CONFLICT / "movie.nfo").write_text("<movie><tmdbid>999</tmdbid></movie>")
    write(base / "targets.json", {"version": 1, "languages": ["zh-CN", "en-US"], "items": items})
    write(base / "source.json", {"version": 1, "records": records})
    (base / "config.toml").write_text('root = "library"\nstate = "state"\n')
    return library


def snapshot(folder):
    return {
        str(p.relative_to(folder)): (
            p.stat().st_ino,
            p.stat().st_mtime_ns,
            hashlib.sha256(p.read_bytes()).hexdigest(),
        )
        for p in folder.rglob("*")
        if p.is_file()
    }


def run(base, executable):
    library = sample(base)
    original = snapshot(library)

    def invoke(config, source, fingerprint=None):
        args = [
            *executable,
            "metadata",
            "--config",
            base / config,
            "--targets",
            base / "targets.json",
            "--bundle",
            source,
        ]
        if fingerprint:
            args.extend(["--fingerprint", fingerprint])
        return json.loads(subprocess.check_output(args))

    args = ("config.toml", base / "source.json")
    preview = invoke(*args)
    assert (preview["conflicts"], preview["add"], preview["review"]) == (1, 10, 1)
    result = invoke(*args, preview["fingerprint"])
    package = Path(result["package"])
    first = snapshot(package)
    assert len(first) == 13 and result["created"]
    for folder, filename in (
        (MOVIE, "movie"),
        (SHOW, "tvshow"),
        (ZERO, "season"),
        (ONE, "season"),
        (SET, "set"),
    ):
        path = package / "deploy" / folder
        assert ET.parse(path / (filename + ".nfo")).getroot().tag == filename
        assert (path / "poster.jpg").read_bytes() == JPEG
    edited = ET.parse(package / "candidates" / MANUAL / "movie.nfo").getroot()
    assert (
        edited.findtext("custom") == "42"
        and edited.findtext("title") == "手工标题"
        and not edited.findtext("plot")
    )
    assert not invoke(*args, preview["fingerprint"])["created"] and snapshot(package) == first
    (base / "restore.toml").write_text('root = "library"\nstate = "empty"\n')
    restored = ("restore.toml", package / "bundle.json")
    assert invoke(*restored)["fingerprint"] == preview["fingerprint"]
    copy = Path(invoke(*restored, preview["fingerprint"])["package"])
    assert all((package / name).read_bytes() == (copy / name).read_bytes() for name in first)
    assert snapshot(library) == original
    # Stage the reviewed missing files on another synthetic copy, never on the input.
    rebuilt = base / "rebuilt"
    shutil.copytree(library, rebuilt)
    for source in (package / "deploy").rglob("*"):
        if source.is_file():
            with (rebuilt / source.relative_to(package / "deploy")).open("xb") as dst:
                dst.write(source.read_bytes())
    before = snapshot(rebuilt)
    (base / "rebuilt.toml").write_text('root = "rebuilt"\nstate = "check"\n')
    repeat = invoke("rebuilt.toml", package / "bundle.json")
    assert (repeat["conflicts"], repeat["add"], repeat["review"]) == (1, 0, 1)
    assert before == snapshot(rebuilt)
    return dict(preview, restored=len(first), rewrites=0, library_changes=0, rebuilt_add=repeat["add"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new sample folder")
    parser.add_argument("--executable", help="optionally use an installed reelnester")
    options = parser.parse_args()
    cmd = [options.executable] if options.executable else [sys.executable, "-B", "-m", "reelnester"]
    options.out.parent.mkdir(parents=True, exist_ok=True)
    print(json.dumps(run(options.out.resolve(), cmd), ensure_ascii=False, indent=2))
