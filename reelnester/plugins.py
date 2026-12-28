"""Offline extension exchange. Responses describe evidence, never executable operations."""

import re
from collections import defaultdict
from pathlib import PurePosixPath

from . import contract_io, snapshots
from .catalog import title_key, work_key, work_titles
from .signals import VIDEO, extract
from .tree import digest, require, reserved_path

MAX_RESPONSE = 8 * 1024**2
NAME = r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}"
WORK = r"(movie|tv)/[1-9][0-9]*"
_FIELDS = {"format", "version", "role", "request_id", "plugin", "plugin_version", "payload"}


def _scope(role, index, plan, bundle, source, work):
    if role == "policy":
        from .extension_policy import select

        require(work and not source, "policy needs --work")
        return select(index, plan, bundle, work), {}
    require(source and not work and len(source) == len(set(source)), "select each --source once")
    rows = index["rows"]
    items = []
    paths = {}
    if role == "metadata":
        signals = extract(
            rows, bundle["streams"], include=source, orders=bundle["facts"].get("orders", ())
        )
    for path in sorted(source):
        require(
            path in rows
            and rows[path]["kind"] == "file"
            and rows[path]["change"] != "system"
            and not reserved_path(path),
            "expected a visible relative file in the selected snapshot",
        )
        token = digest([index["scan_id"], role, path])
        paths[token] = path
        if role == "storage":
            items.append(dict(item_id=token, source=path))
        else:
            require(path in signals and PurePosixPath(path).suffix.lower() in VIDEO, "expected a video")
            sig = signals[path]
            items.append(
                dict(
                    item_id=token,
                    kind=sig.kind,
                    titles=list(sig.titles),
                    # NFO years are free text. Never include an unparsed field in a request.
                    year=sig.year if re.fullmatch("[0-9]{4}", sig.year) else "",
                    season=sig.season,
                    episode=sig.episode,
                )
            )
    return items, paths


def _text(value):
    return isinstance(value, str) and 0 < len(value) <= 512 and value.strip() and value.isprintable()


def _compare(media, candidate):
    if not media:
        return "unverified", []
    differences = []
    if candidate["work"] != work_key(media["kind"], media["id"]):
        differences.append("work")
    if title_key(candidate["title"]) not in work_titles(media):
        differences.append("title")
    if media.get("year") and candidate["year"] != str(media["year"]):
        differences.append("year")
    return ("conflict" if differences else "corroborated"), differences


def _metadata(paths, plan, payload):
    require(
        payload.keys() == {"candidates"} and isinstance(payload["candidates"], list),
        "expected candidates",
    )
    candidates = defaultdict(list)
    seen = set()
    for row in payload["candidates"]:
        require(
            isinstance(row, dict)
            and row.keys() == {"item_id", "work", "title", "year", "source"}
            and isinstance(row["item_id"], str)
            and row["item_id"] in paths
            and isinstance(row["work"], str)
            and re.fullmatch(WORK, row["work"])
            and isinstance(row["year"], str)
            and re.fullmatch("[0-9]{4}", row["year"])
            and _text(row["title"])
            and title_key(row["title"])
            and _text(row["source"]),
            "invalid candidate",
        )
        key = row["item_id"], row["work"]
        require(key not in seen, "repeated candidate")
        seen.add(key)
        entry = plan["entries"][paths[key[0]]]
        status, differences = _compare(entry.get("media"), row)
        candidates[key[0]].append(dict(row, status=status, differences=differences))
    return dict(
        items=[
            dict(
                source=p,
                item_id=token,
                candidates=candidates[token],
                decision=plan["entries"][p]["status"],
                target=plan["entries"][p]["target"],
            )
            for token, p in paths.items()
        ]
    )


def _storage(paths, index, payload):
    require(
        payload.keys() == {"observations"} and isinstance(payload["observations"], list),
        "expected observations",
    )
    actual = {}
    for row in payload["observations"]:
        require(
            isinstance(row, dict)
            and isinstance(row.get("item_id"), str)
            and row["item_id"] in paths
            and row["item_id"] not in actual,
            "unexpected observation",
        )
        if row.get("state") == "missing":
            require(row.keys() == {"item_id", "state"}, "extra fields for missing file")
            actual[row["item_id"]] = None
        else:
            require(
                row.keys() == {"item_id", "state", "size", "mtime_ns"}
                and row["state"] == "present"
                and type(row["size"]) is int
                and 0 <= row["size"] < 2**63
                and type(row["mtime_ns"]) is int
                and -(2**63) <= row["mtime_ns"] < 2**63,
                "invalid file observation",
            )
            actual[row["item_id"]] = dict(size=row["size"], mtime_ns=row["mtime_ns"])
    items = []
    for token, path in paths.items():
        row = index["rows"][path]
        expected = dict(size=row["size"], mtime_ns=row["mtime"])
        observed = actual.get(token)
        if token not in actual:
            status = "unobserved"
        elif observed is None:
            status = "missing"
        else:
            status = "attributes_match" if observed == expected else "changed"
        items.append(
            dict(item_id=token, source=path, expected=expected, observed=observed, status=status)
        )
    return dict(items=items)


def _evaluate(request, payload, state, index, plan, bundle, paths):
    require(isinstance(payload, dict), "expected a response payload")
    if request["role"] == "metadata":
        return "ok", _metadata(paths, plan, payload)
    if request["role"] == "storage":
        data = _storage(paths, index, payload)
        same = all(e["status"] == "attributes_match" for e in data["items"])
        return ("ok" if same else "differences"), data
    from .extension_policy import evaluate

    require(payload.keys() == {"rules"}, "expected rules")
    data = evaluate(state, index, plan, bundle, request["items"], payload["rules"])
    return ("blocked" if data["blockers"] or not data["replayed"] else "ok"), data


def _check(path, position, request, *context):
    # A bad extension must neither suppress other results nor copy its raw
    # exception, unvalidated claims or local file path into the report.
    result = dict(
        position=position, ok=False, code="invalid_response", plugin=None, plugin_version=None, data=None
    )
    try:
        reply = contract_io.load(path, limit=MAX_RESPONSE)
    except (OSError, ValueError, OverflowError):
        return result
    if reply.keys() != _FIELDS or reply["format"] != "reelnester.response":
        return result
    if type(reply["version"]) is not int or reply["version"] != 1:
        return dict(result, code="unsupported_version")
    if reply["role"] != request["role"] or reply["request_id"] != request["request_id"]:
        return dict(result, code="request_mismatch")
    if not all(
        isinstance(reply[k], str) and re.fullmatch(NAME, reply[k]) for k in ("plugin", "plugin_version")
    ):
        return result
    result.update(plugin=reply["plugin"], plugin_version=reply["plugin_version"])
    try:
        code, data = _evaluate(request, reply["payload"], *context)
    except ValueError:
        return dict(result, code="invalid_payload")
    except (OSError, RuntimeError, LookupError, TypeError, AttributeError, OverflowError):
        return dict(result, code="evaluation_failed")
    return dict(result, ok=code == "ok", code=code, data=data)


def exchange(role, *, state, snapshot, source, work, response):
    if snapshot is not None:
        require(role == "storage", "only storage accepts a standalone snapshot")
        index = snapshots.migrate(contract_io.load(snapshot))["inventory"]
        plan = bundle = None
    else:
        index, plan, bundle = snapshots.published(state)
    items, paths = _scope(role, index, plan, bundle, source, work)
    # Bind the exact local context without exporting a plan or execution identifier.
    context = digest([index["scan_id"], plan["plan_id"] if plan else None])
    request = dict(format="reelnester.request", version=1, role=role, context=context, items=items)
    request["request_id"] = digest(request)
    if not response:
        return request
    results = [
        _check(path, i, request, state, index, plan, bundle, paths) for i, path in enumerate(response, 1)
    ]
    return dict(
        format="reelnester.result",
        version=1,
        role=role,
        request_id=request["request_id"],
        ok=all(r["ok"] for r in results),
        results=results,
    )
