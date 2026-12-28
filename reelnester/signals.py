"""Local signal extraction. It is intentionally independent of network and storage."""

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .tree import parent, path_key, reserved_path

VIDEO = set(".mkv .mp4 .avi .ts .m4v .mov .wmv .rmvb .m2ts .iso .flv .webm .mpg .mpeg".split())
TYPES = {"Movies": "movie", "TV Shows": "tv", "Anime & Variety": "tv"}
AREA = "_Review/NeedsIdentification"
PROTECTED = {"x-art", "books"}


REVIEW_DIR = re.compile(r"_Review/NeedsIdentification(?:-\d+)?")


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
YEAR_RE = re.compile(r"(?<!\d)(?:19\d\d|20[012]\d)(?!\d)")
CUT = re.compile(
    r"(?i)(?<![A-Za-z])(?:HD(?:TV)?\d{0,4}P?|BD(?:rip)?\d{0,4}P?|720[pP]|1080[pP]|2160[pP]|4K\b|UHD|H[ .]?26[45]|10bit|8bit|WEB(?:[ .-]?DL|rip)?\b|B[lL]u[ -]?ray|NF\b|AAC\b|DDP?\d|AVC|SDR|HDR|REMUX|HEVC|真4K|HQCAM|D[Ss]cr|EXTENDED|TrueHD|KOREAN\b|director.s cut|HMAX|HR-HDTV|DVDScr|D9\b)|"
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


EPISODE_JOIN = r"[-~～至到–—－&+、,，]"


def _more_episodes(rest):
    return bool(
        SE.search(rest)
        or EO.search(rest)
        or re.match(rf"(?i)[\s._]*(?:EP?\d|{EPISODE_JOIN}\s*(?:第|EP?)?\d{{1,3}}(?![\dpi]))", rest)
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
    text = CUT.split(text, 1)[0]
    text = re.split(r"[(（]|" + CN_SEASON, text, maxsplit=1)[0]
    yrs = list(YEAR_RE.finditer(text))
    if yrs and yrs[-1].start() > 0:
        text = text[: yrs[-1].start()]
    text = re.sub(r"(?i)(?:\s+-[a-z\d-]+|\s+V\s*2|\s+全季)$", "", text.strip())
    text = re.sub(r"[._]+", " ", text).strip(" ._-[]")
    text = re.sub(r"\s+", " ", text)
    pieces = re.split(
        r"(?<=[一-龥])(?=[A-Za-z])|(?<=[一-龥])[\s-]+(?=[A-Za-z])|(?<=[A-Za-z\d])[ -]+(?=[一-龥])|(?<=[一-龥]\d)\s+(?=[A-Za-z])|(?<=[一-龥])\s+(?=[一-龥])",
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
    """Optical discs have one identity. A partial scan must never split one."""
    roots = set()
    shared = set()
    folders = {p for p, row in rows.items() if row["kind"] == "dir"}
    for path in rows:
        if "bdmv" in path.casefold() or "video_ts" in path.casefold():
            folders.update(str(d) for d in Path(path).parents[:-1])
    for p in folders:
        if Path(p).name.casefold() not in {"bdmv", "video_ts"}:
            continue
        base = parent(p)
        if not base or Path(base).name.casefold() in GENERIC or REVIEW_DIR.fullmatch(base):
            shared.add(base)
        else:
            roots.add(base)
    if shared:
        for p, r in rows.items():
            if (
                r["kind"] == "dir"
                and parent(p) in shared
                and Path(p).name.casefold()
                in {"bdmv", "video_ts", "audio_ts", "certificate", "uhd!", "aacs"}
            ):
                roots.add(p)
    return {p for p in rows if any(str(d) in roots for d in Path(p).parents)} if roots else set()


def context(path):
    parts = Path(path).parts[:-1]
    if "BDMV" in parts:
        return "/".join(parts[: parts.index("BDMV")]), None
    if not parts:
        return "", None
    tag = parts[-1]
    if tag.casefold() in SPECIALS:
        return "/".join(parts[:-1]), 0
    match = SEASON.fullmatch(tag)
    if match:
        return "/".join(parts[:-1]), number(match[1] or match[2])
    return "/".join(parts), None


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
                "分集 NFO 编号冲突",
                "作品 NFO 标识冲突",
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


def _scoped_nfo(meta, stem, multi, issues):
    """A feature NFO belongs to one file. A show NFO belongs to its immediate series only."""
    scoped = [
        n
        for name, n in sorted(meta, key=lambda item: (item[0] == stem, item[0]))
        if (
            name == stem
            or name == "tvshow"
            and n["type"] == "tvshow"
            or not multi
            and name == "movie"
            and n["type"] == "movie"
        )
    ]
    if any(n.get("conflicts") for n in scoped) or any(
        len({n[k] for n in scoped if n.get(k)}) > 1 for k in ("type", "tmdb", "imdb", "year")
    ):
        issues.append("作品 NFO 标识冲突")
    return {key: value for nfo in scoped for key, value in nfo.items()}


def _parse_episode(stem, folder_season, outer_name, sidecar, issues):
    season, ep, cut, multi_ep = code(stem)
    if multi_ep:
        issues.append("合并集号")
    if sidecar:
        if sidecar.get("conflicts"):
            issues.append("分集 NFO 编号冲突")
        for k, v in (("season", season), ("episode", ep)):
            recorded = sidecar.get(k)
            if recorded is not None and (
                type(recorded) is not int or recorded < 0 or (v is not None and recorded != v)
            ):
                issues.append("分集 NFO 编号冲突")
            elif recorded is not None:
                if k == "season":
                    season = recorded
                else:
                    ep = recorded
    if season is None:
        season = folder_season
    if season is not None and folder_season is not None and season != folder_season:
        issues.append("季目录冲突")
    _, outer = _season_markers(outer_name)
    outer_season = next(iter(outer)) if len(outer) == 1 else None
    if len(outer) > 1 or None in outer:
        issues.append("上级目录季号不明确")
    elif outer_season is not None:
        if season is not None and outer_season != season:
            issues.append("上级季号冲突")
        if season is None:
            season = outer_season
    if ep == 0:
        issues.append("集号为零")
    return season, ep, cut, outer_season


def _titles(stem, cut, label, nfo, ep_nfo, disc, special):
    f = names(stem[:cut]) if not (disc or special) else ()
    d = names(label) if label not in TYPES else ()
    candidates = (nfo.get("originaltitle"), nfo.get("title"), ep_nfo.get("showtitle"))
    from_nfo = [x for t in candidates if t for x in names(str(t))]
    unique = tuple(dict.fromkeys((*from_nfo, *f, *d)))
    if len(unique) > 1:
        unique = tuple(t for t in unique if len(t) > 1 and not (t.isdigit() and t not in d))
    return unique, f


def _required_titles(stem, scoped, episode):
    # Do not let a generic movie.nfo or tvshow.nfo vouch for a different file.
    if episode.get("showtitle") and not episode.get("tmdb"):
        return names(episode["showtitle"])
    for name, info in scoped:
        if name == stem and not (info.get("tmdb") or info.get("imdb")):
            return tuple(t for k in ("title", "originaltitle") for t in names(info.get(k, "")))
    return ()


def _extract_one(path, multi, nfos, en, stream, disc=False):
    folder, folder_season = context(path)
    label = "" if REVIEW_DIR.fullmatch(folder) else Path(folder).name
    stem = Path(path).stem
    stem_key = path_key(stem)
    flags = []
    if SKIP_SAMPLE.search(stem) or SKIP_SAMPLE.search(label):
        flags.append("样片或花絮")
    if disc:
        flags.append("蓝光原盘")
    if not label or label.casefold() in GENERIC or in_review(path) and len(path.split("/")) == 3:
        nfos = [(name, info) for name, info in nfos if name == stem_key]
    nfo = _scoped_nfo(nfos, stem_key, multi, flags)
    season, ep, cut, outer_season = _parse_episode(stem, folder_season, label, en, flags)
    hint = next((x for x in Path(path).parts if x in TYPES), "")
    special = ep is None and bool(re.search(r"(?i)\bspecial\b|圣诞篇|圣诞特辑", stem))
    tv = (
        season is not None
        or (ep is not None and (multi or not stem.isdigit()))
        or special
        or nfo.get("type") == "tvshow"
        or bool(en)
        or hint == "TV Shows"
        or (hint == "Anime & Variety" and multi)
    )
    kind = "tv" if tv and not disc else "movie"
    if nfo.get("type") == "movie" and kind == "tv":
        flags.append("NFO 与类型冲突")
    if kind == "tv" and ep is None:
        flags.append("特别篇集序待核实" if special else "缺少集号")
    titles, f = _titles(stem, cut, label, nfo, en, disc, special)
    years = set(YEAR_RE.findall(label)) - set(titles)
    if kind == "movie" or season in (1, None):
        fileyears = YEAR_RE.findall(stem)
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
        tuple(flags),
        en,
        _required_titles(stem_key, nfos, en),
        outer_season,
    )


def extract(rows, streams, *, include=()):
    """Select new, changed and pending files, plus explicit paths for comparison only."""
    discs = disc_members(rows)
    by_folder = defaultdict(list)
    scoped = defaultdict(list)
    episodes = {}
    for p, r in rows.items():
        if r["kind"] != "file" or r.get("change") == "system":
            continue
        info = r.get("nfo", {})
        if info.get("type") in {"tvshow", "movie"}:
            scoped[parent(p)].append((path_key(Path(p).stem), info))
        if info.get("type") == "episodedetails":
            episodes[path_key(str(Path(p).with_suffix("")))] = info
        if Path(p).suffix.lower() in VIDEO:
            by_folder[context(p)[0]].append(p)
    return {
        p: _extract_one(
            p,
            len(files) > 1,
            scoped[folder],
            episodes.get(path_key(str(Path(p).with_suffix(""))), {}),
            streams.get(p, {}),
            p in discs,
        )
        for folder, files in sorted(by_folder.items())
        for p in sorted(files)
        if eligible(p, rows[p]) or p in include
    }
