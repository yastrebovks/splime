"""Closed data-only dispatch contract. Importing it never opens stores or executes Core."""

from __future__ import annotations

import json
from importlib.resources import files
from typing import Any, cast

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry

from .errors import ErrorCode, PersonalError
from .validation import canonical


def document(name: str, value: Any) -> dict[str, Any]:
    schema = json.loads(files("spl.personal").joinpath("dispatch-v1.json").read_text())
    validator = Draft202012Validator(
        {**schema, "oneOf": [{"$ref": "#/$defs/" + name}]}, format_checker=FormatChecker(), registry=Registry()
    )
    if len(canonical(value)) > 262144 or not validator.is_valid(value):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    return cast(dict[str, Any], json.loads(json.dumps(value)))


def data_schema(value: Any, depth: int = 0) -> None:
    allowed = {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "enum",
        "const",
        "maxItems",
        "minItems",
    }
    if not isinstance(value, dict) or set(value) - allowed or depth > 4 or len(canonical(value)) > 8192:
        raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
    if value.get("type") == "object":
        if (
            value.get("additionalProperties") is not False
            or not isinstance(value.get("properties"), dict)
            or len(value["properties"]) > 32
        ):
            raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
        for prop in value["properties"].values():
            data_schema(prop, depth + 1)
    elif value.get("type") == "array":
        if type(value.get("maxItems")) is not int or not 0 <= value["maxItems"] <= 100:
            raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
        data_schema(value.get("items"), depth + 1)
    elif value.get("type") not in {"string", "integer", "number", "boolean", "null"}:
        raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
    try:
        Draft202012Validator.check_schema(value)
    except Exception:
        raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT) from None


def validate_result(schema: dict[str, Any], value: Any) -> None:
    data_schema(schema)
    if len(canonical(value)) > 65536 or not Draft202012Validator(schema, registry=Registry()).is_valid(value):
        raise PersonalError(ErrorCode.RESULT_INVALID)
