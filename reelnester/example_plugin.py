"""Standalone example. Only the standard library and the v1 wire format are used."""

import argparse
import hashlib
import json
import stat
import sys
from pathlib import Path


def _lookup(items):
    catalog = [
        ("Night Ferry", "tv/901", "2019"),
        ("Blue Observatory", "movie/902", "2020"),
    ]
    return dict(
        candidates=[
            dict(
                item_id=item["item_id"], work=work, title=title, year=year, source="Synthetic catalog 1"
            )
            for item in items
            for title, work, year in catalog
            if title in item["titles"] and work.startswith(item["kind"] + "/")
        ]
    )


def _observe(items, root):
    """Stat only selected regular files. Omit inaccessible or non-regular entries."""
    if not root or root.is_symlink() or not root.is_dir():
        raise ValueError("specify a local storage directory with --root")
    results = []
    for item in items:
        path = root
        try:
            parts = item["source"].split("/")
            if any(not part or part.startswith(".") or "\\" in part for part in parts):
                raise ValueError("expected visible relative paths")
            for part in parts:
                path = path / part
                info = path.lstat()
                if stat.S_ISLNK(info.st_mode):
                    break
            else:
                if stat.S_ISREG(info.st_mode):
                    results.append(
                        dict(
                            item_id=item["item_id"],
                            state="present",
                            size=info.st_size,
                            mtime_ns=info.st_mtime_ns,
                        )
                    )
        except FileNotFoundError:
            results.append(dict(item_id=item["item_id"], state="missing"))
        except OSError:
            continue
    return dict(observations=results)


def respond(request, root=None):
    expected = {"format", "version", "role", "request_id", "context", "items"}
    if (
        not isinstance(request, dict)
        or request.keys() != expected
        or request["format"] != "reelnester.request"
        or type(request["version"]) is not int
        or request["version"] != 1
        or not isinstance(request["items"], list)
        or not request["items"]
    ):
        raise ValueError("expected a v1 request")
    body = {key: value for key, value in request.items() if key != "request_id"}
    if hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest() != request["request_id"]:
        raise ValueError("request changed")
    role, items = request["role"], request["items"]
    if role == "metadata":
        payload = _lookup(items)
    elif role == "storage":
        payload = _observe(items, root)
    elif role == "policy":
        payload = dict(
            rules=dict(
                schema=1,
                version="demo-1",
                preference="language",
                languages=["zho", "eng"],
                scope=[item["work"] for item in items],
                template="inherit",
            )
        )
    else:
        raise ValueError("unsupported role")
    return dict(
        format="reelnester.response",
        version=1,
        role=role,
        request_id=request["request_id"],
        plugin="sample-" + role,
        plugin_version="1.0",
        payload=payload,
    )


if __name__ == "__main__":
    app = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    app.add_argument("request", type=Path)
    app.add_argument("--root", type=Path, help="local directory to observe for storage requests only")
    args = app.parse_args()
    try:
        reply = respond(json.loads(args.request.read_text(encoding="utf-8")), args.root)
        text = json.dumps(reply, ensure_ascii=False, indent=2)
        sys.stdout.buffer.write((text + "\n").encode("utf-8"))
    except (KeyError, TypeError, ValueError, OSError, RecursionError) as error:
        app.error(str(error))
