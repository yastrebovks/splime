"""Explicit versioned admission profile in the single HostAuthority, never fallback."""

from __future__ import annotations
import json
from typing import Any
from spl.personal.validation import canonical, digest, integer, new_id, text_bytes, validate
from spl.personal.errors import ErrorCode, PersonalError

MODES = {"strict_host_total", "native_admission_monitoring"}


def migrate(c: Any) -> None:
    c.execute(
        "CREATE TABLE execution_modes(revision INTEGER PRIMARY KEY,operation_id TEXT UNIQUE NOT NULL,digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))"
    )
    for verb in ("UPDATE", "DELETE"):
        c.execute(
            f"CREATE TRIGGER immutable_execution_mode_{verb} BEFORE {verb} ON execution_modes BEGIN SELECT RAISE(ABORT,'immutable execution profile'); END"
        )


def current(host: Any, c: Any = None) -> dict:
    if c is None:
        with host.transaction() as tx:
            return current(host, tx)
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_modes'").fetchone() is None:
        row = None
    else:
        row = c.execute("SELECT body FROM execution_modes ORDER BY revision DESC LIMIT 1").fetchone()
    if row is None:
        return dict(
            schema_version=1,
            mode="strict_host_total",
            revision=0,
            authority_id=host.authority_id,
            decision_ref=None,
            decision_digest=None,
            guarantee="strict_unavailable",
            selected=False,
        )
    p = json.loads(row[0])
    expected = {
        "schema_version",
        "mode",
        "revision",
        "authority_id",
        "decision_ref",
        "decision_digest",
        "guarantee",
        "selected",
    }
    if (
        set(p) != expected
        or p["schema_version"] != 1
        or p["mode"] not in MODES
        or type(p["revision"]) != int
        or p["revision"] < 1
        or p["authority_id"] != host.authority_id
        or p["selected"] is not True
        or p["decision_digest"] != digest({k: v for k, v in p.items() if k != "decision_digest"})
    ):
        raise PersonalError(ErrorCode.ENFORCEMENT_UNAVAILABLE)
    return p


def select(host: Any, body: dict) -> dict:
    if (
        not isinstance(body, dict)
        or set(body) != {"schema_version", "operation_id", "expected_revision", "mode", "decision_ref"}
        or body["schema_version"] != 1
        or body["mode"] not in MODES
    ):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    integer(body["expected_revision"])
    validate("personal_id", body["operation_id"])
    text_bytes(body["decision_ref"], 160, nonempty=True)
    hashed = digest(body)
    from .resource_boundary import effect_fence

    with effect_fence(host), host.transaction() as c:
        row = c.execute(
            "SELECT digest,body FROM execution_modes WHERE operation_id=?", (body["operation_id"],)
        ).fetchone()
        if row:
            if row[0] != hashed:
                raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            return json.loads(row[1])
        prior = current(host, c)
        if prior["revision"] != body["expected_revision"]:
            raise PersonalError(ErrorCode.REVISION_CONFLICT)
        life = c.execute("SELECT * FROM lifecycle WHERE id=1").fetchone()
        if (
            life["enabled"]
            or c.execute(
                "SELECT 1 FROM allocations WHERE state IN('reserved','preparing','starting','active','draining','quarantined') OR uncertainty IS NOT NULL LIMIT 1"
            ).fetchone()
        ):
            raise PersonalError(ErrorCode.HOLD_ACTIVE)
        if c.execute("SELECT 1 FROM file_io WHERE state!='ended' LIMIT 1").fetchone():
            raise PersonalError(ErrorCode.HOLD_ACTIVE)
        s = c.execute("SELECT body FROM resource_state WHERE id=1").fetchone()
        if s and json.loads(s[0])["pending"]:
            raise PersonalError(ErrorCode.HOLD_ACTIVE)
        p = dict(
            schema_version=1,
            mode=body["mode"],
            revision=prior["revision"] + 1,
            authority_id=host.authority_id,
            decision_ref=body["decision_ref"],
            guarantee="admission_monitoring_no_os_hard_caps"
            if body["mode"] == "native_admission_monitoring"
            else "strict_unavailable",
            selected=True,
        )
        p["decision_digest"] = digest(p)
        c.execute(
            "INSERT INTO execution_modes VALUES(?,?,?,?)", (p["revision"], body["operation_id"], hashed, json.dumps(p))
        )
        return p


def matches(host: Any, pin: Any) -> None:
    if not isinstance(pin, dict) or pin != host.execution_profile():
        raise PersonalError(ErrorCode.PIN_MISSING)
