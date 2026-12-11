"""Bounded declared-time guard, never a signature or clock-accuracy verifier."""

from __future__ import annotations
from typing import Any
import base64
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import time
from urllib.parse import parse_qsl, urlsplit
from .core import require

# One request has the existing 30-second Clock. Two seconds dispatch slack and a
# five-second explicit clock uncertainty allowance must remain after that deadline.
# These are a finite software gate, not a universal TTL or an operational SLA.
POLICY = dict(
    version=1,
    request_seconds=30,
    dispatch_slack_seconds=2,
    clock_uncertainty_seconds=5,
    clock_jump_tolerance_seconds=1,
)
NS = 1_000_000_000


def stamp() -> dict[str, int]:
    return dict(utc_ns=time.time_ns(), monotonic_ns=time.monotonic_ns())


def valid_stamp(value: Any) -> bool:
    return (
        type(value) is dict
        and set(value) == {"utc_ns", "monotonic_ns"}
        and all(type(value[k]) is int and 0 < value[k] < 2**63 for k in value)
    )


def _epoch(value: Any) -> int:
    require(type(value) is int and 0 < value < 4_102_444_800, "EXPIRY_VALUE")
    return int(value) * NS


def _iso(value: str) -> int:
    require(type(value) is str and len(value) <= 64, "EXPIRY_VALUE")
    d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(d.tzinfo is not None, "EXPIRY_ZONE")
    return _epoch(int(d.timestamp()))


def _decode(value: str, cloudfront: bool = False) -> Any:
    require(type(value) is str and 0 < len(value) <= 3072, "EXPIRY_ENCODING")
    if cloudfront:
        value = value.replace("-", "+").replace("_", "=").replace("~", "/")
    else:
        value = value.replace("-", "+").replace("_", "/")
    value += "=" * (-len(value) % 4)
    raw = base64.b64decode(value, validate=True)
    require(len(raw) <= 4096, "EXPIRY_ENCODING")

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in items:
            require(key not in result, "EXPIRY_DUPLICATE_JSON")
            result[key] = value
        return result

    return json.loads(
        raw, object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError())
    )


def declared_expiry(url: str) -> dict[str, Any]:
    """Retain only declared bounds. Do not edit/reconstruct or validate a signed URL."""
    facts: list[dict[str, Any]] = []
    try:
        rows = parse_qsl(urlsplit(url).query, keep_blank_values=True, max_num_fields=32)
        signed_keys = {
            "signature",
            "policy",
            "expires",
            "sig",
            "se",
            "ske",
            "jwt",
            "x-amz-signature",
            "x-amz-date",
            "x-amz-expires",
            "key-pair-id",
            "x-amz-credential",
            "x-goog-signature",
            "hdnts",
            "hdnea",
        }
        relevant = [(k.lower(), v) for k, v in rows if k.lower() in signed_keys]
        if not relevant:
            return dict(signed=False, state="UNSIGNED", expiry_utc_ns=None, facts=[])
        values = {}
        for k, v in relevant:
            if k in values:
                return dict(signed=True, state="AMBIGUOUS", expiry_utc_ns=None, facts=facts)
            values[k] = v
        if "expires" in values:
            require(values["expires"].isascii() and values["expires"].isdigit(), "EXPIRY_VALUE")
            facts.append(dict(source="query.Expires", utc_ns=_epoch(int(values["expires"]))))
        if "policy" in values:
            doc = _decode(values["policy"], cloudfront=True)
            statements = doc["Statement"]
            require(type(statements) is list and len(statements) == 1, "EXPIRY_POLICY")
            bounds = statements[0]["Condition"]["DateLessThan"]
            require(type(bounds) is dict and len(bounds) == 1, "EXPIRY_POLICY")
            key = next(iter(bounds))
            require(key in ("EpochTime", "AWS:EpochTime"), "EXPIRY_POLICY")
            value = _epoch(bounds[key])
            facts.append(dict(source="Policy.DateLessThan", utc_ns=value))
            if "expires" in values and value != facts[0]["utc_ns"]:
                return dict(signed=True, state="AMBIGUOUS", expiry_utc_ns=None, facts=facts)
        for key in ("se", "ske"):
            if key in values:
                facts.append(dict(source="query." + key, utc_ns=_iso(values[key])))
        if "jwt" in values:
            parts = values["jwt"].split(".")
            require(len(parts) == 3, "EXPIRY_JWT")
            facts.append(dict(source="unverified.JWT.exp", utc_ns=_epoch(_decode(parts[1])["exp"])))
        if "x-amz-date" in values or "x-amz-expires" in values:
            d = datetime.strptime(values["x-amz-date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            seconds = values["x-amz-expires"]
            require(seconds.isascii() and seconds.isdigit() and 0 < int(seconds) <= 604800, "EXPIRY_VALUE")
            facts.append(dict(source="X-Amz-Date+Expires", utc_ns=_epoch(int(d.timestamp()) + int(seconds))))
        return dict(
            signed=True,
            state="KNOWN" if facts else "MISSING",
            facts=facts,
            expiry_utc_ns=min(x["utc_ns"] for x in facts) if facts else None,
        )
    except Exception as error:
        # Typed Refusal and malformed untrusted JSON both become unknown, not fresh.
        return dict(
            signed=True,
            state="MALFORMED",
            expiry_utc_ns=None,
            facts=facts,
            diagnostic=type(error).__name__[:64],
        )


def time_facts(headers: dict[str, str]) -> dict[str, Any]:
    facts: dict[str, Any] = dict(server_clock="UNVERIFIED", signature="NOT_VERIFIED")
    for key in ("date", "expires"):
        if key in headers:
            d = parsedate_to_datetime(headers[key])
            require(d is not None and d.tzinfo is not None, "HTTP_TIME_VALUE")
            facts[key + "_utc_ns"] = _epoch(int(d.timestamp()))
    if "age" in headers:
        value = headers["age"]
        require(
            value.isascii() and value.isdigit() and len(value) <= 10 and int(value) <= 2**31 - 1,
            "HTTP_AGE_VALUE",
        )
        facts["age_seconds"] = int(value)
    return facts


def decision(
    observation: dict[str, Any],
    target: str,
    *,
    now: dict[str, int] | None = None,
    policy: dict[str, int] = POLICY,
) -> dict[str, Any]:
    """Evaluate before proposal AND immediately before dispatch (deadline included)."""
    from .core import encoded

    require(encoded(policy) == encoded(POLICY), "FRESHNESS_POLICY")
    declared = declared_expiry(target)
    result = dict(
        declared=declared,
        status="UNSIGNED",
        allowed=True,
        signature="NOT_VERIFIED",
        clock_accuracy="NOT_PROVEN",
        policy=dict(policy),
    )
    if not declared["signed"]:
        return result
    result.update(status="UNKNOWN", allowed=False)
    if declared["state"] != "KNOWN":
        result["reason"] = "EXPIRY_" + declared["state"]
        return result
    now = stamp() if now is None else now
    timing = observation.get("timing", {})
    before, after = timing.get("before"), timing.get("after_headers")
    if not all(valid_stamp(x) for x in (before, after, now)):
        result["reason"] = "TIMING_MISSING_OR_INVALID"
        return result
    tolerance = policy["clock_jump_tolerance_seconds"] * NS
    for left, right in ((before, after), (after, now)):
        wall = right["utc_ns"] - left["utc_ns"]
        mono = right["monotonic_ns"] - left["monotonic_ns"]
        if mono < 0 or wall < 0 or abs(wall - mono) > tolerance:
            result["reason"] = "CLOCK_JUMP_OR_BOOT_UNKNOWN"
            return result
    try:
        facts = time_facts(observation.get("headers", {}))
        result["time_facts"] = facts
        if "date_utc_ns" not in facts:
            result["reason"] = "HTTP_DATE_MISSING"
            return result
        if "age_seconds" in facts and "date_utc_ns" not in facts:
            result["reason"] = "AGE_WITHOUT_DATE"
            return result
        if "date_utc_ns" in facts:
            server = facts["date_utc_ns"] + facts.get("age_seconds", 0) * NS
            allowance = (
                policy["clock_uncertainty_seconds"] * NS + after["monotonic_ns"] - before["monotonic_ns"]
            )
            if abs(server - after["utc_ns"]) > allowance:
                result.update(reason="TIME_FIELDS_DISAGREE", status="AMBIGUOUS")
                return result
    except Exception:
        result["reason"] = "HTTP_TIME_MALFORMED"
        return result
    remaining = declared["expiry_utc_ns"] - now["utc_ns"]
    required = (
        sum(policy[k] for k in ("request_seconds", "dispatch_slack_seconds", "clock_uncertainty_seconds"))
        * NS
    )
    result.update(remaining_ns=remaining, required_ns=required)
    if remaining <= 0:
        result.update(status="DECLARED_ELAPSED", reason="DECLARED_EXPIRY_ELAPSED")
    elif remaining <= required:
        result.update(status="INSUFFICIENT", reason="DEADLINE_MARGIN")
    else:
        result.update(status="DECLARED_FRESH_WITHIN_CLIENT_BOUNDS", allowed=True)
    return result


def guard(observation: dict[str, Any], target: str, *, now: dict[str, int] | None = None) -> dict[str, Any]:
    value = decision(observation, target, now=now)
    require(value["allowed"], "FRESHNESS_" + value["status"], blocked=True)
    return value
