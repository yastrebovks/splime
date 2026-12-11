"""Bounded machine diagnostics; no raw messages/argv/auth/payload."""

from __future__ import annotations
import hashlib
import json
from typing import Any

RECEIPT_KEYS = {
    "schema_version",
    "receipt_id",
    "allocation_id",
    "authority_id",
    "epoch",
    "scope",
    "stage",
    "phase",
    "reason",
    "consumer",
    "strict_host_total_ready",
    "lifecycle",
    "totals",
    "readings",
    "policy",
    "demand",
    "exclude_key",
    "admitted_other_allocations",
    "existing_io_count",
    "requested_profile",
}
PHASE_NOTES = {
    "response_close",
    "connection_close",
    "worker_join",
    "lease_release",
    "terminate_owned",
    "read_file_close",
    "directory_close",
    "write_file_close",
    "FileIO.finish",
}


def _receipt(value: Any) -> dict | None:
    if not isinstance(value, dict):
        return None

    def clean(item: Any, depth: int = 0) -> Any:
        if depth > 8:
            return {"diagnostic_truncated": True}
        if isinstance(item, dict):
            return {
                k: clean(v, depth + 1)
                for k, v in item.items()
                if isinstance(k, str)
                and not any(
                    word in k.lower()
                    for word in ("authorization", "api_key", "password", "credential", "cookie", "secret")
                )
            }
        if isinstance(item, list):
            return [clean(v, depth + 1) for v in item[:64]]
        if isinstance(item, str) and len(item) > 1024:
            return {"omitted_string_sha256": hashlib.sha256(item.encode()).hexdigest()}
        return item

    selected = {k: clean(v) for k, v in value.items() if k in RECEIPT_KEYS}
    try:
        raw = json.dumps(selected, allow_nan=False, separators=(",", ":")).encode()
    except (TypeError, ValueError):
        return dict(reason="invalid_diagnostic_receipt")
    if len(raw) > 16384:
        return dict(reason="oversized_diagnostic_receipt", sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw))
    return json.loads(raw)


def diagnostic(exc: BaseException | None) -> dict:
    """Preserve typed primary, all independent leaves, causes and refusals.

    Node/depth bounds are explicit; truncation is never reported as complete.
    Notes are limited to producer phase tags; arbitrary exception strings and
    attrs (which can contain credentials/content) are deliberately not logged.
    """
    errors = []
    unknown = False
    truncated = False

    def walk(error: BaseException, ancestors: set[int], depth: int) -> None:
        nonlocal unknown, truncated
        unknown = unknown or bool(getattr(error, "physical_io_end_unknown", False))
        if depth > 16 or len(errors) >= 64 or id(error) in ancestors:
            truncated = True
            return
        path = ancestors | {id(error)}
        if isinstance(error, BaseExceptionGroup):
            for child in error.exceptions:
                walk(child, path, depth + 1)
            return
        item = dict(
            type=type(error).__name__,
            code=str(getattr(error, "code", type(error).__name__))[:160],
            errno=getattr(error, "errno", None),
            notes=[n for n in getattr(error, "__notes__", []) if n in PHASE_NOTES],
        )
        for key in ("resource_refusal", "admission_refusal"):
            value = _receipt(getattr(error, key, None))
            if value is not None:
                item[key] = value
        errors.append(item)
        if error.__cause__ is not None:
            walk(error.__cause__, path, depth + 1)

    if exc is not None:
        walk(exc, set(), 0)
    return dict(
        primary=errors[0] if errors else None,
        errors=errors,
        physical_io_end_unknown=unknown,
        diagnostic_complete=not truncated,
    )


def failure_result(
    exc: BaseException | None, *, process_end: str, io_end: str, cleanup_errors: list | None = None
) -> dict:
    """Use consistently in prepare/query known/unknown branches."""
    details = diagnostic(exc)
    primary = details["primary"] or {}
    io_unknown = details["physical_io_end_unknown"] or io_end != "parent_handles_closed"
    physical = "owned_tree_ended" if process_end == "owned_tree_ended" and not io_unknown else "unknown"
    return dict(
        primary=primary.get("code"),
        primary_type=primary.get("type"),
        diagnostic=details,
        resource_refusal=primary.get("resource_refusal"),
        admission_refusal=primary.get("admission_refusal"),
        cleanup_errors=cleanup_errors or [],
        process_end=process_end,
        io_end="unknown" if io_unknown else io_end,
        physical_end=physical,
    )
