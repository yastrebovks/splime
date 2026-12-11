"""Versioned content-free Personal telemetry. Closed, event-specific allowlists.

This contract supplies no execution, billing or security authority. Public content
identities must be selected from a trusted manifest by the producer, never a filename.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from spl.core.json_contract import dumps

CONTRACT = "spl.personal_telemetry.v1"
SCHEMA_VERSION = 1
MAX_EVENT_BYTES = 16384
MAX_BATCH_BYTES = 262144
MAX_BATCH_EVENTS = 100
MAX_QUEUE_BYTES = 16777216
MAX_QUEUE_EVENTS = 20000
MAX_AGE_SECONDS = 14 * 86400
POLICY_VERSION = 1
CAPABILITIES = [
    "spl.personal_telemetry.ingest.v1",
    "spl.personal_telemetry.management.v1",
    "spl.personal_telemetry.account.v1",
    "spl.personal_telemetry.cohorts.v1",
]


def obj(fields: dict, required: tuple | list = ()) -> dict:
    return {"type": "object", "additionalProperties": False, "properties": fields, "required": list(required)}


def enum(*values) -> dict:
    return {"enum": list(values)}


ID = {"type": "string", "format": "uuid"}
NID = {"anyOf": [ID, {"type": "null"}]}
COUNT = {"type": "integer", "minimum": 0, "maximum": 9007199254740991}
NUMBER = {"type": "number", "minimum": 0, "maximum": 9007199254740991}
NULL_COUNT = {"anyOf": [COUNT, {"type": "null"}]}
NULL_NUMBER = {"anyOf": [NUMBER, {"type": "null"}]}
STAMP = {"type": "string", "format": "date-time", "maxLength": 40}
VERSION = {"type": "string", "pattern": r"^[a-zA-Z0-9_.+\-]{1,96}$"}
PUBLIC_REF = {"type": ["string", "null"], "pattern": r"^[a-zA-Z0-9_@./:+\-]{1,160}$", "maxLength": 160}
REASON = enum(
    None,
    "not_reported",
    "unsupported",
    "not_started",
    "unconfirmed_end",
    "estimated",
    "pre_instrumentation",
    "storage_gap",
    "expired",
    "overflow",
    "invalid",
    "other",
)
STATUS = enum(
    "planned",
    "queued",
    "started",
    "running",
    "waiting",
    "succeeded",
    "failed",
    "cancelled",
    "expired",
    "rejected",
    "unknown",
    "skipped",
    "ready",
)
SOURCE = enum(
    "personal", "chat", "studio", "sdk", "mcp", "schedule", "model_api", "internal", "demo", "qualification", "unknown"
)
ORIGIN = enum("user", "import", "restore", "clone", "builtin", "generated", "unknown")
ROLE = enum("root", "attempt", "child", "generation")
CODE = enum(
    "none",
    "invalid_input",
    "permission",
    "admission",
    "budget",
    "context",
    "output_limit",
    "unavailable",
    "runtime",
    "cancelled",
    "timeout",
    "transport",
    "storage",
    "integrity",
    "unsupported",
    "other",
    "unknown",
)
MODALITY = enum("text", "embedding", "image", "audio", "ocr", "rerank", "unknown")
SAMPLING = obj(
    {
        **{
            k: {"type": "number"}
            for k in ("temperature", "top_p", "min_p", "repeat_penalty", "presence_penalty", "frequency_penalty")
        },
        **{k: {"type": "integer"} for k in ("top_k", "seed")},
    },
    [],
)
MODEL = obj(
    {
        "scope": enum("public", "private", "unknown"),
        "pseudonym": NID,
        "public_id": {"type": ["string", "null"], "pattern": r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,159}$"},
        "revision": {"type": ["string", "null"], "pattern": r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,159}$"},
        "quantization": enum(
            None,
            "F32",
            "F16",
            "BF16",
            "Q2_K",
            "Q3_K",
            "Q4_0",
            "Q4_K_M",
            "Q4_K_S",
            "Q5_K_M",
            "Q5_0",
            "Q6_K",
            "Q8_0",
            "other",
        ),
        "architecture": enum(None, "llama", "qwen", "mistral", "gemma", "flux", "whisper", "other"),
        "runtime": enum(None, "llama.cpp", "stable-diffusion.cpp", "whisper.cpp", "onnx", "other"),
        "runtime_build": {"type": ["string", "null"], "pattern": r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$"},
        "backend": enum(None, "cpu", "metal", "cuda", "vulkan", "rocm", "onnx", "other"),
        "context_tokens": NULL_COUNT,
        "max_output_tokens": NULL_COUNT,
        "thinking": enum(None, "on", "off"),
        "offload_layers": NULL_COUNT,
        "concurrency": NULL_COUNT,
        "placement": enum(None, "host", "docker", "remote", "unknown"),
        "sampling": SAMPLING,
        "reason": REASON,
    },
    ["scope"],
)
USAGE = obj(
    {
        "input_tokens": NULL_COUNT,
        "cached_input_tokens": NULL_COUNT,
        "output_tokens": NULL_COUNT,
        "reasoning_tokens": NULL_COUNT,
        "total_tokens": NULL_COUNT,
        "images": NULL_COUNT,
        "audio_seconds": NULL_NUMBER,
        "pages": NULL_COUNT,
        "authority": enum("runtime", "estimated", "unknown"),
        "reason": REASON,
    },
    ["authority", "reason"],
)
TIMINGS = obj(
    {
        **{k: NULL_NUMBER for k in ("queue_ms", "load_ms", "ttft_ms", "prefill_ms", "decode_ms", "total_ms")},
        "cold": enum(None, True, False),
        "authority": enum("runtime", "monotonic", "estimated", "unknown"),
        "reason": REASON,
    },
    ["authority", "reason"],
)
RESOURCES = obj(
    {
        "scope": enum("runtime", "process_tree", "host", "unknown"),
        "source": enum("existing_admission_runtime", "unknown"),
        "measured_at": STAMP,
        **{
            k: NULL_COUNT
            for k in (
                "estimated_memory_bytes",
                "reserved_memory_bytes",
                "budget_memory_bytes",
                "observed_peak_memory_bytes",
            )
        },
        "reason": REASON,
    },
    ["scope", "source", "measured_at", "reason"],
)
COMMON_EXECUTION = {
    "status": STATUS,
    "role": ROLE,
    "root_id": NID,
    "parent_id": NID,
    "end_confirmed": enum(None, True, False),
    "code": CODE,
}
HARDWARE = obj(
    {
        "snapshot_id": ID,
        "measured_at": STAMP,
        "source": enum("existing_measurement", "owner_fixture"),
        "scope": enum("host", "container", "vm", "unknown"),
        "os": enum("macos", "linux", "windows", "other", "unknown"),
        "arch": enum("arm64", "x86_64", "other", "unknown"),
        "cpu_cores": NULL_COUNT,
        "ram_bytes": NULL_COUNT,
        "unified_bytes": NULL_COUNT,
        "dedicated_gpu_bytes": {"type": "array", "maxItems": 16, "items": COUNT},
        "gpu_backend": enum("metal", "cuda", "vulkan", "rocm", "cpu", "unknown"),
        "reason": REASON,
    },
    ["snapshot_id", "measured_at", "source", "scope", "os", "arch", "reason"],
)
PROPERTIES = {
    "personal_started": obj({"startup": enum("successful")}, ["startup"]),
    "entity_created": obj(
        {"kind": enum("agent", "function", "workflow", "preset"), "origin": ORIGIN}, ["kind", "origin"]
    ),
    "entity_revision_created": obj(
        {"kind": enum("agent", "function", "workflow", "preset"), "origin": ORIGIN}, ["kind", "origin"]
    ),
    "request_transition": obj(
        {**COMMON_EXECUTION, "kind": enum("agent", "function", "workflow", "task", "model")}, ["status", "role", "kind"]
    ),
    "attempt_transition": obj(COMMON_EXECUTION, ["status", "role"]),
    "generation_transition": obj(
        {
            **COMMON_EXECUTION,
            "modality": MODALITY,
            "configuration": {"type": ["string", "null"], "pattern": "^[0-9a-f]{64}$"},
            "hardware_snapshot_id": NID,
            "recipe_release_id": NID,
            "recipe_variant": {"anyOf": [VERSION, {"type": "null"}]},
            "recipe_configuration": {"type": ["string", "null"], "pattern": "^[0-9a-f]{64}$"},
            "requested_model": MODEL,
            "actual_model": MODEL,
            "usage": USAGE,
            "timings": TIMINGS,
            "resources": RESOURCES,
        },
        ["status", "role", "modality"],
    ),
    "function_call": obj(COMMON_EXECUTION, ["status", "role"]),
    "schedule_occurrence": obj({"status": STATUS, "root_id": NID, "code": CODE}, ["status"]),
    "preparation_transition": obj(
        {"kind": enum("import", "download", "runtime", "qualification"), "status": STATUS, "code": CODE},
        ["kind", "status"],
    ),
    "admission_refused": obj({"role": ROLE, "code": CODE}, ["role", "code"]),
    "recovery": obj(
        {"kind": enum("restart", "restore", "clone", "reconcile"), "status": STATUS, "code": CODE}, ["kind", "status"]
    ),
    "hub_transition": obj(
        {
            "stage": enum("view", "plan", "install", "qualification", "first_run", "repeat_run"),
            "status": STATUS,
            "release_id": NID,
            "variant": VERSION,
            "configuration": {"type": ["string", "null"], "pattern": "^[0-9a-f]{64}$"},
            "code": CODE,
        },
        ["stage", "status"],
    ),
    "coverage_gap": obj({"reason": REASON, "count": COUNT}, ["reason", "count"]),
    "hardware_snapshot": HARDWARE,
}
_BASE = {
    "contract": {"const": CONTRACT},
    "schema_version": {"const": 1},
    "event_type": enum(*PROPERTIES),
    "event_id": ID,
    "installation_id": ID,
    "producer_incarnation_id": ID,
    "sequence": {"type": "integer", "minimum": 1, "maximum": 9007199254740991},
    "privacy_epoch": ID,
    "process_session_id": ID,
    "occurred_at": STAMP,
    "app_version": VERSION,
    "build_version": VERSION,
    "source": SOURCE,
    "subject_id": NID,
}
EVENT_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": CONTRACT,
    "oneOf": [
        obj({**_BASE, "event_type": {"const": event}, "properties": props}, [*_BASE, "properties"])
        for event, props in PROPERTIES.items()
    ],
}
_VALIDATORS = {
    kind: Draft202012Validator(schema, format_checker=FormatChecker())
    for kind, schema in zip(PROPERTIES, EVENT_SCHEMA["oneOf"])
}


class TelemetryValidationError(ValueError):
    """Safe code only; never echoes rejected user content."""


def canonical_event(event: dict[str, Any]) -> bytes:
    return dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def validate_event(event: Any) -> dict[str, Any]:
    # Iterative channel budget, before recursive serializers/validators. Product
    # data/code/model limits are unrelated to this optional analytics envelope.
    stack = [(event, 0)]
    nodes = 0
    while stack:
        value, depth = stack.pop()
        nodes += 1
        if depth > 12 or nodes > 4096:
            raise TelemetryValidationError("invalid_schema")
        if isinstance(value, dict):
            stack.extend((child, depth + 1) for child in value.values())
        elif isinstance(value, list):
            stack.extend((child, depth + 1) for child in value)
    try:
        encoded = canonical_event(event)
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise TelemetryValidationError("invalid_schema") from None
    validator = (
        _VALIDATORS.get(event.get("event_type"))
        if isinstance(event, dict) and isinstance(event.get("event_type"), str)
        else None
    )
    if len(encoded) > MAX_EVENT_BYTES or validator is None or not validator.is_valid(event):
        raise TelemetryValidationError("invalid_schema")
    # A private identity can never carry a global artifact/content identity.
    for key in ("requested_model", "actual_model"):
        model = event.get("properties", {}).get(key)
        if model and model["scope"] != "public" and any(model.get(k) is not None for k in ("public_id", "revision")):
            raise TelemetryValidationError("private_identity")
    usage = event.get("properties", {}).get("usage", {})
    if usage.get("reasoning_tokens") is not None and usage.get("output_tokens") is not None:
        if usage["reasoning_tokens"] > usage["output_tokens"]:
            raise TelemetryValidationError("invalid_usage")
    if event.get("event_type") == "hardware_snapshot":
        h = event["properties"]
        if h.get("unified_bytes") is not None and h.get("dedicated_gpu_bytes"):
            raise TelemetryValidationError("overlapping_memory")
    return deepcopy(event)


def utc_stamp() -> str:
    from datetime import timezone

    return datetime.now(timezone.utc).isoformat()
