"""Map finite preparation operations onto the existing canonical Task ledger.

Host events are recovery bindings, not another budget/allocator. Canonical UUIDv7
reservation/settlement APIs remain the only accounting writers.
"""

import math
import time
from .validation import new_id, digest
from .sandbox_adapter12 import BackendError
from .errors import PersonalError, ErrorCode

SAFETY = 4


def enabled(d):
    from .preparation_bridge73 import TaskPreparationRights

    return isinstance(d.backend.rights, TaskPreparationRights)


def _rows(d, c):
    return {r["step"]: r for r in d._rows(c) if r["step"].startswith("action74:")}


def _save(d, c, key, state, body):
    d._append(c, d._rows(c), "action74:" + key, state, body)
    c.commit()
    c.execute("BEGIN IMMEDIATE")


def _reserve(d, c, key, purpose, *, cleanup_extra=False):
    rows = _rows(d, c)
    prior = rows.get("action74:" + key)
    if prior:
        body = prior["receipt"]
        if body["purpose"] != purpose:
            raise BackendError("preparation_action_binding_changed")
    else:
        body = dict(
            action_id=new_id(),
            task_id=d.backend.rights.task_id,
            host_key=key,
            purpose=purpose,
            cap_ms=d.plan["command_cap_ms"],
        )
        _save(d, c, key, "mapped", body)
    if prior is None or prior["state"] == "mapped":
        if cleanup_extra:
            from .preparation_allowance80 import reserve

            reserve(d, body["action_id"], key, purpose, body["cap_ms"])
        else:
            d.backend.rights.reserve(body["action_id"], body["cap_ms"])
        _save(d, c, key, "reserved", body)
    return body


def begin(d, key, purpose, *, control=False):
    if not enabled(d):
        return
    rights = d.backend.rights
    with d.host.transaction() as c:
        d.backend.authorize(d, cleanup=control, rows=d._rows(c))
        d.backend._parents(d, c, pending=control)
        rows = _rows(d, c)
        if not any(r["receipt"].get("purpose") == "safety" for r in rows.values()):
            rights.check(d.plan)
        # The same four fixed UUID reservations survive every reopen. A partial
        # pre-funding refusal has no effect and can be retired through cleanup.
        for i in range(SAFETY):
            slot = "safety:" + str(i)
            _reserve(d, c, slot, "safety")
        from .preparation_control73 import RECOVERY_STEPS

        use_safety = control and purpose in {"stop_VM", "close_forward", *RECOVERY_STEPS}
        if control and not use_safety:
            try:
                rights.check(d.plan)
            except (PersonalError, BackendError):
                use_safety = True
        if use_safety:
            rows = _rows(d, c)
            prior = rows.get("action74:" + key)
            if prior:
                return
            candidates = [r for r in rows.values() if r["receipt"]["purpose"] == "safety" and r["state"] == "reserved"]
            if not candidates:
                _reserve(d, c, key, purpose, cleanup_extra=True)
                return
            slot = candidates[0]
            body = {**slot["receipt"], "host_key": key, "purpose": purpose, "safety_slot": slot["receipt"]["host_key"]}
            # Both Host bindings are one commit. A crash must never consume a
            # safety slot without leaving its operation mapping recoverable.
            d._append(
                c,
                d._rows(c),
                "action74:" + slot["receipt"]["host_key"],
                "claimed",
                {**slot["receipt"], "operation": key},
            )
            d._append(c, d._rows(c), "action74:" + key, "reserved", body)
            c.commit()
            c.execute("BEGIN IMMEDIATE")
        else:
            _reserve(d, c, key, purpose)
            if d.plan["generation"] in {
                "prep82a",
                "prep82b",
                "prep82c",
                "prep83a",
                "prep83b",
                "prep85a",
                "prep85b",
                "prep85c",
            }:
                require_safety82(d, c)


def require_safety82(d, c):
    rows = _rows(d, c)
    ids = []
    for i in range(SAFETY):
        row = rows.get("action74:safety:" + str(i))
        b = (row or {}).get("receipt", {})
        if (
            row is None
            or row["state"] != "reserved"
            or b.get("purpose") != "safety"
            or b.get("host_key") != "safety:" + str(i)
            or b.get("task_id") != d.backend.rights.task_id
            or b.get("cap_ms") != 60000
        ):
            raise BackendError("preparation82_safety_reserve_missing")
        ids.append(b["action_id"])
    if len(set(ids)) != 4:
        raise BackendError("preparation82_safety_reserve_duplicate")
    with d.backend.rights.store.transaction() as tc:
        for key in ids:
            r = tc.execute(
                "SELECT * FROM action_ledger WHERE task_id=?AND action_key=?", (d.backend.rights.task_id, key)
            ).fetchone()
            if r is None or r["state"] != "reserved" or r["tokens"] != 0 or r["active_ms"] != 60000:
                raise BackendError("preparation82_safety_canonical_mismatch")
    return ids


def check_safety82(d):
    # The adapter can run inside the existing Host start fence. A read-only
    # snapshot avoids recursively flocking gate.lock; final GO holds that gate.
    # It grants nothing and always checks current authority and exact UUID rows.
    import sqlite3

    c = sqlite3.connect((d.host.root / "host.sqlite3").as_uri() + "?mode=ro", uri=True, isolation_level=None)
    c.row_factory = sqlite3.Row
    primary = None
    try:
        c.execute("BEGIN")
        d.host._current(c)
        return require_safety82(d, c)
    except BaseException as exc:
        primary = exc
        raise
    finally:
        errors = []
        for label, action in [("rollback", c.rollback), ("close", c.close)]:
            try:
                action()
            except BaseException as exc:
                errors.append(dict(phase="safety82_" + label, error=type(exc).__name__, message=str(exc)))
        if errors:
            if primary is not None:
                primary.cleanup_diagnostics = list(getattr(primary, "cleanup_diagnostics", ())) + errors
            else:
                error = BackendError("preparation82_safety_read_close", unknown=True)
                error.diagnostics = tuple(errors)
                raise error


def attempted(d, key):
    if not enabled(d):
        return
    with d.host.transaction() as c:
        row = _rows(d, c).get("action74:" + key)
        if row is None:
            raise BackendError("preparation_action_missing")
        if row["state"] not in {"reserved", "attempted"}:
            raise BackendError("preparation_action_already_attempted")
        _save(d, c, key, "attempted", row["receipt"])


def settle(d, key, *, classification, elapsed_ms=0, total_elapsed_ms=None, diagnostics=()):
    if not enabled(d):
        return
    with d.host.transaction() as c:
        row = _rows(d, c).get("action74:" + key)
        if row is None:
            return  # admission rejected before any reservation
        body = row["receipt"]
        old = row["state"]
        if old == "charged":
            return
        # Preserve observed time separately from canonical bounded projection.
        # An exceeded reservation is UNKNOWN, never clipped successful work.
        elapsed = max(0, elapsed_ms)
        overrun = elapsed > body["cap_ms"]
        observed = body.get("elapsed_ms", elapsed) if old in {"unknown", "terminal_frozen"} else elapsed
        saved_diagnostics = list(body.get("diagnostics", ()))
        saved_diagnostics.extend(x for x in diagnostics if x not in saved_diagnostics)
        body = {
            **body,
            "elapsed_ms": observed,
            "total_elapsed_ms": body.get("total_elapsed_ms", elapsed if total_elapsed_ms is None else total_elapsed_ms)
            if old in {"unknown", "terminal_frozen"}
            else elapsed
            if total_elapsed_ms is None
            else total_elapsed_ms,
            "overrun": body.get("overrun", False) or overrun,
            "diagnostics": saved_diagnostics,
        }
        if classification == "success" and overrun:
            classification = "unknown"
        store = d.backend.rights.store
        with store.transaction() as task_conn:
            existing = task_conn.execute(
                "SELECT * FROM action_ledger WHERE task_id=? AND action_key=?", (body["task_id"], body["action_id"])
            ).fetchone()
        if existing is None:
            _save(d, c, key, "charged", {**body, "classification": "not_reserved_no_go", "active_ms": 0})
            return
        if existing["state"] == "charged":
            saved = {**body, "classification": "canonical_charge_readback", "active_ms": existing["actual_ms"]}
            _save(d, c, key, "charged", saved)
            if "safety_slot" in body:
                slot = body["safety_slot"]
                previous = _rows(d, c)["action74:" + slot]
                _save(
                    d,
                    c,
                    slot,
                    "charged",
                    {
                        **previous["receipt"],
                        "classification": "canonical_charge_readback",
                        "active_ms": existing["actual_ms"],
                    },
                )
            return
        actual = None if classification == "unknown" else 0 if classification == "no_go" else math.ceil(elapsed)
        try:
            d.backend.rights.store.settle_action(
                body["task_id"], body["action_id"], tokens=None if actual is None else 0, active_ms=actual
            )
        except PersonalError as exc:
            # Terminal totals cannot be rewritten; retain bounded canonical charge
            # and exact late outcome evidence, never invent a released reservation.
            if exc.code != ErrorCode.REVISION_CONFLICT:
                raise
            _save(d, c, key, "terminal_frozen", {**body, "classification": classification, "late_evidence_only": True})
            return
        state = "unknown" if actual is None else "charged"
        _save(d, c, key, state, {**body, "classification": classification, "active_ms": actual})
        if "safety_slot" in body:
            slot = body["safety_slot"]
            prior = _rows(d, c)["action74:" + slot]
            _save(d, c, slot, state, {**prior["receipt"], "classification": classification, "active_ms": actual})


def recover(d):
    if not enabled(d):
        return
    d.backend.authorize(d, cleanup=True)
    with d.host.transaction() as c:
        rows = list(_rows(d, c).values())
    for row in rows:
        b = row["receipt"]
        if b["purpose"] == "safety":
            # Also recover a partial journal from an older writer: no operation
            # mapping means attempted() could not have admitted a physical GO.
            if row["state"] == "claimed" and "action74:" + b.get("operation", "") not in {r["step"] for r in rows}:
                settle(d, b["host_key"], classification="no_go")
            continue
        if row["state"] in {"mapped", "reserved"}:
            # Mandatory attempted write precedes every runner/IO effect. This
            # durable pre-attempt state proves no GO, unlike missing ACK/owner.
            d.backend._event(
                d,
                "command:" + b["host_key"],
                "not_started",
                dict(
                    step=b["purpose"],
                    permission_sent=False,
                    boundary="recovered_before_attempt",
                    operation_key=b["host_key"],
                ),
            )
            settle(d, b["host_key"], classification="no_go")
        elif row["state"] == "attempted":
            settle(d, b["host_key"], classification="unknown")


def reconcile(d, purpose=None, *, finished=False):
    if not enabled(d):
        return
    with d.host.transaction() as c:
        rows = list(_rows(d, c).values())
    for row in rows:
        b = row["receipt"]
        if b["purpose"] == "safety":
            if finished and row["state"] == "reserved":
                settle(d, b["host_key"], classification="no_go")
            continue
        if purpose is None or b["purpose"] == purpose:
            if row["state"] in {"unknown", "attempted"}:
                settle(d, b["host_key"], classification="observed_conservative", elapsed_ms=b["cap_ms"])
            elif finished and row["state"] in {"reserved", "mapped"}:
                settle(d, b["host_key"], classification="no_go")
    if finished:
        store = d.backend.rights.store
        tid = d.backend.rights.task_id
        with store.transaction() as c:
            admission = [
                r[0]
                for r in c.execute(
                    "SELECT action_key FROM outbox WHERE task_id=? AND json_extract(payload,'$.kind')='admission_plan'",
                    (tid,),
                )
            ]
        for key in admission:
            try:
                store.settle_action(tid, key, tokens=0, active_ms=0)
            except PersonalError as exc:
                if exc.code != ErrorCode.REVISION_CONFLICT:
                    raise
