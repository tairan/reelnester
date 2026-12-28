"""Read a user-selected JSON object without creating files or resolving links."""

import json
import math

from .metadata_files import regular, unique_keys
from .tree import require


def _finite(raw):
    number = float(raw)
    require(math.isfinite(number), "non-finite JSON number")
    return number


def _check(value, depth=0):
    require(depth <= 64, "JSON nested too deeply")
    if isinstance(value, dict):
        for name, child in value.items():
            name.encode()
            _check(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _check(child, depth + 1)
    elif isinstance(value, str):
        # Unicode escapes may introduce lone surrogates even in valid UTF-8.
        value.encode()


def load(path, *, limit=None):
    """Allow large native snapshots. External responses have their own byte limit."""
    data = regular(path, path.lstat().st_size if limit is None else limit)
    try:
        doc = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=unique_keys,
            parse_constant=_finite,
            parse_float=_finite,
        )
        require(isinstance(doc, dict), "expected a JSON object")
        _check(doc)
        return doc
    except RecursionError as error:
        raise ValueError("JSON nested too deeply") from error
