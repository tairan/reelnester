"""Parse v1 preferences once and require canonical values on offline replay."""

import re
import tomllib
from pathlib import Path

from .naming import TAGS
from .tree import require

_PREFERENCES = ("picture", "original", "language", "space", "compatibility")
_FIELDS = {"schema", "version", "preference", "scope", "template"}
_WORK = re.compile(r"(?:movie|tv)/[1-9][0-9]*")
# Stream language codes only. Keep distinct spoken languages (cmn, yue) separate.
_CODES = (
    "zho zh chi",
    "eng en",
    "jpn ja",
    "kor ko",
    "fra fr fre",
    "deu de ger",
    "spa es",
    "ita it",
    "rus ru",
    "por pt",
    "ara ar",
    "nld nl dut",
    "tha th",
    "vie vi",
    "hin hi",
    "tur tr",
    "swe sv",
    "pol pl",
    "cmn",
    "yue",
)
_ALIASES = {alias: group.split()[0] for group in _CODES for alias in group.split()}


def language_code(value):
    """Return None for missing or unrecognized tags, including und and mul."""
    if isinstance(value, str) and value.isascii():
        return _ALIASES.get(value.lower())


def validate(rules):
    """Reject malformed or noncanonical saved rules instead of silently changing them."""
    require(isinstance(rules, dict), "expected a policy object")
    preference = rules.get("preference")
    require(preference in _PREFERENCES, "unknown policy preference")
    require(
        ("languages" in rules) == (preference == "language"),
        "policy languages must be provided for the language preference only",
    )
    expected = _FIELDS | {"languages"} if preference == "language" else _FIELDS
    require(rules.keys() == expected, "missing or unexpected policy fields")
    require(type(rules["schema"]) is int and rules["schema"] == 1, "unsupported policy schema")
    version = rules["version"]
    require(
        isinstance(version, str) and re.fullmatch(r"[^\W_][\w.+-]{0,47}", version),
        "policy version needs 1-48 letters, digits, or ._+- and must start with a letter or digit",
    )
    require(rules["template"] in ("inherit", "default", *TAGS), "unknown policy template")
    scope = rules["scope"]
    require(
        scope == ["*"]
        or (
            isinstance(scope, list)
            and scope
            and all(isinstance(key, str) and _WORK.fullmatch(key) for key in scope)
            and scope == sorted(set(scope))
        ),
        "policy scope needs ['*'] or sorted unique movie/ID or tv/ID keys",
    )
    if preference == "language":
        codes = rules["languages"]
        require(
            isinstance(codes, list)
            and codes
            and all(isinstance(code, str) and language_code(code) == code for code in codes)
            and len(set(codes)) == len(codes),
            "expected unique supported policy languages in preference order",
        )


def load(path):
    with Path(path).open("rb") as stream:
        rules = tomllib.load(stream)
    rules.setdefault("template", "inherit")
    scope = rules.get("scope")
    if isinstance(scope, list) and all(isinstance(key, str) for key in scope):
        scope.sort()
    if isinstance(rules.get("languages"), list):
        rules["languages"] = [language_code(code) for code in rules["languages"]]
    validate(rules)
    return rules


def applies(rules, key):
    if rules is None or not isinstance(key, str) or not _WORK.fullmatch(key):
        return False
    return rules["scope"] == ["*"] or key in rules["scope"]


def naming_for(default, rules, key):
    if not applies(rules, key) or rules["template"] == "inherit":
        return default
    return "" if rules["template"] == "default" else rules["template"]
