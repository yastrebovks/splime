"""Closed HTTP event projection; private audit/process evidence stays in SQLite."""

from __future__ import annotations

from functools import lru_cache
from importlib.resources import files
import json
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry

from .errors import ErrorCode, PersonalError


@lru_cache(maxsize=1)
def _schema() -> dict[str, Any]:
    return json.loads(files("spl.personal").joinpath("public-events-v1.json").read_text())  # type: ignore[no-any-return]


def _project(value: Any, schema: dict[str, Any]) -> Any:
    if schema.get("type") == "object" and isinstance(value, dict):
        projected = {}
        for key, child in schema["properties"].items():
            if key in value:
                safe = _project(value[key], child)
                if Draft202012Validator(child, registry=Registry()).is_valid(safe):
                    projected[key] = safe
        return projected
    if schema.get("type") == "array" and isinstance(value, list):
        return [_project(item, schema["items"]) for item in value[: schema["maxItems"]]]
    # Never copy a container where only a scalar has been allowlisted.
    return value if not isinstance(value, (dict, list)) else None


def public_event(event: dict[str, Any]) -> dict[str, Any]:
    """Preserve seq/time for every kind, including future private event families."""
    definitions = _schema()["$defs"]
    kind = event["kind"] if event.get("kind") in definitions else "unknown"
    schema = definitions[kind]
    safe = {
        "task_id": event["task_id"],
        "seq": event["seq"],
        "kind": kind,
        "body": _project(event.get("body"), schema["properties"]["body"]) if kind != "unknown" else {},
        "created_at": event["created_at"],
    }
    if not Draft202012Validator(schema, format_checker=FormatChecker(), registry=Registry()).is_valid(safe):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    return safe
