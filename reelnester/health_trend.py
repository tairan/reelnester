"""Match observations, requiring positive evidence before declaring a repair."""

from collections import defaultdict, deque
from pathlib import PurePosixPath

from .health_library import usable

_GAPS = {"missing_episode", "date_unknown", "unreleased"}
_IDENTITY = {
    "incomplete_media",
    "cross_work",
    "episode_mismatch",
    "identity_unknown",
    "episode_unknown",
    "disc_unknown",
    "identity_conflict",
    "unverified_episode",
}
_DECODE = {"decode_error", "decode_unavailable"}
_DAMAGE = {"decode_error", "suspected_truncation", "unreadable"}
_STATES = ("new", "fixed", "first_seen", "persistent", "unverified")


def _stamp(file):
    return file["device"], file["inode"], file["size"], file["mtime"]


def _slot(identity):
    return tuple(identity[k] for k in ("work", "season", "episode", "episode_id", "edition"))


def _episode(issue):
    return f"tv/{issue['work']}", issue["season"], issue["episode"], issue["episode_id"]


class _Evidence:
    def __init__(self, report):
        self.report = report
        self.items = report["identities"]
        self.episodes = {
            (e["work"], e["season"], e["episode"], e["episode_id"]): e["paths"]
            for e in report["episodes"]
        }
        self.files = {}
        self.defects = {(i["path"], i["code"]) for i in report["findings"]}
        history = report.get("trend", {}).get("unverified", [])
        damage = [i for i in report["findings"] + history if i["code"] in _DAMAGE]
        self.uncleared = {i["path"] for i in damage}
        self.decode_due = {i["path"] for i in damage if i.get("decode_required")}
        self.by_identity = {}
        self.by_hash = defaultdict(list)
        self.parents = set()
        for file in report["storage"]["files"]:
            self.by_identity[_stamp(file)] = file
            if file["sha256"]:
                self.by_hash[file["sha256"]].append(file)
            for p in file["paths"]:
                self.files[p] = file
                self.parents.update(str(d) for d in PurePosixPath(p).parents)

    def counterpart(self, issue, other):
        """Follow damage on the physical file before considering a replacement at its old path."""
        if issue["code"] == "duplicate":
            remaining = self.survivor(issue, other)
            return remaining and remaining.get("hash_path")
        path = issue["path"]
        first = self.files.get(path)
        found = first and other.by_identity.get(_stamp(first))
        if found and issue["code"] == "identity_conflict":
            return min(
                found["paths"],
                key=lambda p: ((p, "identity_conflict") not in other.defects, p not in other.items, p),
            )
        if found and issue["code"] in _DAMAGE:
            checked = other.report["checks"]
            aliases = [p for p in found["paths"] if p in checked]
            if aliases:
                return min(
                    aliases,
                    key=lambda p: (
                        checked[p]["deep"] != "failed",
                        checked[p]["deep"] != "decoded",
                        p != path,
                        p,
                    ),
                )
            # A quarantined original is still here. A new copy at its old name
            # cannot supply evidence about the condition of that original.
            return found["paths"][0]
        target = path
        if first and path not in other.files:
            if not found or len(found["paths"]) != 1 or len(first["paths"]) != 1:
                return
            target = found["paths"][0]
        a, b = self.items.get(path), other.items.get(target)
        if a and b and _slot(a) != _slot(b):
            return
        return target

    def key(self, issue, other=None):
        code = issue["code"]
        if code in _GAPS:
            return code, issue["work"], issue["season"], issue["episode"], issue["episode_id"]
        if code == "duplicate":
            return code, issue["sha256"]
        p = issue["path"]
        return code, self.counterpart(issue, other) if other else p

    def healthy(self, file, require_decode):
        if not self.uncleared.isdisjoint(file["paths"]):
            return False
        checks = [self.report["checks"][p] for p in file["paths"] if p in self.report["checks"]]
        if not checks or not all(usable(check) for check in checks):
            return False
        return not require_decode or any(check["deep"] == "decoded" for check in checks)

    def isolated(self, file):
        return (
            file["zones"] == ["quarantine"]
            and not file["external_links"]
            and self.uncleared.isdisjoint(file["paths"])
        )

    def survivor(self, issue, other):
        """Find one remaining physical copy using complete duplicate coverage."""
        if other.report["storage"]["summary"]["hash_status"] != "complete":
            return
        matches = other.by_hash.get(issue["sha256"], ())
        if matches:
            return matches[0] if len(matches) == 1 else None
        # Singleton sizes need no new full read. Require the previously hashed
        # file itself to remain unchanged, including ctime, in the tested set.
        for member in issue["paths"]:
            f = self.files[member]
            match = other.by_identity.get(_stamp(f))
            if match and match["hash_status"] == "unique_size" and match["ctime"] == f["ctime"]:
                return match

    def positive(self, issue, other):
        """Was this particular condition actually checked and absent on the other side?"""
        code, path = issue["code"], issue["path"]
        if code in _GAPS:
            return any(
                other.healthy(other.files[p], False) for p in other.episodes.get(_episode(issue), ())
            )
        if code == "duplicate":
            remaining = self.survivor(issue, other)
            if not remaining or not remaining.get("hash_path"):
                return False
            if remaining["zones"] == ["quarantine"]:
                return (
                    self.report["storage"]["summary"]["hash_status"] == "complete"
                    and other.isolated(remaining)
                    and all(self.isolated(f) for f in self.by_hash[issue["sha256"]])
                )
            if remaining["hash_path"] not in other.report["checks"]:
                return False
            require_decode = any(
                self.report["checks"].get(p, {}).get("deep") == "failed" or p in self.decode_due
                for p in issue["paths"]
            )
            return other.healthy(remaining, require_decode)
        peer = self.counterpart(issue, other)
        if not peer:
            return False
        if code in _IDENTITY:
            return peer in other.items
        if code == "residual_directory":
            return peer in other.parents
        if peer not in other.files or path not in self.files:
            return False
        known = path in self.items or (path, "incomplete_media") in self.defects
        if _stamp(self.files[path]) != _stamp(other.files[peer]) and not (known and peer in other.items):
            return False
        check = other.report["checks"].get(peer, {})
        headers = check.get("headers", {})
        if code in _DECODE:
            return check.get("deep") == "decoded"
        if code in {"unreadable", "probe_unavailable", "changed"}:
            return bool(headers.get("seconds"))
        if code in {"resolution_unknown", "wrong_resolution"}:
            if (peer, "resolution_unknown") in other.defects or (
                peer,
                "wrong_resolution",
            ) in other.defects:
                return False
            return bool(headers.get("width") and headers.get("height"))
        if code == "suspected_truncation":
            old = self.report["checks"].get(path, {})
            if (old.get("deep") == "failed" or issue.get("decode_required")) and check.get(
                "deep"
            ) != "decoded":
                return False
            reference = issue.get("reference_seconds") or old.get("reference_seconds")
            if not reference:
                return check.get("deep") == "decoded"
            return bool(
                check.get("reference_seconds") == reference
                and headers.get("seconds", 0) * 5 >= reference * 4
            )
        return False

    def confirmation(self, issue, peer):
        code = issue["code"]
        if code in _GAPS:
            restored = next(
                p for p in self.episodes[_episode(issue)] if self.healthy(self.files[p], False)
            )
            return f"分集 ID {issue['episode_id']} 已核实，文件头、尺寸和时长有效 · {restored}"
        if code == "duplicate":
            if self.files[peer]["zones"] == ["quarantine"]:
                return f"隔离区仅余一份相同内容，重复已消除，可播放性未测 · {peer}"
            return f"本次完整核查仅余一个独立文件，已核对保留内容和可读性 · {peer}"
        if code in _IDENTITY:
            return f"已核实归属 {self.items[peer]['work']} · {peer}"
        if code == "residual_directory":
            return "本次扫描在目录内找到了普通文件"
        check = self.report["checks"][peer]
        headers = check["headers"]
        if check["deep"] == "decoded":
            return f"{peer} · 本轮已完成点名解码"
        return f"{peer} · {headers['width']}×{headers['height']} · {headers['seconds']} 秒 · {check['reason']}"


def deltas(previous, current):
    """No prior measurement means first observation, never a zero-valued baseline."""

    def counts(report):
        return dict(report["summary"], allocated=report["storage"]["summary"]["allocated"])

    old = counts(previous) if previous else {}
    delta = {
        k: v - old[k] if v is not None and old.get(k) is not None else None
        for k, v in counts(current).items()
    }
    if previous and previous["target_height"] != current["target_height"]:
        delta["upgrades"] = None
    return delta


def compare(previous, current):
    trend = dict(baseline=not previous, released_bytes=None, **{key: [] for key in _STATES})
    if not previous:
        return trend
    before, after = _Evidence(previous), _Evidence(current)
    pending = defaultdict(deque)
    held = [i for i in previous["trend"]["unverified"] if i.get("recheck")]
    for prior in previous["findings"] + held:
        key = before.key(prior, after)
        if prior["code"] in _DAMAGE:
            # Resolve physical defects before using the file to close a gap or
            # duplicate. Carry the strongest evidence through weaker checks.
            peer = key[1]
            old = previous["checks"].get(prior["path"], {})
            prior = dict(prior)
            if old.get("deep") == "failed":
                prior["decode_required"] = True
            if prior["code"] == "suspected_truncation" and old.get("reference_seconds"):
                prior.setdefault("reference_seconds", old["reference_seconds"])
            if peer and not before.positive(prior, after):
                after.uncleared.add(peer)
        pending[key].append(prior)
    for issue in current["findings"]:
        key = after.key(issue)
        if pending[key]:
            prior = pending[key].popleft()
            for field in ("decode_required", "reference_seconds"):
                if field in prior:
                    issue[field] = prior[field]
            state, reason = "persistent", "同一对象在两次检查中均有此问题"
        elif after.positive(issue, before):
            state, reason = "new", "上次对同一对象的检查正常，本次出现异常"
        else:
            state, reason = "first_seen", "上次没有足够的可比证据，不能确定发生时间"
        trend[state].append(dict(issue, reason=reason))
    for remaining in pending.values():
        for prior in remaining:
            code = prior["code"]
            peer = before.counterpart(prior, after)
            prior = {k: v for k, v in prior.items() if k != "recheck"}
            if before.positive(prior, after):
                state, reason = "fixed", after.confirmation(prior, peer)
            else:
                state, reason = "unverified", "对象未找到、核验方式改变或缺少恢复证据"
                if code in _DAMAGE and peer in after.files:
                    prior.update(
                        path=peer,
                        recheck=True,
                        observed=prior.get("observed", previous["scanned_at"]),
                    )
                    reason = f"{prior['observed'][:10]} 曾发现异常，仍需复验原件"
                if code == "missing_episode" and _episode(prior) in after.episodes:
                    prior.update(recheck=True)
                    reason = "集号已有文件占位，仍需核实至少一份完整可读的正片"
            trend[state].append(dict(prior, reason=reason))
    return trend
