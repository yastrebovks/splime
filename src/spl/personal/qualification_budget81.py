"""Finite bootstrap hooks on the existing canonical Task/action ledger.

The first120s is lifecycle; two already-reserved30s actions are end-only safety.
All mappings and the monotonic origin precede reservation and GO. Reopen uses
these mappings; partial funding is NO_GO and may settle existing rows only.
"""

import time
import math
from .validation import new_id
from .sandbox_adapter12 import BackendError

TERMINAL = {"succeeded", "cancelled", "failed", "expired"}


def limits(doc):
    return dict(max_tokens=1, max_actions=6, max_active_ms=180000, wall_seconds=600)


def fund(q, doc, tid):
    h = q.get(doc["id"])["observation"]
    if "cleanup_action_ids" not in h:
        start = time.monotonic()
        q._event(
            doc["id"],
            "bootstrap81_budget_plan",
            canonical_cap_ms=180000,
            lifecycle_cap_ms=120000,
            payload_cap_ms=doc["limits"]["max_active_ms"],
            cleanup_action_ids=[new_id(), new_id()],
            lifecycle_started_mono=start,
            lifecycle_deadline_mono=start + 120,
            cleanup_deadline_mono=start + 180,
        )
    h = q.get(doc["id"])["observation"]
    q.store.reserve_action(tid, doc["batch_action"], tokens=0, active_ms=120000)
    for key in h["cleanup_action_ids"]:
        q.store.reserve_action(tid, key, tokens=0, active_ms=30000)
    q._event(doc["id"], "bootstrap81_budget_funded", bootstrap81_funded=True)


def check(q, doc, *, cleanup=False):
    recovery = getattr(q, "_parent_recovery81", None)
    if recovery is not None:
        if not cleanup:
            raise BackendError("bootstrap81_existing_handle_no_GO")
        return recovery.check(doc)
    h = q.get(doc["id"])["observation"]
    tid = h["task_id"]
    with q.store.transaction() as c:
        t = q.store._task_row(c, tid)
        rows = {r["action_key"]: r for r in c.execute("SELECT * FROM action_ledger WHERE task_id=?", (tid,))}
        keys = [doc["batch_action"], *h.get("cleanup_action_ids", [])]
        if (
            t["state"] in TERMINAL
            or not h.get("bootstrap81_funded")
            or len(keys) != 3
            or any(k not in rows for k in keys)
        ):
            raise BackendError("bootstrap81_Task_unfunded_or_terminal")
        if not cleanup:
            q.store._start_guards(c, t)
        deadline = h["cleanup_deadline_mono" if cleanup else "lifecycle_deadline_mono"]
        if time.monotonic() >= deadline:
            raise BackendError("bootstrap81_finite_budget_exhausted", unknown=True)
    if cleanup and "cleanup_started_mono" not in h:
        q._event(doc["id"], "bootstrap81_cleanup_budget_entered", cleanup_started_mono=time.monotonic())
    return tid


def settle(q, doc, terminal):
    recovery = getattr(q, "_parent_recovery81", None)
    if recovery is not None:
        return recovery.settle(doc, terminal)
    q._admission_settle(doc)
    h = q.get(doc["id"])["observation"]
    tid = h["task_id"] or (doc["execution85"]["task_id"] if doc.get("execution85") else None)
    if not tid:
        return
    start = h.get("lifecycle_started_mono")
    elapsed = 0 if start is None else max(0, math.ceil((time.monotonic() - start) * 1000))
    if elapsed > 180000:
        raise BackendError("bootstrap81_lifecycle_overrun", unknown=True)
    with q.store.transaction() as c:
        existing = {r["action_key"]: dict(r) for r in c.execute("SELECT * FROM action_ledger WHERE task_id=?", (tid,))}
    # Unknown effect/time remains conservative at the funded cap. Positive end
    # only allows retirement, never erases the original first-error evidence.
    unknown = bool(h.get("first_error", {}).get("unknown")) if h.get("first_error") else False
    charges = [
        120000 if unknown else min(120000, elapsed),
        min(30000, max(0, elapsed - 120000)),
        min(30000, max(0, elapsed - 150000)),
    ]
    for key, ms in zip([doc["batch_action"], *h.get("cleanup_action_ids", [])], charges):
        row = existing.get(key)
        if row is None:
            continue  # partial reservation before any possible GO
        if row["state"] != "charged":
            q.store.settle_action(tid, key, tokens=0, active_ms=ms if h.get("bootstrap81_funded") else 0)
    t = q.store.task(tid)
    if terminal == "cancelled" and t["state"] not in TERMINAL | {"cancel_requested"}:
        t = q.store.request_cancel(tid, expected_revision=t["revision"])
    if t["state"] == "cancel_requested":
        terminal = "cancelled"
    if t["state"] not in TERMINAL:
        reconcile = getattr(q, "_reconcile_terminal85", None)
        if (t["state"] == "needs_review" or t["effect_hold_refs"]) and reconcile is not None:
            reconcile(doc, terminal)
        else:
            q.store.transition(
                tid,
                expected_revision=t["revision"],
                state=terminal,
                reason="fixed_backend_qualification81_" + terminal,
                proof=dict(
                    kind="validated_result" if terminal == "succeeded" else "proven_ended", digest=doc["digest"]
                ),
            )


def terminal_projection83(q, doc, terminal):
    """Read-only paid-terminal check, called only after exact committed Host END.

    Never funds work, extends a deadline, changes a receipt or charges a row.
    The stored aggregate must equal its full canonical ledger, including the
    zero-cost admission action. Missing/unknown/unpaid rows are contradictions.
    """
    from .database import decode

    h = q.get(doc["id"])["observation"]
    tid = h.get("task_id")
    keys = [doc["task_key"], doc["batch_action"], *h.get("cleanup_action_ids", [])]
    with q.store.transaction() as c:
        t = q.store._task_row(c, tid)
        rows = [dict(r) for r in c.execute("SELECT * FROM action_ledger WHERE task_id=?", (tid,))]
        if (
            terminal not in {"cancelled", "failed", "succeeded"}
            or t["state"] != terminal
            or not h.get("bootstrap81_funded")
            or len(keys) != 4
            or len(set(keys)) != 4
            or {r["action_key"] for r in rows} != set(keys)
        ):
            raise BackendError("terminal_projection83_incomplete", unknown=True)
        if any(
            r["state"] != "charged"
            or type(r["actual_tokens"]) is not int
            or r["actual_tokens"] != 0
            or type(r["actual_ms"]) is not int
            or not 0 <= r["actual_ms"] <= r["active_ms"]
            for r in rows
        ):
            raise BackendError("terminal_projection83_unpaid", unknown=True)
        saved = decode(t["budget"])
        if saved.get("reserved_actions") != 0 or q.store._ledger_projection(c, tid, dict(saved)) != saved:
            raise BackendError("terminal_projection83_ledger_mismatch", unknown=True)
        if q.store._holds(c, tid):
            raise BackendError("terminal_projection83_unresolved_hold", unknown=True)
