"""Build a bounded, additive NFO candidate without writing to the media library."""

import re
from xml.etree import ElementTree as ET

from .tree import require

_ROOTS = {"movie": "movie", "tvshow": "tvshow", "season": "season", "collection": "set"}
_FIELDS = ("title", "originaltitle", "plot", "year")
_LIMIT = 1 << 20
_OTHER_ART = {
    "actor",
    "person",
    "banner",
    "fanart",
    "background",
    "backdrop",
    "landscape",
    "logo",
    "clearlogo",
    "clearart",
    "discart",
    "episode",
}


class _NFOBuilder(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        # Reject declarations in the parser, including UTF-16 input, before entity expansion.
        raise ValueError("NFO document types are not supported")


def _parse(data):
    require(type(data) is bytes and len(data) <= _LIMIT, "invalid or oversized NFO")
    parser = ET.XMLParser(target=_NFOBuilder(insert_comments=True, insert_pis=True))
    try:
        return ET.fromstring(data, parser=parser)
    except (ET.ParseError, LookupError, ValueError):
        raise ValueError("invalid NFO XML") from None


def _valid_id(value):
    return type(value) is int and 0 < value < 10**12


def _validate(kind, ident, season, fields, members, locked):
    require(type(kind) is str and kind in _ROOTS and _valid_id(ident), "invalid NFO identity")
    if kind == "season":
        require(type(season) is int and 0 <= season <= 999, "invalid season")
    else:
        require(season is None, "unexpected season")
    require(type(fields) is dict and "title" in fields, "missing NFO title")
    for key, value in fields.items():
        require(key in _FIELDS and type(value) is str and value.strip(), "invalid NFO field")
        require(
            not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", value),
            "invalid XML text",
        )
    require("year" not in fields or re.fullmatch(r"[0-9]{4}", fields["year"]), "invalid year")
    require(type(locked) is list and all(key in _FIELDS for key in locked), "invalid NFO locks")
    require(
        type(members) is list
        and bool(members) == (kind == "collection")
        and all(_valid_id(n) for n in members)
        and len(set(members)) == len(members),
        "invalid collection members",
    )


def _text(node):
    require(not len(node), "expected plain text in NFO field")
    return node.text or ""


def _number(nodes, *, season=False):
    values = set()
    for node in nodes:
        match = re.fullmatch(r"[Ss]?([0-9]{1,9})" if season else r"([0-9]{1,12})", _text(node).strip())
        require(match is not None, "invalid numeric NFO identity")
        value = int(match[1])
        require(value <= 999 if season else value > 0, "invalid NFO identity")
        values.add(value)
    require(len(values) == 1, "missing or conflicting NFO identity")
    return values.pop()


def _tmdb_nodes(root):
    return root.findall("tmdbid") + [
        node for node in root.findall("uniqueid") if node.get("type", "").strip().lower() == "tmdb"
    ]


def _check_identity(root, kind, ident, season):
    require(root.tag == _ROOTS[kind], "NFO type mismatch")
    ids = _tmdb_nodes(root)
    if kind == "season":
        # A season's own TMDB ID belongs to a separate namespace from its series.
        if ids:
            _number(ids)
        ids = root.findall("showtmdbid")
        number = _number(root.findall("seasonnumber") + root.findall("season"), season=True)
        require(number == season, "NFO season mismatch")
    require(_number(ids) == ident, "NFO TMDB identity mismatch")


def _flag(value):
    value = value.strip().lower()
    require(value in ("1", "0", "true", "false"), "invalid NFO lock")
    return value in ("1", "true")


def _locked(root):
    return _flag(root.get("lockdata", "false")) or any(_flag(_text(n)) for n in root.findall("lockdata"))


def artwork(data, season, *, inherited=False):
    """Return evidence of an existing poster, never follow an NFO reference."""
    root = _parse(data)
    locked = _locked(root)
    for prefix in ("", "art/"):
        for role in ("poster", "thumb"):
            for index, node in enumerate(root.findall(prefix + role), 1):
                name = f"{prefix}{role}[{index}]"
                role_type = node.get("type", "").strip().lower()
                if role_type in _OTHER_ART or node.get("aspect", "").strip().lower() not in (
                    "",
                    "poster",
                ):
                    continue
                marker = node.get("season")
                if marker is not None or role_type == "season":
                    if season is None:
                        continue
                    if not re.fullmatch("[0-9]{1,3}", (marker or "").strip()):
                        yield name, "hold"
                        continue
                    if int(marker) != season:
                        continue
                elif inherited:
                    continue
                if locked or _flag(node.get("locked", "false")):
                    yield name, "locked"
                elif (node.text or "").strip() or any(
                    node.get(attr, "").strip() for attr in ("src", "url", "preview")
                ):
                    yield name, "keep"


def _change(before, proposed, locked):
    if locked:
        action = "locked"
    elif before == proposed:
        action = "same"
    elif before.strip() or not proposed:
        action = "keep"
    else:
        action = "add"
    return {"before": before, "after": proposed if action == "add" else before, "action": action}


def _add_id(root, ident):
    ET.SubElement(root, "uniqueid", type="tmdb", default="true").text = str(ident)


def render(kind, ident, season, fields, members, locked, existing):
    """Return candidate bytes only for additions, plus the effective values for review."""
    _validate(kind, ident, season, fields, members, locked)
    new = existing is None
    if new:
        root = ET.Element(_ROOTS[kind])
        if kind == "season":
            ET.SubElement(root, "showtmdbid").text = str(ident)
            ET.SubElement(root, "seasonnumber").text = str(season)
        else:
            _add_id(root, ident)
    else:
        root = _parse(existing)
        _check_identity(root, kind, ident, season)

    whole = _locked(root)
    changes = {"id": _change("" if new else str(ident), str(ident), whole)}
    if kind == "season":
        changes["season"] = _change("" if new else str(season), str(season), whole)
    if whole:
        changes["lockdata"] = _change("true", "true", True)
    for key in _FIELDS:
        nodes = root.findall(key)
        require(len(nodes) <= 1, "ambiguous NFO field")
        node = nodes[0] if nodes else None
        protected = whole or key in locked or (node is not None and _flag(node.get("locked", "false")))
        before = _text(node) if node is not None else ""
        change = changes[key] = _change(before, fields.get(key, ""), protected)
        if change["action"] == "add":
            if node is None:
                node = ET.SubElement(root, key)
            node.text = change["after"]

    if kind == "collection":
        movies = root.findall("movie")
        ids = [_number(_tmdb_nodes(node)) for node in movies]
        require(len(ids) == len(set(ids)), "duplicate NFO collection member")
        protected = whole or any(_flag(n.get("locked", "false")) for n in movies)
        change = changes["members"] = _change(
            ",".join(map(str, ids)), ",".join(map(str, members)), protected
        )
        if change["action"] == "add":
            for member in members:
                _add_id(ET.SubElement(root, "movie"), member)

    if not any(change["action"] == "add" for change in changes.values()):
        return None, changes
    require(changes["title"]["after"].strip(), "cannot emit NFO without title")
    if new:
        ET.indent(root)
    try:
        data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    except RecursionError:
        raise ValueError("NFO nesting too deep") from None
    # XML parsers normalize literal carriage returns to line feeds, including in locked text.
    data = data.replace(b"\r", b"&#13;")
    _parse(data)
    return data, changes
