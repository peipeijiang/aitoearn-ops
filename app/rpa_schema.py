"""The vendor's RPA script schemas, loaded verbatim, plus a small validator.

``app/presets/rpa_scripts.json`` is the byte-for-byte response of
``GET /api/v1/cloud-spaces/rpa/scripts`` captured on 2026-12-07 from a
signed-in session.  It is the specification: defaults, ranges and the shape of
``targetRules`` all come from this file, so no number here was typed by hand.

Why keep the JSON instead of dataclasses: the vendor's own UI is schema-driven
(it renders the form from these properties).  Deriving our form and our
validation from the same payload keeps the two in step, and a vendor change is
a one-file diff plus a failing test rather than a silent drift.

Validation covers the subset this schema uses: ``type``, ``enum``, ``minimum``,
``maximum``, ``minLength``, ``maxLength``, ``maxItems``, ``required``, nested
``properties`` and array ``items``.  Unknown keys are rejected: a typo in a
field name must not be silently dropped, because a dropped ``excludedKeywords``
means we would like content the operator explicitly excluded.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA = Path(__file__).with_name("presets") / "rpa_scripts.json"


class SchemaError(ValueError):
    """A supplied payload does not satisfy the vendor schema."""


@lru_cache(maxsize=1)
def scripts() -> dict[str, dict[str, Any]]:
    """Script id -> the whole script record (key, name, description, schema)."""
    raw = json.loads(DATA.read_text(encoding="utf-8"))
    return {record["key"]: record for record in raw}


def script_ids() -> tuple[str, ...]:
    return tuple(scripts())


def get(script_id: str) -> dict[str, Any]:
    try:
        return scripts()[script_id]
    except KeyError:
        raise SchemaError(f"unknown script {script_id!r}; known: {sorted(scripts())}") from None


def input_schema(script_id: str) -> dict[str, Any]:
    return get(script_id)["inputSchema"]


def defaults(script_id: str) -> dict[str, Any]:
    """Every default in the schema, nested defaults expanded."""
    return _fill({}, input_schema(script_id))


# Our farming pacing, not the vendor's demo numbers. Kept out of the preset so
# the preset stays a faithful mirror of the vendor schema; the Cloud form and
# any submission that omits a field start from these instead.
CLOUD_DEFAULTS: dict[str, dict[str, Any]] = {
    "tiktok-web-warmup": {
        "maxDurationSeconds": 900,
        "maxVideos": 15,
        "maxLikes": 3,
        "watchDurationSeconds": {"min": 8, "max": 28},
        "targetLikeProbabilityPercent": 30,
        "nonTargetLikeProbabilityPercent": 6,
        "transitionTimeoutSeconds": 45,
        "maxConsecutiveLoadFailures": 3,
    },
}


def cloud_defaults(script_id: str) -> dict[str, Any]:
    """The defaults an operator sees in the Cloud form: vendor schema + our pacing."""
    merged = defaults(script_id)
    merged.update(CLOUD_DEFAULTS.get(script_id, {}))
    return merged


def validate(script_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the payload with defaults filled in, or raise ``SchemaError``."""
    if payload is not None and not isinstance(payload, dict):
        raise SchemaError("payload must be an object")
    return _check(payload or {}, input_schema(script_id), path="")


def validate_cloud_input(script_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Apply the Cloud form's cross-field checks on new submissions."""
    params = {**cloud_defaults(script_id), **(payload or {})}
    params = validate(script_id, params)
    range_key = "watchDurationSeconds" if "feed" in params else "dwellDurationSeconds"
    item_key = "maxVideos" if "feed" in params else "maxItems"
    dwell = params[range_key]
    if dwell["min"] > dwell["max"]:
        raise SchemaError("最短停留时间不能超过最长停留时间")
    if params["maxLikes"] > params[item_key]:
        raise SchemaError("最多点赞数量不能超过最多浏览数量")
    if params["targetLikeProbabilityPercent"] < params["nonTargetLikeProbabilityPercent"]:
        raise SchemaError("目标内容的点赞概率不能低于非目标内容")
    matchers = ("keywords", "hashtags", "authorHandles", "authorDisplayNames", "publisherNames")
    for index, rule in enumerate(params["targetRules"], 1):
        if not any(value.strip() for key in matchers for value in rule.get(key, ())):
            raise SchemaError(f"第 {index} 条目标规则至少需要一个匹配条件")
    return params


# -- internals ---------------------------------------------------------------


def _fill(supplied: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    out = dict(supplied)
    for name, prop in (schema.get("properties") or {}).items():
        if name in out:
            continue
        if "default" in prop:
            default = prop["default"]
            if isinstance(default, dict) and prop.get("type") == "object":
                default = _fill({}, prop)
            out[name] = json.loads(json.dumps(default))  # never share a mutable default
    for name, prop in (schema.get("properties") or {}).items():
        if isinstance(out.get(name), dict) and prop.get("type") == "object" and prop.get("properties"):
            out[name] = _fill(out[name], prop)
    return out


def _check(value: Any, schema: dict[str, Any], *, path: str) -> Any:
    where = path or "<root>"
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            raise SchemaError(f"{where}: expected an object")
        props = schema.get("properties") or {}
        unknown = set(value) - set(props)
        if unknown:
            raise SchemaError(f"{where}: unknown fields {sorted(unknown)}")
        for name in schema.get("required") or ():
            if name not in value:
                raise SchemaError(f"{where}: missing required field {name!r}")
        filled = _fill(value, schema)
        return {
            name: _check(filled[name], props[name], path=f"{path}.{name}" if path else name)
            for name in props
            if name in filled
        }
    if kind == "array":
        if not isinstance(value, list):
            raise SchemaError(f"{where}: expected a list")
        limit = schema.get("maxItems")
        if limit is not None and len(value) > limit:
            raise SchemaError(f"{where}: at most {limit} items, got {len(value)}")
        item_schema = schema.get("items") or {}
        return [_check(item, item_schema, path=f"{where}[{i}]") for i, item in enumerate(value)]
    if kind == "integer":
        # bool is an int in Python; a checkbox must not pass as a duration.
        if isinstance(value, bool) or not isinstance(value, int):
            raise SchemaError(f"{where}: expected an integer")
        _check_bounds(value, schema, where)
        return value
    if kind == "string":
        if not isinstance(value, str):
            raise SchemaError(f"{where}: expected a string")
        low, high = schema.get("minLength"), schema.get("maxLength")
        if low is not None and len(value) < low:
            raise SchemaError(f"{where}: shorter than {low} characters")
        if high is not None and len(value) > high:
            raise SchemaError(f"{where}: longer than {high} characters")
        enum = schema.get("enum")
        if enum is not None and value not in enum:
            raise SchemaError(f"{where}: {value!r} not in {enum}")
        return value
    return value


def _check_bounds(value: int, schema: dict[str, Any], where: str) -> None:
    low, high = schema.get("minimum"), schema.get("maximum")
    if low is not None and value < low:
        raise SchemaError(f"{where}: {value} below minimum {low}")
    if high is not None and value > high:
        raise SchemaError(f"{where}: {value} above maximum {high}")
    enum = schema.get("enum")
    if enum is not None and value not in enum:
        raise SchemaError(f"{where}: {value!r} not in {enum}")
