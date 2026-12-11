"""Bounded JSON diagnostics for existing preparation receipts; no log service."""

import base64
import hashlib
import json
import math


def bounded(value, limit=32768):
    """Exact ordinary JSON within the bound, otherwise a clearly partial value."""

    def clean(v, depth=0):
        if v is None or type(v) in {bool, int}:
            return v
        if type(v) is float:
            return v if math.isfinite(v) else {"unavailable": "nonfinite"}
        if isinstance(v, str):
            normal = v.encode("utf-8", errors="replace").decode("utf-8")
            if normal != v:
                return {"safe_text": normal[:1024], "invalid_unicode_replaced": True}
            return normal if len(normal) <= 131072 else {"prefix": normal[:1024], "truncated": True}
        if isinstance(v, bytes):
            return dict(
                prefix_base64=base64.b64encode(v[:1024]).decode(),
                retained_bytes=min(len(v), 1024),
                truncated=len(v) > 1024,
            )
        if depth >= 12:
            return {"unavailable": "depth_bound"}
        if type(v) is dict:
            if len(v) > 128:
                return {"unavailable": "field_bound"}
            return {
                str(k).encode("utf-8", errors="replace").decode("utf-8")[:256]: clean(x, depth + 1)
                for k, x in v.items()
            }
        if type(v) in {list, tuple}:
            return [clean(x, depth + 1) for x in v[:128]] + ([{"truncated": True}] if len(v) > 128 else [])
        return {"unavailable": type(v).__name__}

    result = clean(value)
    raw = json.dumps(result, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()
    if len(raw) <= limit:
        return result
    prefix = raw[: min(1024, limit // 2)]
    return dict(
        truncated=True,
        encoded_bytes=len(raw),
        prefix_base64=base64.b64encode(prefix).decode(),
        retained_bytes=len(prefix),
        retained_sha256=hashlib.sha256(prefix).hexdigest(),
        digest_scope="retained_prefix_only",
    )


def cause(exc):
    return dict(
        type=type(exc).__name__,
        code=str(getattr(exc, "code", type(exc).__name__)),
        message=str(exc).encode("utf-8", errors="replace").decode("utf-8")[:2048],
        errno=getattr(exc, "errno", None),
        cause=bounded(getattr(exc, "cause_summary", None)),
        resource_refusal=bounded(getattr(exc, "resource_refusal", None)),
        admission_refusal=bounded(getattr(exc, "admission_refusal", None)),
    )


def error(exc):
    return dict(
        **cause(exc),
        unknown=bool(getattr(exc, "unknown", False)),
        phase=getattr(exc, "phase", None),
        details=bounded(getattr(exc, "details", {})),
        diagnostics=bounded(list(getattr(exc, "diagnostics", ())), 2 << 20),
        cleanup_errors=bounded(list(getattr(exc, "cleanup_errors", ()))),
        cleanup_diagnostics=bounded(list(getattr(exc, "cleanup_diagnostics", ())), 2 << 20),
        secondary_diagnostics=bounded(list(getattr(exc, "secondary_diagnostics", ())), 2 << 20),
    )
