"""Jellyfin 12.4 API checks. Invoked only inside the disposable Python container."""

import json
import os
import secrets
import time
from collections import Counter
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import urlencode

from reelnester.server_protocol import Server, send


class Failure(Exception):
    """Only fixed diagnostic labels may leave the container."""


def check(condition, label):
    if not condition:
        raise Failure(label)


def _scan(with_nfo):
    headers = {
        "Authorization": 'MediaBrowser Client="ReelNester", Device="fixture", DeviceId="fixture", Version="1"',
        "Content-Type": "application/json",
    }

    def api(path, body=None, **query):
        url = "/" + path + ("?" + urlencode(query) if query else "")
        with closing(HTTPConnection("127.0.0.1", 8096, timeout=10)) as connection:
            if body is None:
                connection.request("GET", url, headers=headers)
            else:
                connection.request("POST", url, json.dumps(body), headers)
            with connection.getresponse() as response:
                check(response.status in (200, 204), f"{path} HTTP {response.status}")
                return json.load(response) if response.status == 200 else None

    # The early startup page answers System/Info/Public before the API is ready.
    for _ in range(120):
        try:
            info = api("System/Info/Public")
            if info.get("StartupWizardCompleted") is False:
                api("Startup/User")
                break
        except (OSError, HTTPException, Failure):
            pass
        time.sleep(0.5)
    else:
        raise Failure("fresh server did not become ready")
    check(info["Version"] == "12.4.0", "unexpected Jellyfin version")
    secret = secrets.token_urlsafe(24)
    api("Startup/User", {"Name": "fixture", "Password": secret})
    api("Startup/Complete", {})
    auth = api("Users/AuthenticateByName", {"Username": "fixture", "Pw": secret})
    headers["Authorization"] += f', Token="{auth["AccessToken"]}"'

    def items():
        return api(
            "Items",
            recursive="true",
            includeItemTypes="Movie,Series,Season,Episode",
            fields="MediaSources,MediaStreams,ProviderIds,Path",
        )["Items"]

    def completed_scan(previous=None):
        for _ in range(120):
            (task,) = [t for t in api("ScheduledTasks") if t["Key"] == "RefreshLibrary"]
            result = task.get("LastExecutionResult")
            if task["State"] == "Idle" and result and result["EndTimeUtc"] != previous:
                check(result["Status"] == "Completed", "library scan unsuccessful")
                return result
            time.sleep(0.5)
        raise Failure("library scan did not finish")

    # Completing the wizard queues an automatic scan. Keep all paths unregistered until it ends.
    initial = completed_scan()
    check(not api("Library/VirtualFolders") and not items(), "expected a fresh empty server")
    for name, kind, types in (
        ("Movies", "movies", ["Movie"]),
        ("TV Shows", "tvshows", ["Series", "Season", "Episode"]),
    ):
        options = dict(
            EnableRealtimeMonitor=False,
            TypeOptions=[dict(Type=t, MetadataFetchers=[], ImageFetchers=[]) for t in types],
        )
        api(
            "Library/VirtualFolders",
            {"LibraryOptions": options},
            name=name,
            collectionType=kind,
            paths=f"/media/{name}",
            refreshLibrary="false",
        )

    check(completed_scan() == initial, "unexpected scan while registering libraries")
    before = items()
    check(not before, "library already populated before refresh")
    server = Server("fixture", "jellyfin", ("http", "127.0.0.1", 8096), "FIXTURE_TOKEN")
    os.environ[server.credential_env] = auth["AccessToken"]
    outcome = send(server)
    check(outcome == "accepted", f"refresh {outcome}")
    # A 204 alone cannot prove the request caused a new scan.
    final = completed_scan(initial["EndTimeUtc"])
    return dict(
        version=info["Version"],
        before_refresh=len(before),
        refresh=outcome,
        scan=final["Status"],
        **_verify(items(), with_nfo),
    )


def _subtitles(source, extended=False):
    tracks = [s for s in source["MediaStreams"] if s["Type"] == "Subtitle"]
    actual = sorted((s["Language"], s["IsForced"], s["Path"]) for s in tracks)
    video = Path(source["Path"])
    expected = [("eng", False, str(video.with_suffix(".en.srt")))]
    if extended:
        expected.append(("fra", True, str(video.with_suffix(".fr.forced.srt"))))
    check(all(s["Codec"] == "subrip" and s["IsExternal"] for s in tracks), "external SRT")
    check(actual == expected, "subtitle language, forced flag or attachment")
    return [language + (" forced" if forced else "") for language, forced, _ in actual]


def _verify(records, with_nfo):
    counts = Counter(r["Type"] for r in records)
    check(counts == dict(Movie=1, Series=1, Season=2, Episode=2), "library counts")
    check(all(r.get("HasSubtitles") for r in records if r["Type"] in ("Movie", "Episode")), "subtitles")
    movie = next(r for r in records if r["Type"] == "Movie")
    series = next(r for r in records if r["Type"] == "Series")
    folder = "Blue Observatory (2020) [tmdbid-902]"
    check(movie["Name"] == ("Blue Observatory" if with_nfo else folder), "movie title")
    check(movie["ProductionYear"] == 2020 and movie["ProviderIds"]["Tmdb"] == "902", "movie identity")
    check(series["Name"] == "Night Ferry", "series title")
    check(series["ProductionYear"] == 2019 and series["ProviderIds"]["Tmdb"] == "901", "series identity")
    sources = sorted(movie["MediaSources"], key=lambda x: x["Name"])
    versions = [s["Name"] for s in sources]
    check(versions == ["Extended", "Theatrical"], "movie versions")
    subtitles = {}
    for source in sources:
        version = source["Name"]
        check(Path(source["Path"]).stem == f"{folder} - {version}", "version source")
        subtitles[version] = _subtitles(source, version == "Extended")

    seasons = {r["IndexNumber"]: r for r in records if r["Type"] == "Season"}
    check(set(seasons) == {0, 1} and seasons[0]["Name"] == "Specials", "specials season")
    episodes = []
    for item in records:
        if item["Type"] != "Episode":
            continue
        number = item["ParentIndexNumber"]
        season = seasons[number]
        check(item["SeriesId"] == season["SeriesId"] == series["Id"], "episode series")
        check(item["SeasonId"] == season["Id"], "episode season")
        code = f"S{number:02}E{item['IndexNumber']:02}"
        episodes.append(code)
        (source,) = item["MediaSources"]
        check(Path(source["Path"]).stem == f"Night Ferry (2019) - {code}", "episode source")
        subtitles[code] = _subtitles(source)
    check(sorted(episodes) == ["S00E01", "S01E01"], "episodes")
    return dict(
        movie=movie["Name"],
        versions=versions,
        series=series["Name"],
        tmdb=dict(movie=movie["ProviderIds"]["Tmdb"], series=series["ProviderIds"]["Tmdb"]),
        years=dict(movie=movie["ProductionYear"], series=series["ProductionYear"]),
        episodes=sorted(episodes),
        subtitles=subtitles,
    )


def run(*, with_nfo):
    try:
        report = dict(ok=True, **_scan(with_nfo))
    except Failure as exc:
        report = dict(ok=False, failed=str(exc))
    except (OSError, HTTPException, ValueError, KeyError, TypeError) as exc:
        report = dict(ok=False, failed=type(exc).__name__)
    print(json.dumps(report, sort_keys=True))
