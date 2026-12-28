"""Language markers in filenames and known subtitle subdirectories."""

import re
from pathlib import PurePosixPath

from .tree import parent

SUBDIRS = {"sub", "subs", "subtitles"}
_SIMPLIFIED = {
    "hans",
    "chs",
    "zhs",
    "cn",
    "simplified",
    "简体",
    "简中",
    "简体中文",
    "chseng",
    "chsengyy",
}
_TRADITIONAL = {"hant", "cht", "zht", "tw", "hk", "traditional", "繁体", "繁中", "繁体中文", "chteng"}
_BILINGUAL = {"chseng", "chteng", "chsengyy", "中英", "中英双语", "中英字幕"}
_ALIASES = (
    "zh zho chi chinese cmn yue mandarin cantonese 中文",
    "en eng english us gb 英文 英语",
    "ja jpn jp japanese 日文 日语",
    "ko kor korean 韩文 韩语",
    "fr fra fre french",
    "de deu ger german",
    "es spa esp spanish",
    "it ita italian",
    "ru rus russian",
    "pt por ptbr portuguese",
    "ar ara arabic",
    "nl nld dut dutch",
    "th tha thai",
    "vi vie vietnamese",
    "hi hin hindi",
    "tr tur turkish",
    "sv swe swedish",
    "pl pol polish",
)
_PRIMARY = {name: line.split()[0] for line in _ALIASES for name in line.split()}
_PRIMARY.update(dict.fromkeys(_SIMPLIFIED | _TRADITIONAL, "zh"))
LABELS = set(_PRIMARY) | _BILINGUAL | {"br", "mx", "lat", "sdh", "default", "forced", "cc", "双语"}


def _tokens(text):
    return set(re.split(r"[ ._&+-]", text.casefold()))


def languages(tags):
    tokens = _tokens(tags)
    values = {_PRIMARY[t] for t in tokens if t in _PRIMARY}
    if tokens & _BILINGUAL:
        values.update(("zh", "en"))
    return values


def subtitle_folder(path):
    """Resolve only language and accessibility subdirectories below a known subtitle folder."""
    folder = PurePosixPath(path).parent
    for directory in (folder, *folder.parents):
        if directory.name.casefold() in SUBDIRS:
            return parent(str(directory))
        if not _tokens(directory.name) <= LABELS:
            break
    return parent(str(path))


def _layers(path, suffix):
    branch = PurePosixPath(path).parent.relative_to(subtitle_folder(path))
    return (*branch.parts[1:], suffix.lstrip("."))


def subtitle_tags(path, suffix):
    return ".".join(filter(None, _layers(path, suffix)))


def conflicting_labels(path, suffix):
    common = None
    for layer in _layers(path, suffix):
        if tags := languages(layer):
            common = tags if common is None else common & tags
            if not common:
                return True
    tokens = _tokens(subtitle_tags(path, suffix))
    return bool(tokens & _SIMPLIFIED and tokens & _TRADITIONAL)
