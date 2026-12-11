"""Bounded context representations; originals, criteria and API JSON remain authoritative."""

from __future__ import annotations
import importlib.metadata
import math
import re
from typing import Any
from .validation import canonical, digest, loads
from .model_catalog import ModelError

# Independently authored Apache-2.0 derived style fragment, upstream Caveman v4.0.0.
# This is data for an approved prompt, never agent instructions or tool authority.
CONCISE_VERSION = "caveman-derived-v4.0.0-spl09.1"
CONCISE = "Use concise complete sentences in the requested language. Preserve every number, unit, negation, exception, code and required format. If detail is requested, provide the requested detail. Do not omit evidence or uncertainty."


def typed_json(value: Any, depth: int = 0) -> None:
    if depth > 12:
        raise ModelError("representation_depth_limit")
    if value is None or type(value) in (str, bool):
        return
    if type(value) is int and abs(value) <= 9007199254740991:
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is list and len(value) <= 256:
        for v in value:
            typed_json(v, depth + 1)
        return
    if type(value) is dict and len(value) <= 128 and all(isinstance(k, str) for k in value):
        for v in value.values():
            typed_json(v, depth + 1)
        return
    raise ModelError("representation_unsupported")


def typed_signature(value: Any) -> Any:
    if type(value) is dict:
        return ("object", [(k, typed_signature(v)) for k, v in sorted(value.items())])
    if type(value) is list:
        return ("array", [typed_signature(v) for v in value])
    return (type(value).__name__, repr(value))


def toon(value: Any) -> tuple[str, dict]:
    typed_json(value)
    if len(canonical(value)) > 65536:
        raise ModelError("representation_byte_limit")
    try:
        if importlib.metadata.version("toon-format") != "1.2.0":
            raise ModelError("toon_version_unavailable")
        from toon_format import encode, decode
    except ImportError:
        raise ModelError("toon_library_unavailable") from None
    encoded = encode(value)
    decoded = decode(encoded)
    # Python equality alone would confuse True/1, 1/1.0 or lose negative zero.
    if canonical(decoded) != canonical(value) or typed_signature(decoded) != typed_signature(value):
        raise ModelError("toon_roundtrip_failed")
    return encoded, dict(
        component="toon-format",
        version="1.2.0",
        source_digest=digest(value),
        view_digest=digest(encoded),
        roundtrip="typed_canonical_exact",
        authoritative="original_json",
    )


def tool_view(value: Any, *, exit_code: int | None, stderr: str | None, max_bytes: int = 2048) -> dict:
    if (
        (exit_code is not None and type(exit_code) is not int)
        or (stderr is not None and not isinstance(stderr, str))
        or not 256 <= max_bytes <= 8192
    ):
        raise ModelError("tool_view_invalid")
    raw = canonical(value)
    stderr_raw = (stderr or "").encode()
    messages = []

    # Failure signals are extracted from the whole bounded original before truncation.
    def inspect(v: Any, path: str = "$") -> None:
        if isinstance(v, dict):
            if any(
                k.lower() in ("failed", "failures", "errors") and val not in (False, 0, None, [], {})
                for k, val in v.items()
            ):
                messages.append(path)
            if any(
                k.lower() in ("status", "result")
                and isinstance(val, str)
                and val.lower() in ("fail", "failed", "error")
                for k, val in v.items()
            ):
                messages.append(path)
            for k, val in v.items():
                inspect(val, path + "/" + k.replace("~", "~0").replace("/", "~1"))
        elif isinstance(v, list):
            for i, val in enumerate(v):
                inspect(val, path + "/" + str(i))

    inspect(value)
    # UTF8 boundary bounded; full hashes/mapping remain inspectable on expansion.
    preview = raw[:max_bytes].decode("utf8", "ignore")
    err = stderr_raw[:512].decode("utf8", "ignore")
    return dict(
        schema_version=1,
        kind="tool_view09",
        original_digest=digest(value),
        original_bytes=len(raw),
        view=preview,
        exit_code=exit_code,
        exit_state="known" if exit_code is not None else "unknown",
        stderr=err if stderr is not None else None,
        stderr_state="captured" if stderr is not None else "unavailable",
        stderr_digest=digest(stderr) if stderr is not None else None,
        stderr_bytes=len(stderr_raw) if stderr is not None else None,
        failure_paths=messages[:64],
        failure_paths_omitted=max(0, len(messages) - 64),
        omitted_bytes=len(raw) - len(preview.encode()),
        truncated=len(raw) > max_bytes,
        stderr_truncated=len(stderr_raw) > 512,
        mapping=dict(kind="utf8_original_prefix", start=0, end=len(preview.encode())),
        execution="already_executed_no_replay",
        retention="original_task_owned_quota",
    )
