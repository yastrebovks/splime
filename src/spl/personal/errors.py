"""Closed, payload-free storage errors; transport mapping belongs to stage04."""

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    INVALID_JSON = "invalid_json"
    INVALID_SCHEMA = "invalid_schema"
    UNSUPPORTED_FORMAT = "unsupported_format"
    IDENTITY_MISMATCH = "identity_mismatch"
    SCOPE_DENIED = "scope_denied"
    MISSING_ENTITY = "missing_entity"
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"
    SUMMARY_CHANGED = "summary_changed"
    HOLD_ACTIVE = "hold_active"
    OVERLAP = "overlap"
    ARTIFACT_EXPIRED = "artifact_expired"
    REVISION_CONFLICT = "revision_conflict"
    STALE_QUESTION = "stale_question"
    INPUT_TOO_LARGE = "input_too_large"
    PIN_MISSING = "pin_missing"
    BUDGET_EXHAUSTED = "budget_exhausted"
    REVOKED = "revoked"
    RECEIPT_PENDING = "receipt_pending"
    STORAGE_BUSY = "storage_busy"
    STORAGE_IO = "storage_io"
    SCHEMA_TOO_NEW = "schema_too_new"
    ARTIFACT_UNAVAILABLE = "artifact_unavailable"
    STORAGE_RESERVE = "storage_reserve"
    RUNTIME_UNAVAILABLE = "runtime_unavailable"
    PROCESS_UNCERTAIN = "process_uncertain"
    RESULT_INVALID = "result_invalid"
    HOST_AUTHORITY_CONFLICT = "host_authority_conflict"
    RESOURCE_WAIT = "resource_wait"
    TELEMETRY_STALE = "telemetry_stale"
    ENFORCEMENT_UNAVAILABLE = "enforcement_unavailable"
    QUEUE_FULL = "queue_full"


class PersonalError(Exception):
    """Never interpolate SQL, payloads, paths or exception messages into errors."""

    def __init__(self, code: ErrorCode, *, current_revision: int | None = None):
        self.code = code
        self.current_revision = current_revision
        super().__init__(code.value)

    def to_dict(self, correlation_id: str) -> dict[str, Any]:
        error: dict[str, Any] = {
            "schema_version": 1,
            "code": self.code.value,
            "message": self.code.value,
            "retryable": self.code in {ErrorCode.STORAGE_BUSY, ErrorCode.RECEIPT_PENDING},
            "correlation_id": correlation_id,
        }
        if self.current_revision is not None:
            error["current_revision"] = self.current_revision
        return {"error": error}
