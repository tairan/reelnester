"""Local signal extraction. It is intentionally independent of network and storage."""

import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from .naming import WORK_ID
from .orders import for_folder
from .tree import parent, path_key, reserved_path

VIDEO = set(".mkv .mp4 .avi .ts .m4v .mov .wmv .rmvb .m2ts .iso .flv .webm .mpg .mpeg".split())
TYPES = {"Movies": "movie", "TV Shows": "tv", "Anime & Variety": "tv"}
AREA = "_Review/NeedsIdentification"
PROTECTED = {"x-art", "books"}


REVIEW_DIR = re.compile(r"_Review/NeedsIdentification(?:-\d+)?")


_UNFINISHED = re.compile(r"(?i)[._ -](?:partial|incomplete|truncated|downloading|下载中|未完成)$")
_DOWNLOAD_SUFFIXES = {".aria2", ".!qb", ".part", ".crdownload", ".xltd"}


def download_marker(item):
    """Recognize downloader sidecars and temporary extensions after a complete filename."""
    return item.suffix.casefold() in _DOWNLOAD_SUFFIXES or bool(_UNFINISHED.fullmatch(item.suffix))


def unfinished_stem(item):
    return bool(_UNFINISHED.search(item.stem))


def in_review(p):
    parts = p.split("/", 2)
    return len(parts) == 3 and bool(REVIEW_DIR.fullmatch("/".join(parts[:2])))


def eligible(p, row):
    top = p.partition("/")[0].casefold()
    if row.get("change") == "system" or top in PROTECTED or reserved_path(p):
        return False
    if top == "_review":
        return in_review(p)
    return top == "_incoming" or row["change"] in ("new", "modified", "moved", "pending")


CHINESE = "零一二三四五六七八九十"
CN_SEASON = rf"第([{CHINESE}\d]+)季"
SEASON = re.compile(r"(?i)(?<![a-z0-9])(?:Season[ ._-]*|S)(\d{1,2})(?!\d)|" + CN_SEASON)
SPECIALS = {"特别篇", "特别集", "特別篇", "特典", "special", "specials"}
SPECIAL = re.compile(
    r"(?i)(?<![a-z])specials?(?=[ ._-]*(?:$|[()（）【】\[\]]|(?:ep?)?\d|dvd[ ._-]*(?:rip|scr)))|特别篇|特别集|特別篇|特典|圣诞篇|圣诞特辑"
    r"|(?<![a-z0-9])(?:season[ ._-]*|s)00(?!\d)"
)
ORDER = re.compile(
    r"(?i)(?P<dvd>(?<![a-z0-9])dvd[ ._-]*(?:order(?![a-z])|顺序))"
    r"|(?P<aired>(?<![a-z0-9])aired[ ._-]*order(?![a-z])|首播顺序)"
    # A literal title on its own or followed by a release year is ambiguous.
    # Keep it searchable. ABS2020 and Absolute Order 2020 stay explicit.
    r"|(?P<absolute>(?:(?<![a-z])(?!^absolute(?:$|[ ._-]+(?:19\d\d|20[012]\d)(?!\d)))"
    r"abs(?:olute)?(?:[ ._-]*order(?![a-z])"
    r"|(?=[ ._-]*(?:$|[\])】]|(?:s|ep?)?\d)))|绝对(?:集号|顺序))"
    r"(?:[ ._:：-]*(?:第|ep?)?(?P<number>\d{1,9})(?![\dpi])集?)?)"
)
DVD_TAG = re.compile(r"\[dvd\]|\(dvd\)|【dvd】|（dvd）", re.I)
DVD_SUFFIX = re.compile(r"[ ._-]+dvd(?![a-z0-9]|[ ._-]*(?:rip|scr|order))|" + DVD_TAG.pattern, re.I)
GENERIC = {
    "未分类",
    "未整理",
    "资源",
    "合集",
    "电影",
    "剧集",
    "电视剧",
    "待整理",
    "unknown",
    "unsorted",
    "season",
    "movies",
    "films",
    "tv shows",
    "series",
    "anime & variety",
    "_incoming",
    "bdmv",
    "stream",
    "extras",
    "subs",
    "sample",
    "trailer",
    "special",
    "无标题",
    "正片",
    "预告片",
    "mp4",
    "mkv",
    "国语",
    "国粤双语",
    "粤语",
    "中文字幕",
    "国语中字",
    "国语双语",
}
SE = re.compile(r"(?i)(?:S(\d{1,2})[ ._-]*EP?[ ._-]*(\d{1,3})|SE(\d{1,2})[._-](\d{1,3}))(?!\d)")
EO = re.compile(r"(?i)(?<![a-z0-9])EP?\s*(\d{1,3})(?!\d)|第(\d{1,3})集")
DIMENSIONS = re.compile(r"(?i)(?<!\d)\d{3,5}\s*[x×]\s*\d{3,5}(?!\d)")
YEAR_RE = re.compile(r"(?<!\d)(?:19\d\d|20[012]\d)(?!\d)")
CUT = re.compile(
    r"(?i)(?<![A-Za-z])(?:DVDRip|HD(?:TV)?\d{0,4}P?|BD(?:rip)?\d{0,4}P?|720[pP]|1080[pP]|2160[pP]|4K\b|UHD|H[ .]?26[45]|10bit|8bit|WEB(?:[ .-]?DL|rip)?\b|B[lL]u[ -]?ray|NF\b|AAC\b|DDP?\d|AVC|SDR|HDR|REMUX|HEVC|真4K|HQCAM|D[Ss]cr|EXTENDED|TrueHD|KOREAN\b|director.s cut|HMAX|HR-HDTV|DVDScr|D9\b)|"
    r"全\d+集|高码|高画质|导演剪辑|中文字幕|中英字|中英双|韩语中字|内封|[简繁]体中字|国粤|普通话|内嵌|高清|终极剪辑版|加长版|未分级|双语字幕|双字|圣诞篇|圣诞特辑"
)
NOISE = re.compile(
    r"(?i)(?:www[. ]|[a-z0-9]\.(?:com|net|cc|tv|cn)\b|https?[:/]|[\\/<>@]|字幕组|电影网|电影天堂|云上宝图|冰冰字幕|[A-Za-z]+字幕|最新电影|[A-Za-z]\d{3,}p|[0-9]+\s*[GM]B)"
)
SKIP_SAMPLE = re.compile(r"(?i)(?:^|[._ \-])(?:sample|samples|featurettes|trailer|extras)(?:[._ \-]|$)")


def number(s):
    if s.isdigit():
        return int(s)
    if any(i not in CHINESE for i in s):
        return None
    if "十" in s:
        a, b = s.split("十", 1)
        return (
            (CHINESE.index(a or "一") * 10 + CHINESE.index(b or "零"))
            if len(a) < 2 and len(b) < 2
            else None
        )
    if len(s) == 1:
        return CHINESE.index(s)
    return None


EPISODE_JOIN = r"(?:[-~～至到和及与與–—－&+、,，]|(?i:(?:and|to|through|thru)(?=ep?\d|[^a-z]|$)))"


# Recognition accepts up to three digits. A second code beyond that range
# remains a conflict even though it cannot be selected as a destination.
EXTRA_EPISODE = re.compile(
    r"(?i)S\d{1,2}[ ._-]*EP?[ ._-]*\d+|SE\d{1,2}[._-]\d+|第\d+集"
    r"|(?<![a-z0-9])(?:EP?[ ._-]*\d+|\d{1,2}x\d+)"
)


def _more_episodes(rest):
    # A bare E/EP after a completed number is a truncated range. English titles,
    # codecs and the resolution in e.g. "-720p" are not additional episodes.
    join = re.match(rf"(?i)[\s._]*{EPISODE_JOIN}[\s._]*", rest)
    tail = rest[join.end() :] if join else rest.lstrip(" ._")
    return bool(
        EXTRA_EPISODE.search(rest)
        or re.match(r"(?i)EP?(?:\d|$|[ ._-])", tail)
        or join
        and not DIMENSIONS.match(tail)
        and re.match(r"(?i)第?\d{1,9}(?!\d|[pi]|bit|k(?:$|[ ._-]))", tail)
    )


def _season_markers(text):
    markers = list(SEASON.finditer(text))
    return markers, {number(m[1] or m[2]) for m in markers}


def code(stem):
    """Return explicit season, episode, first marker position, and any ambiguity."""
    span = re.search(rf"第(\d{{1,3}})\s*{EPISODE_JOIN}\s*第?\d{{1,3}}集", stem)
    if span:
        return None, int(span[1]), span.start(), True
    # Check every explicit season, including those after a bilingual episode
    # tag. A conflicting or unreadable value must never become an inferred one.
    markers, seasons = _season_markers(stem)
    ambiguous = len(seasons) > 1 or None in seasons
    season = next(iter(seasons)) if len(seasons) == 1 else None
    m = SE.search(stem)
    if m:
        explicit = int(m[1] or m[3])
        conflict = ambiguous or bool(seasons - {explicit})
        multi = conflict or bool(EO.search(stem[: m.start()])) or _more_episodes(stem[m.end() :])
        return explicit, int(m[2] or m[4]), m.start(), multi
    m = re.search(CN_SEASON, stem)
    if m:
        n = re.match(r"(?i)[\s._-]*(?:第|EP?)?(\d{1,3})(?!\d)集?", stem[m.end() :])
        if n:
            multi = (
                ambiguous
                or bool(EO.search(stem[: m.start()]))
                or _more_episodes(stem[m.end() + n.end() :])
            )
            return season, int(n[1]), m.start(), multi
    m = EO.search(stem)
    if m:
        start = min(m.start(), markers[0].start()) if markers else m.start()
        return season, int(m[1] or m[2]), start, ambiguous or _more_episodes(stem[m.end() :])
    if re.fullmatch(r"\d{1,3}", stem):
        return None, int(stem), 0, False
    return None, None, len(stem), False


def names(text):
    """Split transliterations and translated titles; discard release and private tokens."""
    text = unicodedata.normalize("NFC", text).strip()
    if not text or text.casefold() in GENERIC | SPECIALS:
        return ()
    bracket = re.fullmatch(r"\[([^\]]+)\]", text)
    if bracket:
        text = bracket[1]
    text = re.sub(r"\[[^]]*\]|【[^】]*】|「[^」]*」", " ", text)
    text = re.sub(r"^[._\s-]+", "", text)
    text = re.sub(r"^(?:19\d\d|20[012]\d)[_ ]+(?=[一-龥A-Za-z])", "", text)
    text = text[: code(text)[2]]
    text = DIMENSIONS.split(text, 1)[0]
    text = CUT.split(text, 1)[0]
    text = re.split(r"[(（]|" + CN_SEASON, text, maxsplit=1)[0]
    yrs = list(YEAR_RE.finditer(text))
    if yrs and yrs[-1].start() > 0:
        text = text[: yrs[-1].start()]
    text = re.sub(r"(?i)(?:\s+-[a-z\d-]+|\s+V\s*2|\s+全季)$", "", text.strip())
    text = re.sub(r"[._]+", " ", text).strip(" ._-[]")
    text = re.sub(r"\s+", " ", text)
    pieces = re.split(
        r"(?<=[一-龥])(?=[A-Za-z])|(?<=[A-Za-z]{2})(?=[一-龥])|(?<=[一-龥])[\s-]+(?=[A-Za-z])|(?<=[A-Za-z\d])[ -]+(?=[一-龥])|(?<=[一-龥]\d)\s+(?=[A-Za-z])|(?<=[一-龥])\s+(?=[一-龥])",
        text,
    )
    out = []
    for part in pieces:
        part = part.strip(" -._")
        if (
            not part
            or part.casefold() in GENERIC | SPECIALS
            or NOISE.search(part)
            or re.match(
                r"(?i)^(?:top\d+|ch\d+$|dygod|阳光电影|电影下载|纪录片$|\d{4} director|[A-Za-z][一-龥])",
                part,
            )
            or "#" in part
            or re.search(r"(?i) - [A-Za-z]+$| #|\b(chi jap|hqcam|v2)\b", part)
        ):
            continue
        if re.search(r"(?i)\b(?:H26\d|AAC|x26\d|hevc|webdl|rarbg|dram[a]?cool|chs|hdchina)\b", part):
            continue
        if part.isdigit() and len(part) != 4:
            continue
        if len(part) == 1 and part.isascii():
            continue
        if not re.search(r"[^\W_]", part) or len(part) > 85:
            continue
        out.append(part)
    return tuple(dict.fromkeys(out))


def disc_members(rows):
    """Exclude every disc member from ordinary video and attachment matching."""
    from .discs import discover, protected_members

    return protected_members(rows, discover(rows))


def _without_order(text):
    if not ORDER.search(text):
        return text
    return re.sub(r"\[\s*\]|\(\s*\)|【\s*】", "", ORDER.sub(" ", text)).strip(" ._-")


def _explicit_episode(stem):
    return not stem.isdigit() and (
        code(stem)[1] is not None or any(m["number"] for m in ORDER.finditer(stem))
    )


def _series(path):
    """Keep every season marker between the file and its series, nearest first."""
    parts = Path(path).parts[:-1]
    if "BDMV" in parts:
        return "/".join(parts[: parts.index("BDMV")]), []
    seasons = []
    while parts:
        tag = _without_order(parts[-1])
        if tag.casefold() == "dvd" or DVD_TAG.fullmatch(tag):
            # DVD can itself be the show name. Require a separate series parent
            # and a season directory or explicit episode before skipping it.
            if (
                len(parts) < 2
                or parts[-2].casefold() in GENERIC
                or REVIEW_DIR.fullmatch("/".join(parts[:-1]))
                or not (
                    seasons
                    or SEASON.fullmatch(parts[-2])
                    or parts[-2].casefold() in SPECIALS
                    or _explicit_episode(Path(path).stem)
                )
            ):
                break
            parts = parts[:-1]
            continue
        if DVD_TAG.search(tag):
            tag = DVD_TAG.sub(" ", tag).strip(" ._-")
        if tag.casefold() in SPECIALS:
            seasons.append(0)
        elif match := SEASON.fullmatch(tag):
            seasons.append(number(match[1] or match[2]))
        elif tag:
            break
        parts = parts[:-1]
    return "/".join(parts), seasons


def context(path):
    folder, seasons = _series(path)
    return folder, seasons[0] if seasons else None


@dataclass(frozen=True)
class Signal:
    path: str
    folder: str
    kind: str
    titles: tuple
    file_names: tuple
    year: str
    season: int | None
    episode: int | None
    folder_season: int | None
    nfo_id: int | None
    nfo_imdb: str
    stream: dict
    flags: tuple
    ep_nfo: dict
    required_titles: tuple[str, ...] = ()
    outer_season: int | None = None
    order: str = ""
    nfo_tvdb: int | None = None
    provenance: tuple[str, ...] = ()
    nfo_titles: tuple[tuple[str, ...], ...] = ()
    unique_sidecar: bool = False

    @property
    def competing_seasons(self):
        return {s for s in (self.folder_season, self.outer_season) if s is not None and s != self.season}

    @property
    def blocked(self):
        return any(
            issue
            in {
                "蓝光原盘",
                "样片或花絮",
                "合并集号",
                "特别篇集序待核实",
                "特别篇与季集号冲突",
                "发行顺序冲突",
                "季目录编号冲突",
                "绝对集号与季集号冲突",
                "发行顺序缺少原始编号",
                "分集 NFO 编号冲突",
                "作品 NFO 标识冲突",
                "同名 NFO 无法核验",
                "NFO 与类型冲突",
            }
            for issue in self.flags
        )

    @property
    def conflicts(self):
        return tuple(issue for issue in self.flags if issue not in {"上级季号冲突", "季目录冲突"})

    @property
    def key(self):
        return (self.kind, self.titles, self.year, self.nfo_id, self.nfo_imdb)


def _nfo_source(label, info):
    if info.get("error"):
        return f"{label} · {info['error']}"
    fields = (
        ("title", "标题"),
        ("originaltitle", "原名"),
        ("showtitle", "剧名"),
        ("year", "年份"),
        ("season", "季"),
        ("episode", "集"),
        ("tmdb", "TMDB"),
        ("imdb", "IMDb"),
        ("tvdb", "TVDB"),
    )
    details = [f"{name} {info[key]}" for key, name in fields if key in info]
    for key, values in sorted(info.get("conflicts", {}).items()):
        details.append(f"{key} 冲突 {'、'.join(map(str, values))}")
    return label + " · " + "，".join(details) if details else label


def _scoped_nfo(meta, stem, multi, issues, sources=None):
    """A feature NFO belongs to one file. A show NFO belongs to its immediate series only."""
    scoped = [
        n
        for name, n in sorted(meta, key=lambda item: (item[0] == stem, item[0]))
        if (
            name == stem
            or name == "tvshow"
            and n.get("type") == "tvshow"
            or not multi
            and name == "movie"
            and n.get("type") == "movie"
        )
    ]
    if any(n.get("error") for n in scoped):
        issues.append("同名 NFO 无法核验")
    if any(n.get("conflicts") for n in scoped) or any(
        len({n[k] for n in scoped if n.get(k)}) > 1 for k in ("type", "tmdb", "imdb", "tvdb", "year")
    ):
        issues.append("作品 NFO 标识冲突")
    if sources is not None:
        sources.extend(scoped)
    return {key: value for nfo in scoped for key, value in nfo.items()}


def _order_source(stem, directories, table, issues):
    """Keep the original numbering separate from the mapped episode and its sidecar."""
    orders = [m.lastgroup for text in (stem, *directories) for m in ORDER.finditer(text)]
    label, *branches = directories
    if any(tag.casefold() == "dvd" or DVD_TAG.search(tag) for tag in branches) or (
        DVD_TAG.search(label) and (branches or _explicit_episode(stem))
    ):
        orders.append("dvd")
    if DVD_TAG.search(stem) and _explicit_episode(stem):
        orders.append("dvd")
        stem = DVD_TAG.sub(" ", stem).strip(" ._-")
    for tag in DVD_SUFFIX.finditer(stem):
        before = stem[: tag.start()].rstrip(" ._-")
        if _explicit_episode(before) or (branches and re.fullmatch(r"\d{1,3}", before)):
            orders.append("dvd")
            stem = (before + " " + stem[tag.end() :]).strip()
            break
    if table:
        orders.append(table["order"])
    if len(set(orders)) > 1:
        issues.append("发行顺序冲突")
    order = orders[0] if orders else ""
    clean = _without_order(stem)
    absolute = [m for m in ORDER.finditer(stem) if m["number"]]
    if absolute:
        marker = absolute[0]
        rest = stem[marker.end() :]
        if len(absolute) > 1 or _more_episodes(rest):
            issues.append("合并集号")
        elif SPECIAL.search(stem) or code(clean)[1] is not None or _season_markers(clean)[1]:
            issues.append("绝对集号与季集号冲突")
        return order, _without_order(stem[: marker.start()]), int(marker["number"])
    if order == "absolute" and re.fullmatch(r"\d{1,9}", clean):
        return order, "", int(clean)
    return order, clean, None


def _parse_episode(stem, folder_season, outer_name, sidecar, issues, order, absolute):
    season, ep, cut, multi_ep = code(stem)
    if absolute is not None:
        ep = absolute
    if multi_ep or (
        (order or folder_season is not None)
        and re.fullmatch(rf"\d{{1,9}}\s*{EPISODE_JOIN}\s*\d{{1,9}}", stem)
    ):
        issues.append("合并集号")
    for special in SPECIAL.finditer(stem):
        # A numbered special can be followed by resolution and source tags.
        suffix = re.match(
            r"(?i)[ ._()（）【】\[\]-]*(?:第|EP?)?0*(\d{1,3})(?!\d|[pi]|bit|k\b)",
            stem[special.end() :],
        )
        if season not in (None, 0) or (suffix and ep is not None and int(suffix[1]) != ep):
            issues.append("特别篇与季集号冲突")
            break
        season = 0
        cut = min(cut, special.start())
        if suffix:
            ep = int(suffix[1])
            if _more_episodes(stem[special.end() + suffix.end() :]):
                issues.append("合并集号")
    if sidecar:
        if sidecar.get("conflicts"):
            issues.append("分集 NFO 编号冲突")
        for k, v in (("season", season), ("episode", ep)):
            recorded = sidecar.get(k)
            if recorded is not None and (
                type(recorded) is not int
                or recorded < 0
                or (not order and v is not None and recorded != v)
            ):
                issues.append("分集 NFO 编号冲突")
            elif recorded is not None and not order:
                if k == "season":
                    season = recorded
                else:
                    ep = recorded
    if season is None:
        season = folder_season
    if season is not None and folder_season is not None and season != folder_season:
        issues.append("季目录冲突")
    _, outer = _season_markers(outer_name)
    if (tag := SPECIAL.search(outer_name)) and tag.end() == len(outer_name):
        outer.add(0)
    outer_season = next(iter(outer)) if len(outer) == 1 else None
    if len(outer) > 1 or None in outer:
        issues.append("上级目录季号不明确")
    elif outer_season is not None:
        if season is not None and outer_season != season:
            issues.append("上级季号冲突")
        if season is None:
            season = outer_season
    if order == "absolute" and season is not None:
        issues.append("绝对集号与季集号冲突")
        season = None
    if order and (not ep or order != "absolute" and season is None):
        issues.append("发行顺序缺少原始编号")
    if ep == 0:
        issues.append("集号为零")
    return season, ep, cut, outer_season


def _titles(stem, cut, label, groups, disc, special):
    f = names(stem[:cut]) if not (disc or special) else ()
    if (tag := SPECIAL.search(label)) and tag.end() == len(label):
        label = label[: tag.start()]
    d = names(label) if label not in TYPES else ()
    from_nfo = [title for group in groups for title in group]
    unique = tuple(dict.fromkeys((*from_nfo, *f, *d)))
    if len(unique) > 1:
        unique = tuple(t for t in unique if len(t) > 1 and not (t.isdigit() and t not in d))
    return unique, f


def _required_titles(sources, episode):
    """Translations are alternatives within one NFO. Each independent NFO must agree."""
    groups = []
    for info in reversed(sources):
        terms = (term for key in ("originaltitle", "title") for term in names(info.get(key, "")))
        groups.append(tuple(dict.fromkeys(terms)))
    groups.append(names(episode.get("showtitle", "")))
    return tuple(group for group in groups if group)


def _extract_one(path, multi, nfos, en, stream, disc=False, table=None, unique=False):
    folder, seasons = _series(path)
    folder_season = seasons[0] if seasons else None
    label = "" if REVIEW_DIR.fullmatch(folder) else Path(folder).name
    stem = Path(path).stem
    stem_key = path_key(stem)
    flags = []
    if len(set(seasons)) > 1 or None in seasons:
        flags.append("季目录编号冲突")
    if SKIP_SAMPLE.search(stem) or SKIP_SAMPLE.search(label):
        flags.append("样片或花絮")
    directories = [label, *Path(path).parts[len(Path(folder).parts) : -1]]
    proof = [f"文件名 {Path(path).name}"]
    if any(directories):
        proof.append("目录名 " + " / ".join(filter(None, directories)))
    if table:
        proof.append(f"目录顺序配置 {table['order']} · TMDB tv/{table['id']} · {table['source']}")
    order, stem, absolute = _order_source(stem, directories, table, flags)
    label = _without_order(label)
    if disc:
        flags.append("蓝光原盘")
    if not label or label.casefold() in GENERIC or in_review(path) and len(path.split("/")) == 3:
        nfos = [(name, info) for name, info in nfos if name == stem_key]
    sources = []
    nfo = _scoped_nfo(nfos, stem_key, multi, flags, sources)
    if table and nfo.get("tmdb") and nfo["tmdb"] != table["id"]:
        flags.append("作品 NFO 标识冲突")
    groups = _required_titles(sources, en)
    proof.extend(_nfo_source("作品 NFO", n) for n in sources)
    if en:
        proof.append(_nfo_source("分集 NFO", en))
    season, ep, cut, outer_season = _parse_episode(
        stem, folder_season, label, en, flags, order, absolute
    )
    hint = next((x for x in Path(path).parts if x in TYPES), "")
    special = not ep and season == 0
    tv = (
        season is not None
        or (ep is not None and (multi or not stem.isdigit()))
        or bool(order)
        or nfo.get("type") == "tvshow"
        or bool(en)
        or hint == "TV Shows"
        or (hint == "Anime & Variety" and multi)
    )
    kind = "tv" if tv and not disc else "movie"
    if nfo.get("type") == "movie" and kind == "tv":
        flags.append("NFO 与类型冲突")
    if kind == "tv" and (ep is None or special):
        flags.append("特别篇集序待核实" if special else "缺少集号")
    titles, f = _titles(stem, cut, label, groups, disc, special)
    years = set(YEAR_RE.findall(DIMENSIONS.sub(" ", WORK_ID.sub("", label)))) - set(titles)
    if kind == "movie" or season in (1, None):
        fileyears = YEAR_RE.findall(DIMENSIONS.sub(" ", WORK_ID.sub("", stem)))
        if fileyears and fileyears[-1] not in titles:
            years.add(fileyears[-1])
    if nfo.get("year"):
        years.add(str(nfo["year"]))
    if len(years) > 1:
        flags.append("年份冲突")
    if not titles and not nfo.get("tmdb"):
        flags.append("缺少有效作品名")
    return Signal(
        path,
        folder,
        kind,
        titles,
        f,
        next(iter(years)) if len(years) == 1 else "",
        season,
        ep,
        folder_season,
        nfo.get("tmdb"),
        nfo.get("imdb", ""),
        stream,
        tuple(dict.fromkeys(flags)),
        en,
        groups[0] if groups else (),
        outer_season,
        order,
        nfo.get("tvdb"),
        tuple(proof),
        groups,
        unique,
    )


def extract(rows, streams, *, include=(), orders=()):
    """Select new, changed and pending files, plus explicit paths for comparison only."""
    from .discs import discover, protected_members

    groups = discover(rows)
    discs = protected_members(rows, groups)
    by_folder = defaultdict(list)
    shared = defaultdict(list)
    sidecars = defaultdict(list)
    containers = Counter()
    for p, r in rows.items():
        if p in discs or r["kind"] != "file" or r.get("change") == "system":
            continue
        path = Path(p)
        info = r.get("nfo")
        if info:
            name = path_key(path.stem)
            if (name, info.get("type")) in (("tvshow", "tvshow"), ("movie", "movie")):
                shared[parent(p)].append((name, info))
            sidecars[path_key(str(path.with_suffix("")))].append((path.stem, info))
        if path.suffix.lower() in VIDEO:
            by_folder[context(p)[0]].append(p)
            containers[path_key(str(path.with_suffix("")))] += 1
    signals = {}
    for folder, files in sorted(by_folder.items()):
        table = for_folder(folder, orders)
        for p in sorted(files):
            if not (eligible(p, rows[p]) or p in include):
                continue
            # Series metadata belongs to the work root. A file's own sidecar
            # belongs to the file even when one or more season directories intervene.
            key = path_key(str(Path(p).with_suffix("")))
            local = sidecars.get(key, ())
            nfos = list(shared.get(folder, ()))
            episode = {}
            if len(local) > 1:
                nfos.append((path_key(Path(p).stem), {"error": "multiple_nfo"}))
            elif local:
                stem, info = local[0]
                if info.get("type") == "episodedetails":
                    episode = info
                elif (path_key(stem), info) not in nfos:
                    nfos.append((path_key(stem), info))
            signals[p] = _extract_one(
                p,
                len(files) > 1,
                nfos,
                episode,
                streams.get(p, {}),
                table=table,
                unique=bool(episode and containers[key] == 1 and local[0][0] == Path(p).stem),
            )

    for group in groups:
        p = group.anchor
        if rows[p]["kind"] == "file" and (eligible(p, rows[p]) or p in include):
            signals[p] = _extract_one(p, False, (), {}, {}, disc=True)
    return signals
