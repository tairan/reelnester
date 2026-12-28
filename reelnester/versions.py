"""Release labels shared by archive naming and subtitle ownership."""

import re
from pathlib import PurePosixPath

from .catalog import title_key, work_titles
from .signals import ORDER, SPECIAL, code
from .tree import norm

EDITS = {"Extended", "Director Cut", "Uncut", "NC-17", "Theatrical", "Final Cut"}
VERSION_MARKERS = (
    (r"DV|DOVI|Dolby[ .-]?Vision", "DV"),
    (r"HDR10\+", "HDR10+"),
    (r"HDR10(?!\+)", "HDR10"),
    (r"HDR", "HDR"),
    (r"SDR", "SDR"),
    (r"DVDScr", "DVDScr"),
    (r"EXTENDED|加长版", "Extended"),
    (r"Director(?:['’]?s)?[ .-]?Cut|导演剪辑版", "Director Cut"),
    (r"UNCUT", "Uncut"),
    (r"THEATRICAL|院线版", "Theatrical"),
    (r"FINAL[ .-]?CUT|终极剪辑版", "Final Cut"),
    (r"NC-17", "NC-17"),
    (r"HQCAM|CAMRip", "CAM"),
    (r"REMUX", "REMUX"),
    (r"国粤双语", "国粤双语"),
    (r"国语", "国语"),
)


_PATTERNS = [
    (re.compile(rf"(?i)(?<![a-z0-9])(?:{pattern})(?![a-z0-9])"), label)
    for pattern, label in VERSION_MARKERS
]


def has_marker(text):
    return any(pattern.search(text) for pattern, _ in _PATTERNS)


def _without_titles(text, titles, year=""):
    """Match each spelling once. Keep subsequent release tags, even if they repeat a title."""
    if not titles:
        return text
    # Match the same NFC spellings as intake, without rewriting a source path.
    original, text = text, norm(text)
    # A change of script can separate two titles without whitespace.
    words = list(re.finditer(r"[A-Za-z0-9]+|[^\W_A-Za-z0-9]+", text))
    limit = max(map(len, titles))
    parts, offset = [], 0
    for index, first in enumerate(words):
        if first.start() < offset:
            continue
        if not titles or (parts and first[0] == year):
            break
        match = None
        key = ""
        for word in words[index:]:
            key += title_key(word[0])
            if len(key) > limit:
                break
            if key and key in titles:
                match = key, word.end()
        if match:
            # A bare tag after a matched title is release evidence, even when
            # the catalog happens to list the same word as an alternate title.
            if parts and any(p.fullmatch(text[first.start() : match[1]]) for p, _ in _PATTERNS):
                continue
            parts.append(text[offset : first.start()])
            name, offset = match
            titles.remove(name)
    return " ".join([*parts, text[offset:]]) if parts else original


def release_text(stem, media):
    """A work or episode can itself be called Final Cut or Uncut Garden."""
    if not media or not media.get("name"):
        return stem
    titles = work_titles(media)
    titles.update(title_key(t) for t in media.get("source_titles", []))
    if media["kind"] != "tv":
        return _without_titles(stem, titles, media.get("year"))
    # Use the same number boundaries as intake, including Chinese season numbers,
    # absolute orders and numbered specials. Keep episode names out of the series prefix.
    mark = code(stem)[2]
    for match in ORDER.finditer(stem):
        if match["number"]:
            mark = min(mark, match.start())
    if mark == len(stem) and (special := SPECIAL.search(stem)):
        mark = special.start()
    episodes = {title_key(media[k]) for k in ("episode_name", "episode_en") if media.get(k)}
    return _without_titles(stem[:mark], titles, media.get("year")) + _without_titles(
        stem[mark:], episodes
    )


def markers(path, media):
    stem = release_text(PurePosixPath(path).stem, media)
    return [label for pattern, label in _PATTERNS if pattern.search(stem)]


def split_edits(stem):
    """Remove cut aliases before inspecting the remaining technical markers."""
    labels = set()
    for pattern, label in _PATTERNS:
        if label in EDITS:
            stem, count = pattern.subn(" ", stem)
            if count:
                labels.add(label)
    return labels, stem
