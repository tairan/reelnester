"""Release challenge 1. A fictional distributor's catalogue and its incoming deliveries."""

from itertools import product


def _titles():
    # Eight independent imprints, each publishing sixty works.
    imprints = (
        (
            "The {} {}",
            "Cinderwake Birchlight Frostwick Flintmere Sandquay Pinecross Woodmere Emberhill Alderloch Selwick",
            "Accord Courier Inheritance Watchtower Heist Orchestra",
        ),
        (
            "{} for {}",
            "Postcards Windows Fables Waltzes Lanterns Blueprints Maps Sketches Codes Violets",
            "Éloise Søren Inés Björn Lucía Zoë",
        ),
        (
            "{} at {}",
            "Daybreak Whispers Friday Summer Rainfall Midnight Static Silence Strangers Snowfall",
            "Pier-43 Station-17 Gate-26 Platform-53 Cabin-61 Tower-92",
        ),
        (
            "{}的{}",
            "栖潮 雁汀 槐浦 望岫 铜湾 穗岛 砂岚 南杳 白汐 眠鹤",
            "第七张车票 雨夜来信 夏日合唱团 玻璃潮汐 旧书摊 冬至列车",
        ),
        (
            "{}与{}",
            "风车匠 织雾人 渡鸦船长 纸鸢师 红豆邮差 月光看守 巡河员 灯塔画家 海盐医生 拾贝客",
            "远方的钟 无声花园 蓝色陨石 逆行的云 二十三号桥 失眠的小镇",
        ),
        (
            "{}の{}",
            "朝凪 七つ星 夕波 白椿 水鏡 花曇り 雪明かり 春霞 遠い岬 星降る丘",
            "忘れ物 配達員 短い手紙 最終便 月曜日 音楽室",
        ),
        (
            "Les {} de {}",
            "lettres ombres étoiles secrets chemins lueurs carnets échos saisons nuits",
            "Valbrume Montdorec Luneval Saint-Éloi Port-Rosée Bellegrève",
        ),
        (
            "{} {}",
            "유리섬의 여름밤의 돌담길의 구름숲의 새벽빛의 소금밭의 바닷가의 겨울비의 달맞이꽃의 작은별의",
            "편지 여행자 노랫소리 약속 정거장 비밀",
        ),
    )
    for pattern, left, right in imprints:
        for a, b in product(left.split(), right.split()):
            yield pattern.format(a, b)


# Fifteen delivery runs. Adjacent assignments rotate through different imprints.
_RUN = (
    ["film"] * 8
    + ["episode"] * 4
    + ["seasons"] * 4
    + ["misfiled"] * 2
    + ["remakes"] * 3
    + ["editions"] * 2
    + ["bd", "dvd", "fragment", "sample"]
    + ["extras", "extras", "episode-extras", "shelved-film", "shelved-tv"]
)
_DIRS = ("_Incoming", "_Incoming/週末", "散片/Été", "_Incoming/자료/入荷", "Transfers/新片 📽️")
_EXTS = (".mkv", ".mp4", ".mkv", ".m4v", ".mkv", ".avi", ".mp4")
_EXTRAS = (".zh-Hans.forced.srt", ".en.sdh.ass", "-thumb.jpg")


def _catalogue():
    titles = list(_titles())
    for i in range(len(titles)):
        run, slot = divmod(i, len(_RUN))
        form = _RUN[slot]
        v = run + 3 * slot
        title = titles[(137 * i) % len(titles)]
        tv = form in ("episode", "seasons", "misfiled", "episode-extras", "shelved-tv")
        year = 1993 + i * 13 % 27 if tv else 1963 + i * 29 % 62
        seasons = {str(s): 6 + (i + v + 7 * s) % 18 for s in range(1, 3 + v % 5)} if tv else {}
        original = dict(
            id=711000 + i * 97, kind="tv" if tv else "movie", name=title, year=str(year), seasons=seasons
        )
        works = [original]
        if form == "remakes":
            modern = 1995 + (i * 11) % 30
            original["year"] = str(modern - 17 - v % 30)
            works.append(dict(original, id=799997 - i * 17, year=str(modern)))
            if v % 2:
                works.reverse()
        if form in ("sample", "fragment"):
            works = []
        yield form, v, works


def _disc(form, v, folder, works):
    if not works:
        anchor = "BDMV/index.bdmv" if v % 2 else "VIDEO_TS/VIDEO_TS.IFO"
        return [f"{folder}/Untitled-{v:03d}/{anchor}"], {}
    movie = works[0]
    root = f"{folder}/{movie['name']} ({movie['year']})"
    nfo = f"{root}/movie.nfo"
    fields = dict(type="movie", title=movie["name"], year=movie["year"], tmdb=movie["id"])
    if form == "bd":
        members = [
            "BDMV/index.bdmv",
            "BDMV/MovieObject.bdmv",
            "BDMV/PLAYLIST/00000.mpls",
            "BDMV/CLIPINF/00001.clpi",
            "BDMV/STREAM/00001.m2ts",
            "CERTIFICATE/id.bdmv",
            "BDMV/BACKUP/index.bdmv",
            "BDMV/BACKUP/MovieObject.bdmv",
        ]
    else:
        members = [
            "VIDEO_TS/VIDEO_TS.IFO",
            "VIDEO_TS/VIDEO_TS.BUP",
            "VIDEO_TS/VIDEO_TS.VOB",
            "VIDEO_TS/VTS_01_0.IFO",
            "VIDEO_TS/VTS_01_0.BUP",
            "VIDEO_TS/VTS_01_0.VOB",
            "VIDEO_TS/VTS_01_1.VOB",
            "VIDEO_TS/VTS_01_2.VOB",
        ]
    return [nfo, *(f"{root}/{member}" for member in members)], {nfo: fields}


def _delivery(form, v, works):
    folder, ext = _DIRS[v % len(_DIRS)], _EXTS[v % len(_EXTS)]
    if form in ("bd", "dvd", "fragment"):
        return _disc(form, v, folder, works)
    if form == "sample":
        leaf = ("sample", "Sample", "SAMPLE")[v % 3]
        return [f"{folder}/Clips-{v:03d}/{leaf}{ext}"], {}
    work = works[0]
    name, year = work["name"], work["year"]
    full = f"{name} ({year})"
    dotted = name.replace(" ", ".")
    if form == "remakes":
        versions = sorted(works, key=lambda w: w["year"])
        files = [f"{folder}/{name} ({w['year']}){ext}" for w in versions]
        return files, {}
    if form == "editions":
        return [f"{folder}/{full} [{cut}]{ext}" for cut in ("Theatrical", "Extended")], {}
    if form == "shelved-film":
        return [f"Movies/{full}/{full}{ext}"], {}
    if work["kind"] == "tv":
        seasons = work["seasons"]
        first = 1 + v % len(seasons)
        second = 1 + first % len(seasons)
        installment = 1 + v * 7 % min(seasons[str(first)], seasons[str(second)])
        files = []
        for s in [first, second] if form == "seasons" else [first]:
            tag = f"S{s:02d}E{installment:02d}"
            parent = f"Season {second if form == 'misfiled' else s:02d}"
            if form == "shelved-tv":
                stem = f"TV Shows/{full}/{parent}/{full} - {tag}"
            elif form == "episode":
                stem = (
                    f"{folder}/{dotted}.{tag}.720p.HDTV",
                    f"{folder}/{name} - {tag}",
                    f"{folder}/{dotted}.{year}.{tag}.1080p.WEB-DL",
                    f"{folder}/{full} - {tag}",
                )[v % 4]
            else:
                stem = f"{folder}/{full}/{parent}/{full} - {tag}"
            files.append(stem + ext)
            if form == "episode-extras":
                files.extend(stem + suffix for suffix in _EXTRAS)
        return files, {}
    stem = (
        full,
        f"{dotted}.{year}.1080p.WEB-DL.x265",
        f"{name} {year}",
        name,
        f"{full} 2160p BluRay",
        f"{dotted}.{year}.720p.BluRay.x264",
        f"{name} [{year}]",
        f"{dotted}.{year}.1080p.WEBRip",
    )[v % 8]
    base = f"{folder}/{stem}"
    files = [base + ext]
    if form == "extras":
        files.extend(base + suffix for suffix in _EXTRAS)
    return files, {}


def inputs():
    scenes = []
    for form, v, works in _catalogue():
        files, nfo = _delivery(form, v, works)
        offset = v % len(files)
        scenes.append(dict(files=files[offset:] + files[:offset], works=works, nfo=nfo))
    return scenes
