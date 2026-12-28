"""Match shared, user-supplied work titles. No path ranking, episode inference or plan changes."""

import json
import re
import unicodedata
from collections import defaultdict

from .tree import require

_HAN = r"[\u3400-\u9fff\uf900-\ufaff]"
_SPACE = re.compile(rf"(?<={_HAN})\s+(?={_HAN})")
_WORDS = re.compile(r"[^\W_]+")
_LIMIT = 2 * 1024**2


def _unique(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result), "duplicate clues request key")
    return result


def _text(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 180
        and value == value.strip()
        and value.isprintable()
    )


def _work(work):
    require(
        isinstance(work, dict)
        and not work.keys() - {"kind", "id", "name", "year", "aliases", "source"}
        and work.get("kind") in ("movie", "tv")
        and type(work.get("id")) is int
        and work["id"] > 0
        and type(work.get("year")) is int
        and 1800 <= work["year"] <= 2199
        and _text(work.get("name"))
        and _text(work.get("source")),
        "expected a local work with kind, id, name, year and source",
    )
    aliases = work.get("aliases", [])
    require(
        isinstance(aliases, list) and len(aliases) <= 20 and all(map(_text, aliases)),
        "invalid work aliases",
    )
    return dict(work, aliases=aliases)


def _item(item):
    require(
        isinstance(item, dict)
        and not item.keys() - {"path", "ocr", "speech", "subtitle"}
        and isinstance(item.get("path"), str)
        and item["path"]
        and all(type(item.get(k, False)) is bool for k in ("ocr", "speech"))
        and ("subtitle" in item or item.get("ocr") or item.get("speech")),
        "select a review path and at least one explicit clue source",
    )
    if "subtitle" in item:
        s = item["subtitle"]
        require(
            (type(s) is int and s >= 0) or (isinstance(s, str) and s.lower().endswith(".srt")),
            "subtitle must name a relative SRT or a nonnegative stream index",
        )
    return item


def request(path):
    require(path.is_file() and not path.is_symlink(), "expected a local clues request")
    with path.open("rb") as stream:
        data = stream.read(_LIMIT + 1)
    require(len(data) <= _LIMIT, "clues request exceeds 2 MiB")
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    except RecursionError:
        raise ValueError("clues request nested too deeply") from None
    require(
        isinstance(obj, dict)
        and obj.keys() == {"catalog", "items"}
        and isinstance(obj["catalog"], list)
        and 1 <= len(obj["catalog"]) <= 500
        and isinstance(obj["items"], list)
        and 1 <= len(obj["items"]) <= 64,
        "expected 1–500 shared works and 1–64 explicitly selected videos",
    )
    works = list(map(_work, obj["catalog"]))
    items = list(map(_item, obj["items"]))
    require(len({(w["kind"], w["id"]) for w in works}) == len(works), "duplicate work")
    require(len({i["path"] for i in items}) == len(items), "duplicate clue target")
    return dict(catalog=works, items=items)


def _tokens(text):
    # Keep word boundaries. OCR can insert spaces between consecutive Han characters.
    folded = unicodedata.normalize("NFKC", text).casefold()
    return tuple(_WORDS.findall(_SPACE.sub("", folded)))


def _strong(words):
    text = "".join(words)
    return any(c.isalpha() for c in text) and (len(text) >= 4 or len(re.findall(_HAN, text)) >= 2)


class Titles:
    def __init__(self, catalog):
        self.catalog = catalog
        self.by_phrase = defaultdict(set)
        self.lengths = defaultdict(set)
        for index, work in enumerate(catalog):
            for name in [work["name"], *work.get("aliases", ())]:
                tokens = _tokens(name)
                if tokens:
                    self.by_phrase[tokens].add(index)
                    self.lengths[tokens[0]].add(len(tokens))

    def freeze(self, source):
        """Keep the first position of each matched phrase, never unrelated dialogue or raw frames."""
        record = source.copy()
        observations = record.pop("observations")
        hits, weak = {}, False
        for sample in observations:
            words = _tokens(sample["text"])
            for start, word in enumerate(words):
                for length in self.lengths.get(word, ()):
                    phrase = words[start : start + length]
                    if len(phrase) != length or phrase not in self.by_phrase:
                        continue
                    if not _strong(phrase):
                        weak = True
                        continue
                    if phrase not in hits:
                        hits[phrase] = dict(
                            phrase=" ".join(phrase), at_ms=sample["at_ms"], stream=str(sample["stream"])
                        )
        return dict(record, observed=len(observations), weak=weak, hits=[hits[k] for k in sorted(hits)])

    def evaluate(self, item):
        matches = defaultdict(list)
        sources = []
        weak = failed = False
        for obs in item["sources"]:
            source = obs.copy()
            hits = source.pop("hits")
            weak |= source.pop("weak")
            failed |= source["status"] not in ("ok", "empty")
            for hit in hits:
                for candidate in self.by_phrase[tuple(hit["phrase"].split())]:
                    matches[candidate].append(dict(hit, source=source["source"]))
            sources.append(source)
        candidates = [dict(self.catalog[i], matches=matches[i]) for i in sorted(matches)]
        if failed:
            status, reason = "unavailable", "所选来源未全部测得，已有提示不足以消歧"
        elif len(candidates) > 1:
            status, reason = "ambiguous", "命中多部作品，需排查同名翻拍、别名和来源冲突"
        elif candidates:
            status, reason = "unique", "目录中仅一部作品命中完整名称或别名，仍需独立核实"
            if candidates[0]["kind"] == "tv":
                reason += "。剧名不能确定季号和集号"
        elif weak:
            status, reason = "none", "仅命中短词或数字，不能单独作为作品依据"
        else:
            status, reason = "none", "没有命中目录中的完整名称或别名"
        return dict(item, sources=sources, candidates=candidates, status=status, reason=reason)
