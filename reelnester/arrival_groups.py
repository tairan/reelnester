"""Scope one complete intake observation to independent, producer-declared deliveries."""

import hashlib
import json
import os
import re
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import companions, index_walk, inventory, layout, pipeline, quality, signals
from .config import Settings
from .io import read
from .tree import digest, parent, path_key, require, reserved_path

_MARKER = ".ready.json"


@dataclass(frozen=True)
class Group:
    name: str
    ticket: str
    observation: str
    files: dict[str, dict]
    state: str
    reason: str
    missing_only: bool = False
    _index: dict | None = field(default=None, repr=False)


def _read_marker(root, node, device):
    """Read only the observed regular file, through non-link directory descriptors."""
    require(node.kind == "file" and node.size <= 1 << 20, "完成清单必须是 1 MiB 以内的普通文件")
    with ExitStack() as stack:
        folder = stack.enter_context(index_walk._directory(root))
        if name := parent(node.path):
            folder = stack.enter_context(index_walk._directory(name, folder))
        fd = os.open(_MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        stream = stack.enter_context(os.fdopen(fd, "rb"))

        def check(info):
            require(index_walk._node(node.path, info, device) == node, "读取时完成清单发生变化")

        check(os.fstat(fd))
        data = stream.read(node.size + 1)
        require(len(data) == node.size, "完成清单读取不完整")
        check(os.fstat(fd))
        check(os.stat(_MARKER, dir_fd=folder, follow_symlinks=False))
        return data


def _unique(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result), "完成清单有重复字段")
    return result


def _manifest(data, name):
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError("完成清单需要无重复字段的 UTF-8 JSON") from None
    require(isinstance(value, dict) and set(value) == {"files"}, "完成清单只能包含 files")
    files = value["files"]
    require(isinstance(files, dict) and files, "完成清单缺少文件")
    aliases = set()
    expected = {}
    for path, size in files.items():
        parts = path.split("/")
        require(
            not {"", ".", ".."}.intersection(parts)
            and "\\" not in path
            and not any(ord(c) < 32 or ord(c) == 127 for c in path)
            and (name != "." or len(parts) == 1)
            and _MARKER not in map(path_key, parts)
            and not inventory.system(path),
            "完成清单需使用组内相对文件路径",
        )
        path.encode("utf-8")
        key = path_key(path)
        require(key not in aliases, "完成清单包含大小写或 Unicode 别名")
        aliases.add(key)
        require(type(size) is int and size >= 0, "完成清单需要非负整数字节数")
        expected[path if name == "." else f"{name}/{path}"] = size
    return expected


_FORMATS = re.compile(
    r"[hx][ .-]?26[45]|av1|vp[89]|\d{3,4}[pi]\d{0,3}|hdr10plus|bdremux|mpeg[ -]?[124]|"
    r"xvid|divx|dvd[ .-]?rip"
)
_AUDIO = re.compile(
    r"(?:e[ .-]?)?ac[ .-]?3|ddp?|dolby[ .-]?digital|"
    r"dts|atmos|aac|opus|pcm|mp3|vorbis"
)


def release_label(tag, *, intake=False):
    """Match a whole technical label, including punctuation within a codec name."""
    codec = re.sub(r"\d\.\d(?:\.\d)?$", "", tag) if intake else tag
    return bool(
        layout._TECH.fullmatch(tag)
        or any(pattern.fullmatch(tag) for pattern, _ in layout._LABELS)
        or signals.CUT.fullmatch(tag)
        or codec in quality._LOSSLESS
        or _FORMATS.fullmatch(codec)
        or _AUDIO.fullmatch(codec)
        or companions._labels(tag)
    )


def _release_tag(suffix):
    """Check complete prefixes, preserving punctuation in HR-HDTV, NC-17 and H.264."""
    text = suffix.lstrip("([ ")
    for end in re.finditer(r"[._\s\[\]()-]|$", text):
        if release_label(text[: end.start()], intake=True):
            return True
    return False


def _temporary(path, *, file=True):
    item = Path(path)
    if (
        reserved_path(path)
        or signals.download_marker(item)
        or signals.unfinished_stem(item)
        or item.suffix.casefold() in {".tmp", ".temp", ".download"}
        or signals.download_marker(item.with_suffix(""))
    ):
        return True
    if not file:
        return False
    # A downloader suffix may precede release tags. Keep literal title
    # components such as "Part.2" and "Incomplete.Story" eligible.
    parts = item.name.casefold().split(".")
    for i in range(1, len(parts) - 1):
        token = parts[i]
        if token in {"tmp", "aria2", "!qb", "crdownload", "xltd"}:
            return True
        if token not in {"temp", "download"} and not signals.download_marker(Path("x." + token)):
            continue
        if i == len(parts) - 2 or _release_tag(".".join(parts[i + 1 : -1])):
            return True
    return False


def _snapshot(root, origin, members):
    """Match inventory.observe for a new intake, retaining original file parents."""
    raw = {}
    for node in members:
        row = dict(kind=node.kind, inode=node.inode, size=node.size, mtime=node.mtime)
        if index_walk.cacheable(node):
            row["nfo"] = index_walk.read_nfo(root, node)
        raw[node.path] = row
    rows, missing = inventory._classify(raw, {})
    index = dict(
        root=str(root),
        root_inode=origin[1],
        rows=rows,
        missing=missing,
        baseline_run="",
        baseline_fingerprint=digest(["", str(root), *origin]),
    )
    index["scan_id"] = digest(index)
    return index


def _group(root, origin, name, nodes, ambiguous):
    marker = _MARKER if name == "." else f"{name}/{_MARKER}"
    members = [node for p, node in nodes.items() if path_key(Path(p).name) != _MARKER]
    files = {
        n.path: dict(inode=n.inode, size=n.size, mtime=n.mtime, ctime=n.ctime)
        for n in members
        if n.kind == "file"
    }
    ticket = ""

    def result(state, reason, *, index=None, missing_only=False):
        return Group(name, ticket, digest([ticket, nodes]), files, state, reason, missing_only, index)

    try:
        if marker in nodes:
            data = _read_marker(root, nodes[marker], origin[0])
            ticket = digest([nodes[marker], hashlib.sha256(data).hexdigest()])
        require(not ambiguous, "接收区存在路径别名或重复的文件身份")
        require(all(n.kind != "special" for n in members), "组内存在链接或特殊文件")
        require(len(members) + (marker in nodes) == len(nodes), "完成清单的位置或名称不正确")
        if not ticket:
            return result("waiting", "等待 .ready.json")
        expected = _manifest(data, name)
        if any(_temporary(n.path, file=n.kind == "file") for n in members) or any(
            not f["size"] for f in files.values()
        ):
            return result("waiting", "组内仍有临时文件或空文件")
        actual = {p: f["size"] for p, f in files.items()}
        if expected != actual:
            # A resumed move may have removed a journaled subset, never other changes.
            return result(
                "waiting",
                "文件列表或大小与完成清单不一致",
                missing_only=actual.items() < expected.items(),
            )
        index = _snapshot(root, origin, members)
        if any(Path(p).suffix.lower() in companions._PAIR for p in files):
            for path, source in companions.subtitle_sources(index["rows"]).items():
                if Path(path).suffix.lower() in companions._PAIR and not source["pair"]:
                    return result("waiting", source["reason"])
        return result("", "", index=index)
    except OSError:
        return result("review", "无法读取完成清单或 NFO")
    except ValueError as error:
        return result("review", str(error))


def _partition(root, origin, tops, *, root_only=False):
    """Root enumeration must finish. Each subtree succeeds or fails independently."""
    partition = defaultdict(dict)
    names, inodes, ambiguous = {}, {}, set()
    failed = {}

    def add(name, node):
        partition[name][node.path] = node
        for seen, key in ((names, path_key(node.path)), (inodes, node.inode)):
            if key in seen:
                ambiguous.update((name, seen[key]))
            seen[key] = name

    for top in tops:
        if top.system:
            continue
        name = top.path
        if top.kind != "dir" or path_key(name) == _MARKER:
            add(".", top)
            continue
        if root_only:
            continue
        add(name, top)
        folder = root / name
        try:
            for node in index_walk.walk(folder, (origin[0], top.inode)):
                if not node.system:
                    add(name, node._replace(path=f"{name}/{node.path}"))
            require(index_walk._node(name, folder.lstat(), origin[0]) == top, "directory changed")
        except (OSError, ValueError):
            # Never report a partial delivery as missing members of an interrupted move.
            failed[name] = Group(
                name, "", digest(top), {}, "review", "投递目录无法读取或在扫描期间发生变化"
            )

    return {
        name: failed.get(name) or _group(root, origin, name, nodes, name in ambiguous)
        for name, nodes in sorted(partition.items())
    }


def observe(root: Path) -> dict[str, Group]:
    """Walk once for all top-level directories and immediate root files."""
    origin = index_walk.stamp(root)
    index_walk.check_mounts(root)
    return _partition(root, origin, index_walk.walk(root, origin, shallow=True))


def observe_group(root: Path, name: str) -> Group | None:
    """Recheck one known delivery, preserving root-relative paths and identities."""
    require(name and "/" not in name and path_key(name) not in ("..", _MARKER), "无效的接收组")
    origin = index_walk.stamp(root)
    index_walk.check_mounts(root)
    if name == ".":
        direct = index_walk.walk(root, origin, shallow=True)
        return _partition(root, origin, direct, root_only=True).get(name)
    try:
        top = index_walk._node(name, (root / name).lstat(), origin[0])
    except FileNotFoundError:
        return None
    require(top.kind == "dir" and not top.system, "接收组目录不可用")
    group = _partition(root, origin, (top,))[name]
    require(index_walk.stamp(root) == origin, "接收目录发生变化")
    return group


def plan(settings: Settings, group: Group, *, online=False) -> dict:
    """Only admit a replayed whole group with a confirmed destination for every member."""
    index = group._index
    require(not group.state and index is not None, group.reason or "接收组不完整")
    require(settings.source.root == index["root"], "接收目录与观测不一致")
    require(not signals.disc_members(index["rows"]), "原盘组需单独复核")
    corrections = read(settings.corrections) if settings.corrections else {}
    require(isinstance(corrections, dict), "人工修正需要 JSON 对象")
    scoped = {p: ref for p, ref in corrections.items() if p in group.files}
    settings = replace(settings, corrections=None)
    bundle, _ = pipeline.collect(index, settings, online, inherited=scoped)
    result = pipeline.calculate(index, bundle)
    require(result == pipeline._replay(index, bundle, settings), "离线重放决策不一致")
    entries = {}
    for path in sorted(group.files):
        entry = result.plan["entries"][path]
        require(
            entry["status"] in {"keep", "move", "duplicate"}
            and (entry.get("media") or "related" in entry)
            and entry.get("target"),
            entry.get("reason") or "组内存在未确认归属的文件",
        )
        entries[path] = entry
    return dict(
        entries=entries,
        scan_id=result.plan["scan_id"],
        evidence_id=result.plan["evidence_id"],
        plan_id=result.plan["plan_id"],
    )
