"""Serial software profile projected by the existing Host SQLite writer.

No allocator, catalog or OS enforcer lives here. All mutations use HostAccess's
transaction, and all physical usage uses its existing witness-aware _totals.
"""

from __future__ import annotations
import json
import time
from contextvars import ContextVar
from contextlib import contextmanager
from typing import Any
from spl.personal.errors import ErrorCode, PersonalError

LIVE = "('reserved','preparing','starting','active','quarantined','draining')"
PROFILE = dict(
    schema_version=1,
    profile="serial-software11",
    computing_tasks=1,
    inference_requests=1,
    resident_models=1,
    parallel_qualified=False,
    expanded_concurrency="disabled",
    evidence_kind="SOFTWARE_ONLY",
    queue_bound=32,
    scope_quota=16,
    priority_range=[0, 2],
    aging_seconds=5,
    max_bypass=2,
    max_wait_seconds=30,
)


# A trusted in-process turn capability, never an API/consumer supplied task ID.
# copy_context carries it into the existing inference worker (not a new queue).
_TURN = ContextVar("host_task_turn11", default=None)


def _parent(host, conn, proof):
    from .host_resources import controller_identity, controller_session_identity

    if not proof or proof["root"] != str(host.root) or proof["epoch"] != host.epoch:
        return None
    row = conn.execute("SELECT * FROM allocations WHERE key=?", (proof["key"],)).fetchone()
    current = controller_identity()
    if row is None:
        return None
    owner = json.loads(row["controller"])
    session = controller_session_identity(owner)
    current_session = controller_session_identity(current)
    # New witnesses bind to the stable OS session. Legacy witnesses retain
    # their exact boot check; a malformed typed witness never falls back.
    same_session = (
        session is not None
        and current_session is not None
        and (session == current_session if "os_session" in owner else owner["boot"] == current["boot"])
    )
    if (
        row["state"] != "reserved"
        or row["epoch"] != host.epoch
        or row["scope"] != proof["scope"]
        or row["controller"] != proof["controller"]
        or not same_session
        or any(owner[k] != current[k] for k in ("pid", "start", "pgid", "command"))
    ):
        return None
    c = json.loads(row["consumer"]) or {}
    if (
        c.get("kind") != "task11"
        or c.get("task_id") != proof["task_id"]
        or row["process"]
        or row["prep"]
        or row["uncertainty"] is not None
    ):
        return None
    return row


@contextmanager
def task_turn(host, key, scope):
    with host.transaction() as conn:
        row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
        if row is None:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        c = json.loads(row["consumer"]) or {}
        proof = dict(
            root=str(host.root),
            epoch=host.epoch,
            key=key,
            scope=scope,
            task_id=c.get("task_id"),
            controller=row["controller"],
        )
        if _parent(host, conn, proof) is None:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
    token = _TURN.set(proof)
    try:
        yield
    finally:
        _TURN.reset(token)


def dependency(host, conn):
    proof = _TURN.get()
    if proof is None:
        return None
    if _parent(host, conn, proof) is None:
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    return dict(proof)


def dependency_valid(host, conn, meta):
    proof = meta.get("dependency11")
    return bool(proof and _TURN.get() == proof and _parent(host, conn, proof) is not None)


def predecessor_blocks_parent(host, conn, meta, older, head_reason):
    # Only skip a Task head held by THIS live compute turn. No blanket model
    # bypass; unrelated feasible heads and all capacity/unknown fences remain.
    old = decode(older)
    if (
        meta["role"] == "task"
        and (
            meta.get("trial11") is not None
            and old.get("trial11") == meta["trial11"]
            or meta.get("parallel11") is not None
            and old.get("parallel11") == meta["parallel11"]
        )
        and old["role"] == "tool"
        and meta.get("task_id")
        and (meta.get("scope"), meta["task_id"]) == (older["scope"], old.get("task_id"))
        and older["no_start_proven"]
        and older["prep"] is None
        and older["process"] is None
        and older["uncertainty"] is None
    ):
        # This synchronous compute turn exists solely to advance its older
        # funded tool intent. It skips no unrelated waiter and grants no GO.
        from .qualification11 import applicable, same_controller
        from .host_resources import controller_identity

        if applicable(host, conn, meta) and same_controller(json.loads(older["controller"]), controller_identity()):
            return True
    return head_reason == "serial_task_busy" and old["role"] == "task" and dependency_valid(host, conn, meta)


def finish_wait(conn, key, ended_at):
    row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
    if row is not None and row["admission11"]:
        meta = decode(row)
        if meta.get("ended_at") is None:
            meta["ended_at"] = ended_at
            conn.execute("UPDATE allocations SET admission11=? WHERE key=?", (json.dumps(meta), key))


def expire_waits(conn, exclude=None):
    for row in conn.execute(
        "SELECT key,wait_deadline FROM allocations WHERE state='queued' AND wait_deadline<?", (time.time(),)
    ).fetchall():
        if row["key"] == exclude:
            continue
        finish_wait(conn, row["key"], row["wait_deadline"])
        conn.execute("UPDATE allocations SET state='expired',reason='resource_wait_expired' WHERE key=?", (row["key"],))


def metadata(consumer: dict | None, scheduling: dict | None, wait: int) -> dict:
    consumer = consumer or {}
    s = dict(scheduling or {})
    if set(s) - {"priority", "model", "role"}:
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    role = s.get("role") or {"model07": "residency", "inference07": "request", "task11": "task"}.get(
        consumer.get("kind"), "tool"
    )
    if role not in ("residency", "request", "task", "tool"):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    priority = s.get("priority", 1)
    if type(priority) is not int or not 0 <= priority <= 2:
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    model = s.get("model")
    if model is not None and (
        not isinstance(model, dict)
        or set(model) != {"profile_id", "profile_revision", "technical_digest"}
        or not isinstance(model["profile_id"], str)
        or type(model["profile_revision"]) is not int
        or model["profile_revision"] < 1
        or not isinstance(model["technical_digest"], str)
        or len(model["technical_digest"]) != 64
    ):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    return dict(
        version=1,
        role=role,
        task_id=consumer.get("task_id"),
        priority=priority,
        model=model,
        created_at=time.time(),
        admitted_at=None,
        deadline=time.time() + wait,
        ended_at=None,
    )


def decode(row: Any) -> dict:
    raw = row["admission11"] if "admission11" in row.keys() else None
    resource_class = json.loads(row["demand"])["resource_class"]
    runtime_role = {"model_residency": "residency", "loading": "residency", "request_scratch": "request"}.get(
        resource_class
    )
    if raw:
        value = json.loads(raw)
        value.setdefault("scope", row["scope"])
        if runtime_role:
            value["role"] = runtime_role
        return value
    # Existing immutable demand/consumer facts remain authoritative. This is a
    # read projection only, not a migration rewriting old payloads or receipts.
    consumer = json.loads(row["consumer"]) or {}
    return dict(
        scope=row["scope"],
        task_id=consumer.get("task_id"),
        role=runtime_role
        or {"model07": "residency", "inference07": "request", "task11": "task"}.get(consumer.get("kind"), "tool"),
        model=None,
        priority=1,
        created_at=row["wait_deadline"] - 30,
        deadline=row["wait_deadline"],
        admitted_at=None,
        ended_at=None,
    )


def policy(conn) -> tuple[dict | None, str | None]:
    row = conn.execute("SELECT body FROM resource_state WHERE id=1").fetchone()
    if not row:
        return None, None
    state = json.loads(row[0])
    return state.get("effective"), "policy_drain_pending" if state.get("pending") else None


def caps(host, conn, meta) -> list[tuple[str, dict, list[str] | None]]:
    p, _ = policy(conn)
    if not p:
        return []

    def vector(v):
        return dict(
            committed_memory_bytes=v["memory_bytes"],
            cpu_millicores=v["cpu_quota_us"] * 1000 // v["cpu_period_us"],
            processes=v["pids"],
            disk_bytes=v["storage_bytes"],
        )

    # Control reserve is contained in root and unavailable to workload.
    root = vector(p["root"])
    control = vector(p["control_reserve"])
    work = vector(p["workload"])
    root = {k: max(0, root[k] - control[k]) for k in root}
    result = [("parent", root, None), ("workload", work, None)]
    model = meta.get("model")
    if model:
        found = next(
            (
                m
                for m in p["models"]
                if m["model_key"] == model["profile_id"]
                and any(
                    x["profile_revision"] == model["profile_revision"]
                    and x["technical_digest"] == model["technical_digest"]
                    for x in m["membership"]
                )
            ),
            None,
        )
        if found:
            limits = dict(p["workload"])
            for k, v in found["limits"].items():
                if isinstance(v, dict) and v["mode"] == "cap":
                    limits[k] = v["value"]
            keys = [
                r["key"]
                for r in conn.execute(f"SELECT * FROM allocations WHERE state IN {LIVE}")
                if decode(r).get("model", {}) and decode(r)["model"]["profile_id"] == model["profile_id"]
            ]
            result.append(("model", vector(limits), keys))
        elif p["models"]:
            result.append(("model_membership", {}, []))
    elif meta["role"] in ("residency", "request") and p["models"]:
        result.append(("model_membership", {}, []))
    return result


def reason(host, conn, demand, key, meta, decision) -> str | None:
    _, pending = policy(conn)
    if pending:
        return pending
    if meta.get("dependency11") and not dependency_valid(host, conn, meta):
        return "dependency_owner_unavailable"
    rows = conn.execute(f"SELECT * FROM allocations WHERE state IN {LIVE} AND key<>?", (key,)).fetchall()
    role = meta["role"]
    from .qualification11 import applicable

    trial = applicable(host, conn, meta, key)
    if (meta.get("trial11") or meta.get("parallel11")) and not trial:
        return "exact_trial_owner_unavailable"
    if trial:
        relevant = [
            decode(r)
            for r in rows
            if json.loads(r["demand"])["resource_class"] != "retained_storage"
            and decode(r)["role"] in {"task", "request", "residency", "tool"}
        ]
        # A trial never adopts legacy/public work into its wider concurrency.
        proof_key = "parallel11" if meta.get("parallel11") else "trial11"
        if any(m.get(proof_key) != meta[proof_key] for m in relevant):
            return "serial_" + role + "_busy"
        same = [m for m in relevant if m["role"] == role]
        if role == "residency" and (len(same) >= 2 or any(m.get("model") == meta.get("model") for m in same)):
            return "model_residency_busy"
        if role == "request" and any(m.get("model") == meta.get("model") for m in same):
            return "model_request_busy"
        if role == "task" and len(same) >= 3:
            return "computing_task_slots_busy"
        if role == "tool" and len(same) >= 1:
            return "trusted_tool_slot_busy"
    # One serial backend tuple, no implicit second copy or active eviction.
    if not trial and role in ("task", "request", "residency") and any(decode(r)["role"] == role for r in rows):
        return "serial_" + role + "_busy"
    # Canonical Task tool allocation retains compute occupancy after its
    # controller turn returns; the Task may still own a live subprocess.
    task = meta.get("task_id")
    identity = (meta.get("scope"), task)
    if (
        not trial
        and role == "task"
        and any(
            decode(r).get("task_id")
            and (r["scope"], decode(r).get("task_id")) != identity
            and decode(r)["role"] in ("tool", "task")
            for r in rows
        )
    ):
        return "serial_task_busy"
    if (
        not trial
        and role == "tool"
        and task
        and any(
            decode(r).get("task_id")
            and (r["scope"], decode(r).get("task_id")) != identity
            and decode(r)["role"] in ("tool", "task")
            for r in rows
        )
    ):
        return "serial_task_busy"
    limits11 = caps(host, conn, meta)
    if trial:
        # Management reserve stays inside the native trial parent and is never
        # made available to workload. This is admission, not OS enforcement.
        p = host._policy(conn)["limits"]
        limits11.append(
            (
                "trial_workload",
                dict(
                    committed_memory_bytes=max(0, p["memory_cap_bytes"] - (128 << 20)),
                    cpu_millicores=max(0, p["cpu_millicores"] - 100),
                    processes=max(0, p["processes"] - 2),
                ),
                None,
            )
        )
    for label, limit, keys in limits11:
        if label == "model_membership":
            return "configuration_required:model_group_membership"
        total = host._totals(conn, exclude_key=key, replacement_demand=demand, allocation_keys=keys)
        decision.setdefault("groups", []).append(dict(scope=label, limits=limit, totals=total))
        for field, cap in limit.items():
            own = {
                "committed_memory_bytes": sum(
                    demand[k] for k in ("resident_bytes", "scratch_bytes", "loading_bytes", "tool_bytes")
                ),
                "cpu_millicores": demand["cpu_millicores"],
                "processes": demand["processes"],
                "disk_bytes": demand["disk_bytes"],
            }[field]
            if own > cap:
                return "configuration_required:" + label + "_" + field
            if total[field] > cap:
                return "group_" + label + "_" + field
    limits = host._policy(conn)["limits"]
    for field, cap in [
        ("memory", limits["memory_cap_bytes"]),
        ("cpu_millicores", limits["cpu_millicores"]),
        ("processes", limits["processes"]),
    ]:
        own = (
            sum(demand[k] for k in ("resident_bytes", "scratch_bytes", "loading_bytes", "tool_bytes"))
            if field == "memory"
            else demand[field]
        )
        if own > cap:
            return "configuration_required:configured_" + field
    return None


def ordered(conn, key, host=None):
    now = time.time()
    rows = conn.execute("SELECT * FROM allocations WHERE state='queued' AND wait_deadline>=?", (now,)).fetchall()

    def rank(row):
        m = decode(row)
        score = min(2, m["priority"] + int(max(0, now - m["created_at"]) // 5))
        return (-score, row["seq"])

    ranks = {r["key"]: rank(r) for r in rows}
    if host is not None:
        from .qualification11 import applicable, same_controller
        from .host_resources import controller_identity
        from .parallel_profiles11 import tool_wait_member

        controller = controller_identity()

        def no_start(row):
            return (
                row["epoch"] == host.epoch
                and row["no_start_proven"] == 1
                and all(row[k] is None for k in ("link", "prep", "process", "uncertainty"))
                and same_controller(json.loads(row["controller"]), controller)
            )

        for parent in rows:
            meta = decode(parent)
            proof_key = "parallel11"
            if (
                meta["role"] != "task"
                or not meta.get(proof_key)
                or not no_start(parent)
                or json.loads(parent["consumer"] or "{}").get("kind") != "task11"
                or json.loads(parent["consumer"] or "{}").get("task_id") != meta.get("task_id")
                or not applicable(host, conn, meta, parent["key"])
            ):
                continue
            # A synchronous parent must advance its already-funded blocked tool.
            # Donate that exact child's rank to ALL parents, not only the caller;
            # otherwise another queued parent can close the dependency cycle.
            # No age/deadline/bypass/receipt is rewritten; no new launch right.
            children = [
                child
                for child in rows
                if no_start(child)
                and child["scope"] == parent["scope"]
                and decode(child)["role"] == "tool"
                and decode(child).get("task_id") == meta.get("task_id")
                and decode(child).get(proof_key) == meta[proof_key]
                and tool_wait_member(host, conn, child)
            ]
            if children:
                ranks[parent["key"]] = min(ranks[parent["key"]], *(rank(child) for child in children))
    own = next((r for r in rows if r["key"] == key), None)
    return (
        []
        if own is None
        else [
            r
            for r in sorted(rows, key=lambda row: ranks[row["key"]])
            if r["key"] != key and ranks[r["key"]] < ranks[key]
        ]
    )


def status(host, conn):
    now = time.time()
    rows = conn.execute("SELECT * FROM allocations WHERE admission11 IS NOT NULL ORDER BY seq DESC LIMIT 64").fetchall()
    items = []
    for r in rows:
        m = decode(r)
        end = m.get("admitted_at")
        if end is None:
            end = m.get("ended_at")
        if end is None and r["state"] == "expired" and r["reason"] == "resource_wait_expired":
            end = m["deadline"]
        running = r["state"] == "queued"
        if end is None and running:
            end = min(now, m["deadline"])
        items.append(
            dict(
                allocation_id=r["key"],
                scope=r["scope"],
                state=r["state"],
                reason=r["reason"],
                role=m["role"],
                model=m["model"],
                priority=m["priority"],
                deadline=m["deadline"],
                queue_ms=None if end is None else round(1000 * max(0, end - m["created_at"])),
                queue_ms_state="running" if running else "unknown" if end is None else "exact",
                admitted_at=m.get("admitted_at"),
                ended_at=m.get("ended_at"),
            )
        )
    from .parallel_profiles11 import selected

    chosen = selected(host, conn)
    profile = dict(PROFILE)
    if chosen is not None:
        profile.update(
            profile=chosen["id"],
            computing_tasks=3,
            inference_requests=2,
            resident_models=2,
            parallel_qualified=True,
            expanded_concurrency="selected_exact_pair",
            evidence_kind="ACCEPTED_COMPOSITE_COMPONENTS",
        )
    return dict(
        profile=profile,
        allocations=items,
        pending_policy_drain=bool(policy(conn)[1]),
        guarantee="native_admission_monitoring_no_os_hard_caps",
    )
