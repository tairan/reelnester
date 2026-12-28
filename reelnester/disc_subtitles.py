"""Resolve optical-disc subtitles without assigning a shared directory to any disc."""

import re
from collections import defaultdict
from pathlib import PurePosixPath as Path

from .companions import _LABELS, _SUBDIRS, _SUBS, _names
from .layout import download_marker
from .tree import parent, path_key

LABEL = re.compile(r"(.+?)[ ._-]+(?:\(([0-9]{4})\)|([0-9]{4}))")
NUMBER = re.compile(r"(?i)(?:disc|disk|dvd|bd)[ ._-]*(\d{1,3})")


def subtitles(rows, root, paths, owners, videos):
    """Return paths per owner, owners to hold, and ambiguous captions to keep in place."""
    linked = {owner: set() for owner in owners}
    held, guarded = set(), set()
    if not owners or not paths:
        return linked, held, guarded

    # A numbered directory and its movie are two names for a single disc set.
    folder = path_key(Path(root).name)
    movie = path_key(Path(root).parent.name)
    numbered = NUMBER.fullmatch(folder) and {movie, folder} <= owners
    label = movie if numbered else folder
    match = LABEL.fullmatch(label) if label in owners else None
    shared = bool(videos or len(owners) > (2 if numbered else 1))

    branches = defaultdict(set)
    prefix = root + "/" if root else ""
    for p in paths:
        if p.startswith(prefix):
            name = p[len(prefix) :].partition("/")[0]
            if name.casefold() in _SUBDIRS:
                branches[prefix + name].add(p)

    for branch, contents in branches.items():
        claimed, unbound = set(), set()
        mixed = branch not in contents or rows[branch]["kind"] != "dir"
        files = contents - {branch}
        for p in files:
            item = Path(p)
            if download_marker(item):
                mixed = True
                item = item.with_suffix("")
            ext = item.suffix.casefold()
            # Deeper captions still belong to the hold. Only a flat directory can move.
            mixed |= parent(p) != branch
            if ext not in _SUBS:
                mixed = True
                continue
            stems = {stem for stem, _ in _names(item.stem, ext)}
            candidates = stems & owners
            if numbered and folder in candidates:
                candidates.remove(folder)
                candidates.add(movie)
            if match and (
                match[1] in stems
                or all(s in _LABELS for s in re.split(r"[._&+-]", item.stem.casefold()))
            ):
                # Short titles and language-only names require a movie-specific folder.
                candidates.add(label)
                mixed |= shared
            ordinary = stems & videos
            claimed.update(candidates)
            if len(candidates) == 1:
                # Keep even a disputed file in this disc's held inventory. If a neighboring
                # video moves away, the next preview must see the same disc members.
                linked[next(iter(candidates))].add(p)
            elif candidates or len(ordinary) != 1:
                unbound.add(p)
            mixed |= len(candidates) != 1 or bool(ordinary) or rows[p]["kind"] != "file"

        if not files and match and not shared:
            claimed.add(label)
        if not mixed and len(claimed) == 1:
            linked[next(iter(claimed))].add(branch)
        else:
            guarded.update(unbound)
            # An unassigned subtitle must not be released by the last possible owner moving away.
            held.update(claimed or (owners if unbound else set()))
    return linked, held, guarded
