"""Pure operations on a virtual filesystem. No filesystem writes."""

import hashlib
import json
import unicodedata


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(obj):
    # Preserve the JSON convention of archived NAS manifests.
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def norm(p):
    return unicodedata.normalize("NFC", p)


def path_key(path):
    """Match sibling stems and reserve paths under one portable naming policy."""
    return norm(path).casefold()


def parent(p):
    return p.rpartition("/")[0]


def reserved_path(path):
    """Exclude hidden names and NAS-managed paths before lookup or relocation."""
    return any(
        part.startswith(".") or part.casefold() in {"@eadir", "#recycle"} for part in path.split("/")
    )


def simulate(tree, src, dst, kind):
    """Replay one move on a relpath -> identity map, including directory contents."""
    if kind == "mkdir":
        if src:
            del tree[src]
        else:
            tree[dst] = ["dir", None]
        return
    tree[dst] = tree.pop(src)
    if kind == "dir":
        for p in list(tree):
            if p.startswith(src + "/"):
                tree[dst + p[len(src) :]] = tree.pop(p)
