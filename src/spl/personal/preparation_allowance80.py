"""Owner-only preparation cleanup rights on the existing canonical ledger.

Internal PreparationSession API, deliberately absent from HTTP/argv APIs.
operations stores immutable authorizations/mappings, never another budget.
"""

import json
import re
from .validation import digest, new_id, validate
from .database import encode, decode
from .domain import TERMINAL
from .sandbox_adapter12 import BackendError

PURPOSES = frozenset(
    {
        "checkpoint_current_session80",
        "recover_current_session80",
        "cleanup_storage80",
        "recover_forward_owner",
        "recover_forward_end",
        "close_forward",
        "stop_VM",
        "recovery_VM",
        "probe_engine",
        "observe_VM",
        "observe_SSH_port",
        "observe_stage_guest",
        "observe_prepare_guest",
        "observe_start_engine",
        "observe_materialize_image",
        "observe_qualification81",
    }
)
AUTH = "preparation80_cleanup_authorize"
MAP = "preparation80_cleanup_reserve"
REVOKE = "preparation80_cleanup_revoke"
PURPOSES = PURPOSES | {"observe_qualification_end81"}
HISTORICAL = frozenset(
    {
        "checkpoint_current_session80",
        "recover_current_session80",
        "cleanup_storage80",
        "close_forward",
        "recover_forward_end",
    }
)


def fail(code):
    raise BackendError("preparation80_" + code)


def _get(store, c, kind, key):
    row = c.execute(
        "SELECT snapshot FROM operations WHERE caller=?AND operation=?AND key=?", (store.owner_id, kind, key)
    ).fetchone()
    return decode(row[0]) if row else None


def _put(store, c, kind, key, body, task):
    commit = new_id()
    hashed = digest(body)
    c.execute(
        "INSERT INTO operations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            store.owner_id,
            kind,
            key,
            hashed,
            "accepted",
            1,
            "known",
            encode(body),
            None,
            None,
            "owner_cleanup_only",
            commit,
            task,
        ),
    )
    c.execute(
        "INSERT INTO operation_events VALUES(?,?,?,?,?,?,?)",
        (store.owner_id, kind, key, 1, "accepted", commit, "owner_cleanup_only"),
    )


def _grant(s, c, grant_id):
    row = c.execute("SELECT body FROM grants WHERE id=?", (grant_id,)).fetchone()
    if not row:
        fail("cleanup_grant_missing")
    grant = decode(row[0])
    if grant["revoked"]:
        fail("cleanup_grant_revoked")
    if grant["parent_authorization_ref"] is not None:
        s._authorization(c, grant["parent_authorization_ref"])
    return grant


def authorize(d, run_ref, *, max_extra, kind):
    if not isinstance(run_ref, str) or not re.fullmatch("[a-f0-9]{64}", run_ref):
        fail("cleanup_run_ref")
    if (
        kind not in {"historical_recovery", "new_preparation"}
        or type(max_extra) is not int
        or not 1 <= max_extra <= (12 if kind == "historical_recovery" else 4)
    ):
        fail("cleanup_allowance_cap")
    rights = d.backend.rights
    rights.check(d.plan, cleanup=True)
    s = rights.store
    with d.host.transaction() as hc:
        d.backend._parents(d, hc, pending=True)
        legacy_plan = (
            d.plan["artifacts"]["sdk.whl"]["sha256"]
            == "bd1f308904bdf0feceee7df11237de787397a29f58fc21b3fab1aeb82c88cdab"
        )
        if legacy_plan and kind != "historical_recovery":
            fail("cleanup_historical_class_required")
        if kind == "historical_recovery":
            # This is the specifically recognized legacy repair class, not a caller's
            # way to turn a new preparation's4 allowance into12. New plans have a new
            # guest wheel and typed pre-GO creator events. Neither fact is caller JSON.
            rows = d._rows(hc)
            legacy = (
                d.plan["artifacts"]["sdk.whl"]["sha256"]
                == "bd1f308904bdf0feceee7df11237de787397a29f58fc21b3fab1aeb82c88cdab"
            )
            refusal = any(
                r["step"].startswith("command_result:")
                and (r.get("receipt") or {}).get("step") == "checkpoint_os_session"
                and ((r.get("receipt") or {}).get("primary") or {}).get("code")
                == "preparation79_historical_boot_not_current_no_predecessor_chain"
                for r in rows
            )
            if not legacy or not refusal or any(r["step"].startswith("launch_creator80:") for r in rows):
                fail("cleanup_historical_class_unproven")
        with s.transaction() as c:
            task = s._task_row(c, rights.task_id)
            grant = _grant(s, c, rights.grant_id)
            body = dict(
                schema_version=1,
                task_id=rights.task_id,
                grant_id=rights.grant_id,
                plan_digest=d.identity["plan_digest"],
                authority_id=d.host.authority_id,
                installation_id=s.installation_id,
                owner_id=s.owner_id,
                generation=d.plan["generation"],
                run_ref=run_ref,
                max_extra=max_extra,
                kind=kind,
                cap_ms=60000,
                tokens=0,
                original_snapshot_sha256=digest(decode(task["snapshot"])),
                original_grant_sha256=digest(grant),
            )
            old = _get(s, c, AUTH, rights.task_id)
            if old:
                if old != body:
                    fail("cleanup_authorization_conflict")
                _checked(d, c)
                return old
            if task["state"] in TERMINAL:
                fail("cleanup_task_terminal")
            if d.plan["command_cap_ms"] != 60000:
                fail("cleanup_command_cap")
            _put(s, c, AUTH, rights.task_id, body, rights.task_id)
            s._hit("cleanup80_authorization_before_commit")
            return body


def _checked(d, c):
    rights = d.backend.rights
    s = rights.store
    auth = _get(s, c, AUTH, rights.task_id)
    if not auth:
        fail("cleanup_authorization_missing")
    t = s._task_row(c, rights.task_id)
    grant = _grant(s, c, rights.grant_id)
    if t["state"] in TERMINAL or _get(s, c, REVOKE, rights.task_id):
        fail("cleanup_authorization_retired")
    if (
        auth["task_id"] != rights.task_id
        or auth["grant_id"] != rights.grant_id
        or auth["plan_digest"] != d.identity["plan_digest"]
        or auth["authority_id"] != d.host.authority_id
        or auth["installation_id"] != s.installation_id
        or auth["owner_id"] != s.owner_id
        or auth["original_snapshot_sha256"] != digest(decode(t["snapshot"]))
        or auth["original_grant_sha256"] != digest(grant)
    ):
        fail("cleanup_authorization_foreign")
    return auth, t


def check(d, purpose):
    if purpose not in PURPOSES:
        fail("cleanup_purpose_denied")
    s = d.backend.rights.store
    with s.transaction() as c:
        auth = _checked(d, c)[0]
        if auth["kind"] == "historical_recovery" and purpose not in HISTORICAL:
            fail("cleanup_purpose_denied")
        return auth


def check_if_authorized(d, purpose):
    s = d.backend.rights.store
    with s.transaction() as c:
        present = _get(s, c, AUTH, d.backend.rights.task_id) is not None
    if present:
        return check(d, purpose)
    return None


def reserve(d, action_id, host_key, purpose, active_ms):
    if purpose not in PURPOSES or active_ms != 60000:
        fail("cleanup_purpose_denied")
    validate("personal_id", action_id)
    s = d.backend.rights.store
    tid = d.backend.rights.task_id
    with s.transaction() as c:
        auth, task = _checked(d, c)
        if auth["kind"] == "historical_recovery" and purpose not in HISTORICAL:
            fail("cleanup_purpose_denied")
        body = dict(
            authorization=digest(auth),
            task_id=tid,
            action_id=action_id,
            host_key=host_key,
            purpose=purpose,
            cap_ms=active_ms,
        )
        previous = _get(s, c, MAP, action_id)
        if previous:
            if previous != body:
                fail("cleanup_mapping_conflict")
            return body
        mappings = [
            decode(r[0])
            for r in c.execute(
                "SELECT snapshot FROM operations WHERE caller=?AND operation=?AND task_id=?", (s.owner_id, MAP, tid)
            )
        ]
        if len(mappings) >= auth["max_extra"]:
            fail("cleanup_allowance_exhausted")
        if any(m["host_key"] == host_key for m in mappings):
            fail("cleanup_host_key_conflict")
        if c.execute("SELECT 1 FROM action_ledger WHERE task_id=?AND action_key=?", (tid, action_id)).fetchone():
            fail("cleanup_action_already_exists")
        # No workload start/deadline check is bypassed: this finite internal method
        # cannot reserve arbitrary purpose/tokens/cap or alter immutable Task fields.
        c.execute("INSERT INTO action_ledger VALUES(?,?,0,?,'reserved',NULL,NULL)", (tid, action_id, active_ms))
        budget = s._ledger_projection(c, tid, decode(task["budget"]))
        _put(s, c, MAP, action_id, body, tid)
        s._change(
            c,
            task,
            "preparation80_cleanup_reserved",
            dict(action_key=action_id, purpose=purpose, authorization=digest(auth)),
            budget=encode(budget),
        )
        s._hit("cleanup80_reserve_before_commit")
        return body


def retire(d, reason):
    s = d.backend.rights.store
    tid = d.backend.rights.task_id
    with d.host.transaction() as hc:
        with s.transaction() as c:
            auth = _get(s, c, AUTH, tid)
            if not auth:
                return None
            body = dict(authorization=digest(auth), task_id=tid, reason=reason)
            previous = _get(s, c, REVOKE, tid)
            if previous:
                return previous
            _put(s, c, REVOKE, tid, body, tid)
            return body
