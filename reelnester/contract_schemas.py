"""Publish standalone v1 JSON Schemas from both the source and installed CLI."""

from .naming import TAGS
from .plugins import MAX_RESPONSE, NAME, WORK
from .policy_rules import _ALIASES

_TEXT = {"type": "string"}
_FLAG = {"type": "boolean"}
_INT = {"type": "integer"}
_COUNT = dict(_INT, minimum=0)
_ID = dict(_TEXT, pattern="^[0-9a-f]{64}$")
_WORK = dict(_TEXT, pattern=f"^{WORK}$")
_NAME = dict(_TEXT, pattern=f"^{NAME}$")
_KIND = {"enum": ["file", "dir", "special"]}
_STATUS = {"enum": ["keep", "move", "duplicate", "review", "system"]}
_ROLES = ("metadata", "policy", "storage")


def _obj(*, optional=(), **props):
    return {
        "type": "object",
        "required": [k for k in props if k not in optional],
        "properties": props,
        "additionalProperties": False,
    }


def _array(items, **limits):
    return dict(type="array", items=items, **limits)


def _nullable(value):
    return {"anyOf": [value, {"type": "null"}]}


def _envelope(name, **fields):
    return _obj(format={"const": f"reelnester.{name}"}, version={"const": 1}, **fields)


def _snapshot():
    row = _obj(
        kind=_KIND,
        inode=_COUNT,
        size=_COUNT,
        mtime=_INT,
        change={"enum": ["new", "unchanged", "moved", "modified", "pending", "system"]},
        baseline_path=_nullable(_TEXT),
        previous=_nullable(_TEXT),
        nfo={"type": "object"},
        type={"enum": ["movie", "tvshow"]},
        tmdb=_COUNT,
        optional=("nfo", "type", "tmdb"),
    )
    native = _obj(
        root=_TEXT,
        root_inode=_COUNT,
        scan_id=_ID,
        baseline_run=_TEXT,
        baseline_fingerprint=_ID,
        rows={"type": "object", "additionalProperties": row},
        missing=_array(_TEXT),
        archive_sha256=_ID,
        optional=("archive_sha256",),
    )
    return _envelope("snapshot", inventory=native, snapshot_id=_ID)


def _report():
    decision = _obj(
        source=_TEXT,
        target=_TEXT,
        kind=_KIND,
        status=_STATUS,
        rule=_TEXT,
        reason=_TEXT,
        work=_nullable(_WORK),
        season=_nullable(_COUNT),
        episode=_nullable(_COUNT),
        related=_nullable(_TEXT),
        disc_reason=_nullable(_TEXT),
        winner=_nullable(_TEXT),
        evidence=_array(_TEXT),
    )
    return _envelope(
        "report",
        mode={"const": "dry-run"},
        validation={"const": "structure"},
        scan_id=_ID,
        plan_id=_ID,
        evidence_id=_ID,
        identity_policy=_nullable(_TEXT),
        naming=_TEXT,
        policy=_nullable(_TEXT),
        feedback=_nullable(_TEXT),
        decisions=_array(decision),
    )


def _rules():
    common = dict(
        schema={"const": 1},
        version=dict(_TEXT, minLength=1, maxLength=48),
        template={"enum": ["default", "inherit", *TAGS]},
        scope=_array(_WORK, minItems=1, uniqueItems=True),
    )
    return {
        "oneOf": [
            _obj(**common, preference={"enum": ["picture", "original", "space", "compatibility"]}),
            _obj(
                **common,
                preference={"const": "language"},
                languages=_array({"enum": sorted(set(_ALIASES.values()))}, minItems=1, uniqueItems=True),
            ),
        ]
    }


def _request(role):
    if role == "policy":
        item = _obj(work=_WORK, members=dict(_INT, minimum=1))
    elif role == "metadata":
        item = _obj(
            item_id=_ID,
            kind={"enum": ["tv", "movie"]},
            titles=_array(_TEXT),
            year=dict(_TEXT, pattern="^([0-9]{4})?$"),
            season=_nullable(_COUNT),
            episode=_nullable(_COUNT),
        )
    else:
        item = _obj(item_id=_ID, source=_TEXT)
    return _envelope(
        "request",
        role={"const": role},
        request_id=_ID,
        context=_ID,
        items=_array(item, minItems=1, uniqueItems=True),
    )


def _candidate(**fields):
    text = dict(_TEXT, minLength=1, maxLength=512)
    return _obj(
        item_id=_ID,
        work=_WORK,
        title=text,
        year=dict(_TEXT, pattern="^[0-9]{4}$"),
        source=text,
        **fields,
    )


_STAT = dict(
    size=dict(_COUNT, maximum=2**63 - 1), mtime_ns=dict(_INT, minimum=-(2**63), maximum=2**63 - 1)
)


def _response(role):
    if role == "policy":
        payload = _obj(rules=_rules())
    elif role == "metadata":
        payload = _obj(candidates=_array(_candidate(), uniqueItems=True))
    else:
        item = {
            "oneOf": [
                _obj(item_id=_ID, state={"const": "missing"}),
                _obj(item_id=_ID, state={"const": "present"}, **_STAT),
            ]
        }
        payload = _obj(observations=_array(item, uniqueItems=True))
    return _envelope(
        "response",
        role={"const": role},
        request_id=_ID,
        plugin=_NAME,
        plugin_version=_NAME,
        payload=payload,
    )


def _result(role):
    codes = ["ok"]
    if role == "metadata":
        statuses = {"enum": ["corroborated", "conflict", "unverified"]}
        item = _obj(
            item_id=_ID,
            source=_TEXT,
            decision=_STATUS,
            target=_TEXT,
            candidates=_array(
                _candidate(
                    status=statuses,
                    differences=_array({"enum": ["work", "title", "year"]}, uniqueItems=True),
                )
            ),
        )
        data = _obj(items=_array(item, minItems=1))
    elif role == "storage":
        statuses = {"enum": ["attributes_match", "missing", "changed", "unobserved"]}
        item = _obj(
            item_id=_ID,
            source=_TEXT,
            expected=_obj(**_STAT),
            observed=_nullable(_obj(**_STAT)),
            status=statuses,
        )
        data = _obj(items=_array(item, minItems=1))
        codes.append("differences")
    else:
        data = _obj(
            rules=_rules(),
            toml=_TEXT,
            replayed=_FLAG,
            changes=_array(_obj(source=_TEXT, before=_TEXT, after=_TEXT, reason=_TEXT)),
            blockers=_array(_obj(code=_TEXT, source=_TEXT, reason=_TEXT)),
        )
        codes.append("blocked")
    common = dict(position=dict(_INT, minimum=1))
    records = {
        "oneOf": [
            _obj(
                **common,
                plugin=_NAME,
                plugin_version=_NAME,
                ok={"const": True},
                code={"const": "ok"},
                data=data,
            ),
            _obj(
                **common,
                plugin=_nullable(_NAME),
                plugin_version=_nullable(_NAME),
                ok={"const": False},
                code={
                    "enum": [
                        "invalid_response",
                        "unsupported_version",
                        "request_mismatch",
                        "invalid_payload",
                        "evaluation_failed",
                    ]
                },
                data={"type": "null"},
            ),
        ]
    }
    if len(codes) > 1:
        records["oneOf"].append(
            _obj(
                **common,
                plugin=_NAME,
                plugin_version=_NAME,
                ok={"const": False},
                code={"const": codes[1]},
                data=data,
            )
        )
    return _envelope(
        "result", role={"const": role}, request_id=_ID, ok=_FLAG, results=_array(records, minItems=1)
    )


def _schema(kind, make):
    body = (
        {"oneOf": [make(role) for role in _ROLES]}
        if kind in ("request", "response", "result")
        else make()
    )
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"urn:reelnester:{kind}:1",
        **body,
    }


def describe(name):
    forms = dict(
        snapshot=_snapshot, report=_report, request=_request, response=_response, result=_result
    )
    if name:
        return _schema(name, forms[name])
    return dict(
        format="reelnester.contract",
        version=1,
        exit_codes={"0": "completed", "1": "reported_not_ok", "2": "invalid_input_or_runtime_error"},
        response_bytes=MAX_RESPONSE,
        commands={
            "contract": "[--schema {snapshot,report,request,response,result}]",
            "snapshot": "--input FILE",
            "report": "--state DIR",
            "plugin": "{metadata,policy,storage} (--state DIR | --snapshot FILE) (--source FILE ... | --work WORK ...) [--response FILE ...]",
        },
        schemas={k: _schema(k, v) for k, v in forms.items()},
    )
