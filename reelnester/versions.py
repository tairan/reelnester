"""Release labels shared by archive naming and subtitle ownership."""

import re
from pathlib import PurePosixPath

from .catalog import title_key, work_titles
from .signals import EO, SE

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


def _without_title(text, titles):
    """Mask the first complete verified title once, preferring the longest spelling."""
    if not titles:
        return text
    words = list(re.finditer(r"[^\W_]+", text))
    limit = max(map(len, titles))
    for index, first in enumerate(words):
        end = None
        key = ""
        for word in words[index:]:
            key += title_key(word[0])
            if len(key) > limit:
                break
            if key and key in titles:
                end = word.end()
        if end:
            return text[: first.start()] + " " + text[end:]
    return text


def release_text(stem, media):
    """A work or episode can itself be called Final Cut or Uncut Garden."""
    if not media or not media.get("name"):
        return stem
    titles = work_titles(media)
    if media["kind"] == "tv" and (code := SE.search(stem) or EO.search(stem)):
        episodes = {title_key(media[k]) for k in ("episode_name", "episode_en") if media.get(k)}
        return (
            _without_title(stem[: code.start()], titles)
            + code[0]
            + _without_title(stem[code.end() :], episodes)
        )
    return _without_title(stem, titles)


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
