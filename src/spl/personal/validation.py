"""Closed packaged v1/design3 schema plus byte/range/semantic front door."""

from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import time
from copy import deepcopy
from datetime import UTC, datetime
from functools import lru_cache
from importlib.resources import files
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfoNotFoundError

import rfc8785
from jsonschema import Draft202012Validator, FormatChecker

from spl.core.json_contract import validate_json_value
from .errors import ErrorCode, PersonalError

BODY_BYTES = 1_048_576
TEXT_BYTES = 32_768
MESSAGE_BYTES = 16_384
FILE_BYTES = 10_485_760
INPUT_BYTES = 67_108_864
LOG_BYTES = 5_242_880
SAFE_INTEGER = 9_007_199_254_740_991


def integer(value: Any, *, minimum: int = 0, maximum: int = SAFE_INTEGER) -> None:
    """Validate public integer parameters before SQLite binding (bool is not int)."""
    if type(value) is not int or not minimum <= value <= maximum:
        raise PersonalError(ErrorCode.INVALID_SCHEMA)


def revision_integer(value: Any, *, minimum: int = 0) -> int:
    """Compatible revision representation, including already persisted JSON 1.0."""
    if type(value) is float and math.isfinite(value) and value.is_integer() and minimum <= value <= SAFE_INTEGER:
        return int(value)
    integer(value, minimum=minimum)
    return value  # type: ignore[no-any-return]


def next_counter(value: int | float) -> int:
    value = revision_integer(value)
    if value == SAFE_INTEGER:
        raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=value)
    return value + 1


def payload_context(payload: dict[str, Any], context: dict[str, Any]) -> None:
    if payload["kind"] == "solution" and (
        context["route"] != "approved_solution" or payload["solution_ref"] != context["solution_ref"]
    ):
        raise PersonalError(ErrorCode.PIN_MISSING)


def new_id() -> str:
    """RFC9562 UUIDv7: millisecond timestamp plus cryptographic random bits."""
    value = ((time.time_ns() // 1_000_000) << 80) | (7 << 76)
    value |= secrets.randbits(12) << 64
    value |= 2 << 62
    value |= secrets.randbits(62)
    return str(UUID(int=value))


def utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def timestamp(value: str) -> datetime:
    try:
        if (
            not isinstance(value, str)
            or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z", value) is None
        ):
            raise ValueError
        result = datetime.fromisoformat(value[:-1] + "+00:00")
        if result.tzinfo != UTC:
            raise ValueError
        return result
    except (ValueError, TypeError):
        raise PersonalError(ErrorCode.INVALID_SCHEMA) from None


def nominal_seconds(value: str) -> int:
    moment = timestamp(value)
    fractional = value.split(".", 1)[1][:-1] if "." in value else ""
    if moment.second or moment.microsecond or any(char != "0" for char in fractional):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    return int(moment.timestamp())


def _bounds(value: Any, depth: int = 0) -> None:
    if depth > 32:
        raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
    if type(value) is int and abs(value) > SAFE_INTEGER:
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    if type(value) is float and not math.isfinite(value):
        raise PersonalError(ErrorCode.INVALID_JSON)
    if type(value) in (dict, list):
        for item in value.values() if type(value) is dict else value:
            _bounds(item, depth + 1)


def _check(value: Any) -> None:
    try:
        _bounds(value)
        validate_json_value(value)
    except (ValueError, RecursionError, UnicodeError):
        raise PersonalError(ErrorCode.INVALID_JSON) from None


def loads(raw: bytes, *, max_bytes: int = BODY_BYTES) -> Any:
    if not isinstance(raw, bytes):
        raise PersonalError(ErrorCode.INVALID_JSON)
    if len(raw) > max_bytes:
        raise PersonalError(ErrorCode.INPUT_TOO_LARGE)

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise PersonalError(ErrorCode.INVALID_JSON)
            result[key] = value
        return result

    try:
        value = json.loads(raw.decode("utf-8", errors="strict"), object_pairs_hook=pairs)
        _check(value)
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise PersonalError(ErrorCode.INVALID_JSON) from None


def canonical(value: Any) -> bytes:
    _check(value)
    try:
        return rfc8785.dumps(value)
    except (ValueError, UnicodeError):
        raise PersonalError(ErrorCode.INVALID_JSON) from None


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


@lru_cache(maxsize=1)
def schema() -> dict[str, Any]:
    return json.loads(files(__package__).joinpath("contracts-v1.json").read_bytes())  # type: ignore[no-any-return]


def validate(kind: str, value: Any, *, _historical_calendar: bool = False) -> Any:
    """Return a detached copy: callers cannot mutate a validated object later."""
    encoded = canonical(value)
    if len(encoded) > BODY_BYTES:
        raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
    doc = schema()
    if kind not in doc["$defs"]:
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    validator = Draft202012Validator({"$ref": f"#/$defs/{kind}", "$defs": doc["$defs"]}, format_checker=FormatChecker())
    if not validator.is_valid(value):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    # A binary64 value may canonically serialize as an integer outside the
    # safe-integer interval (RFC8785 AppendixB). Preserve its validated type.
    detached = _integer_fields(deepcopy(value), doc["$defs"][kind], doc)
    _semantic(kind, detached, _historical_calendar=_historical_calendar)
    return detached


def _integer_fields(value: Any, node: Any, doc: dict[str, Any]) -> Any:
    """Walk trusted packaged schema only; arbitrary number/schema payloads stay raw."""
    if not isinstance(node, dict):
        return value
    if "$ref" in node:
        value = _integer_fields(value, doc["$defs"][node["$ref"].removeprefix("#/$defs/")], doc)
    for keyword in ("oneOf", "anyOf"):
        for branch in node.get(keyword, []):
            if Draft202012Validator({**branch, "$defs": doc["$defs"]}).is_valid(value):
                value = _integer_fields(value, branch, doc)
                break
    for branch in node.get("allOf", []):
        value = _integer_fields(value, branch, doc)
    if "if" in node:
        selected = "then" if Draft202012Validator({**node["if"], "$defs": doc["$defs"]}).is_valid(value) else "else"
        value = _integer_fields(value, node.get(selected), doc)
    if node.get("type") == "integer":
        return revision_integer(value, minimum=-SAFE_INTEGER)
    if isinstance(value, dict):
        props = node.get("properties", {})
        for key, item in value.items():
            value[key] = _integer_fields(item, props.get(key, node.get("additionalProperties")), doc)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            value[index] = _integer_fields(item, node.get("items"), doc)
    return value


def text_bytes(value: str, limit: int = TEXT_BYTES, *, nonempty: bool = False) -> None:
    if not isinstance(value, str) or (nonempty and not value):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError:
        raise PersonalError(ErrorCode.INVALID_JSON) from None
    if size > limit:
        raise PersonalError(ErrorCode.INPUT_TOO_LARGE)


def _semantic(kind: str, obj: Any, *, _historical_calendar: bool = False) -> None:
    if kind in {"draft", "acceptance_snapshot", "schedule"}:
        _semantic("draft_payload", obj["payload"])
    if kind in {"acceptance_snapshot", "schedule"}:
        payload_context(obj["payload"], obj["context"])
    if kind == "draft_payload":
        text_bytes(obj["text"])
        refs = obj["input_refs"]
        if len({r["id"] for r in refs}) != len(refs) or sum(r["bytes"] for r in refs) > INPUT_BYTES:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if any(r["bytes"] > FILE_BYTES or r["state"] != "ready" or r["scope"] != "selected_input" for r in refs):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if obj["kind"] == "solution":
            args = obj["arguments"]
            if len(canonical(args)) > 65536:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            for arg in args.values():
                if arg["type"] == "input_ref" and arg["value"] not in [
                    {"id": r["id"], "sha256": r["sha256"]} for r in refs
                ]:
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
    if kind == "message":
        text_bytes(obj["text"], MESSAGE_BYTES, nonempty=True)
        if (obj["question_id"] is None) != (obj["question_revision"] == 0):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
    if kind == "acceptance_snapshot":
        without = {k: v for k, v in obj.items() if k != "summary_digest"}
        if digest(without) != obj["summary_digest"]:
            raise PersonalError(ErrorCode.SUMMARY_CHANGED)
        refs = [{"id": r["id"], "sha256": r["sha256"]} for r in obj["payload"]["input_refs"]]
        if obj["scope"]["input_refs"] != refs or obj["scope"]["tool_digests"] != obj["context"]["tool_digests"]:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
    if kind == "budget":
        if obj["used_actions"] + obj["reserved_actions"] > obj["max_actions"]:
            raise PersonalError(ErrorCode.BUDGET_EXHAUSTED)
        if obj["charged_tokens"] > obj["max_tokens"] or obj["active_ms"] > obj["max_active_ms"]:
            raise PersonalError(ErrorCode.BUDGET_EXHAUSTED)
        timestamp(obj["wall_deadline"])
    if kind == "authorization_template":
        issued, expiry = timestamp(obj["issued_at"]), timestamp(obj["expires_at"])
        if not 0 < (expiry - issued).total_seconds() <= 30 * 86400:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
    if kind == "schedule":
        _semantic("schedule_calendar", obj["calendar"], _historical_calendar=_historical_calendar)
        if obj["last_nominal_utc"] is not None:
            nominal_seconds(obj["last_nominal_utc"])
    if kind == "schedule_calendar":
        try:
            # Historical once UTC is evidence, never reinterpreted under new rules.
            if _historical_calendar:
                if obj["kind"] == "once" and obj["nominal_utc"] is not None:
                    nominal_seconds(obj["nominal_utc"])
                return
            from .timezones18 import zone as pinned_zone

            zone = pinned_zone(obj["timezone"])
            if obj["kind"] == "once":
                local = datetime.fromisoformat(obj["local_date"] + "T" + obj["local_time"]).replace(tzinfo=zone, fold=0)
                utc = local.astimezone(UTC)
                exists = utc.astimezone(zone).replace(tzinfo=None) == local.replace(tzinfo=None)
                nominal = obj["nominal_utc"]
                if (not exists and nominal is not None) or (exists and (nominal is None or timestamp(nominal) != utc)):
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
            elif obj["end"]["kind"] == "date" and obj["end"]["last_local_date"] < obj["start_date"]:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
        except (ValueError, ZoneInfoNotFoundError):
            raise PersonalError(ErrorCode.INVALID_SCHEMA) from None
    if kind == "occurrence":
        nominal_seconds(obj["nominal_utc"])
