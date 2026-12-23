"""Small local JSON boundary shared by providers, plans and evidence."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path: Path, value) -> None:
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def write_text(path: Path, text: str) -> None:
    """Do not publish half-written reports on a failed or interrupted export."""
    path.parent.mkdir(parents=True, exist_ok=True)
    f = tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False)
    try:
        with f:
            f.write(text)
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)
