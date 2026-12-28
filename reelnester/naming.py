"""Versioned media-server identifiers, used only after a work has been verified."""

import re

from .tree import require

TAGS = {
    "plex-v1": "{tmdb-%d}",
    "jellyfin-v1": "[tmdbid-%d]",
    "emby-v1": "[tmdbid=%d]",
    "kodi-v1": "{tmdb=%d}",
}

# The series ID is a work identifier. Do not treat it as a release year or
# copy it to the episode filename, where it could describe the episode itself.
WORK_ID = re.compile(r" (?:\{tmdb[-=]([1-9][0-9]*)\}|\[tmdbid[-=]([1-9][0-9]*)\])")


def check_naming(value):
    require(isinstance(value, str) and (not value or value in TAGS), "unknown naming preset")


def work_label(folder):
    """Split a trailing identifier without granting it authority over a match."""
    match = WORK_ID.search(folder)
    if match and match.end() == len(folder):
        return folder[: match.start()], match[1] or match[2]
    return folder, ""
