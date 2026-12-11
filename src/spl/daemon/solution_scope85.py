"""Finite scoped authorization reservations in the EXISTING Host grant journal.

This is not resource allocation or an expense ledger. Exact Task upper-bound
slots are consumed before canonical admission, once per key, including unknown
outcomes. Actual spending remains solely in each existing Personal action ledger.
Three prep slots32/1920k plus sixteen candidate slots6/180k imply192/8640k.
"""

import json
import time
import re
from pathlib import Path
from spl.personal.validation import digest, validate
from spl.personal.model_catalog import ModelError
from .scoped_campaign11 import reader

SCOPE = "SOLUTIONS85_FINITE_AUTHORIZATION_V1"
LIMITS = dict(preparation_tasks=3, candidate_tasks=16, containers=16, tasks=19, actions=192, canonical_ms=8640000)
PREP = dict(max_actions=32, max_active_ms=1920000, max_tokens=1, wall_seconds=3600)
CANDIDATE = dict(max_actions=6, max_active_ms=180000, max_tokens=1, wall_seconds=600)
CONTINUATION88 = "FULL12_HR12_REVIEW87_V1"


def _plans(c, b):
    allowed = set(b["preparation_plans"])
    for row in c.execute(
        "SELECT body FROM completion_intents11 WHERE trial_id=?AND kind='solution85_plan_derivative'", (b["id"],)
    ):
        value = json.loads(row[0])
        allowed.discard(value["reserved_plan_digest"])
        allowed.add(value["plan_digest"])
    return allowed


def _goal(store, snapshot, b, prep):
    source = b.get("source")
    if prep or not isinstance(source, dict) or source.get("kind") != CONTINUATION88:
        return None
    ordinary = snapshot["context"]["route"] == "approved_solution"
    if ordinary:
        ref = snapshot["context"]["solution_ref"]
    else:
        pd = snapshot["payload"]["text"].removeprefix("QualificationRequest12 ")
        with reader(store.home / "personal.sqlite3") as db:
            rows = db.execute(
                "SELECT body FROM solution12_requests WHERE json_extract(body,'$.digest')=?AND owner_id=?",
                (pd, store.owner_id),
            ).fetchall()
        if len(rows) != 1:
            raise ModelError("solution85_goal_request_missing")
        ref = json.loads(rows[0][0])["solution_ref"]
    kind = "ordinary" if ordinary else "test"
    matches = [
        g
        for g in source["goals"]
        if g["owner_id"] == store.owner_id and g["solution_id"] == ref["id"] and kind in g["kinds"]
    ]
    if len(matches) != 1:
        raise ModelError("solution85_goal_unassigned")
    return matches[0]["id"] + ":" + kind


def register_plan_derivative(host, body):
    """Trusted exact reserve-slot correction in the SAME immutable grant.

    No new Task/GO/allocator. Authoritative closed predecessor and no unresolved
    child/IO are required; original slots, receipts and consumed counters remain.
    """
    from spl.personal.preparation_contract73 import checked

    fields = {"grant_id", "previous_task", "previous_plan", "plan", "reserved_plan_digest", "correction"}
    if type(body) is not dict or set(body) != fields:
        raise ModelError("solution85_derivative_schema")
    plan, previous = body["plan"], body["previous_plan"]
    pd = digest(plan)
    oldpd = digest(previous)
    correction = body["correction"]
    if (
        type(correction) is not dict
        or set(correction) != {"reason", "software_gate_sha256", "entrypoints_sha256"}
        or type(correction["reason"]) is not str
        or not 1 <= len(correction["reason"]) <= 1024
    ):
        raise ModelError("solution85_correction_required")
    import re

    if any(
        type(correction[k]) is not str or not re.fullmatch("[a-f0-9]{64}", correction[k])
        for k in ("software_gate_sha256", "entrypoints_sha256")
    ):
        raise ModelError("solution85_correction_required")
    with host.transaction() as c:
        b, e = active(c)
        if b is None or b["id"] != body["grant_id"]:
            raise ModelError("solution85_scope_missing")
        _current(host, b, e)
        source = b.get("source")
        if type(source) is not dict or source.get("kind") != CONTINUATION88:
            raise ModelError("solution85_derivative_not_granted")
        generation = plan.get("generation")
        reserved = body["reserved_plan_digest"]
        if generation not in {"prep85b", "prep85c"} or source["preparation_slots"].get(generation) != reserved:
            raise ModelError("solution85_derivative_slot")
        matches = [
            (home, pin)
            for home, pin in b["homes"].items()
            if pin["owner_id"] == plan.get("owner_id") and pin["installation_id"] == plan.get("installation_id")
        ]
        if len(matches) != 1:
            raise ModelError("solution85_derivative_foreign")
        home, pin = matches[0]
        checked(
            plan,
            expected_digest=pd,
            owner=pin["owner_id"],
            installation=pin["installation_id"],
            authority=host.authority_id,
            prefix="task-owned/environment73",
            profile_digest=plan["profile_digest"],
            generation=generation,
        )
        checked(
            previous,
            expected_digest=oldpd,
            owner=pin["owner_id"],
            installation=pin["installation_id"],
            authority=host.authority_id,
            prefix="task-owned/environment73",
            profile_digest=previous["profile_digest"],
            generation=previous["generation"],
        )
        if plan["predecessor_plan"] != oldpd:
            raise ModelError("solution85_derivative_lineage")
        if (
            any(plan[k] != previous[k] for k in ("limits", "platform", "steps", "command_cap_ms", "max_actions"))
            or plan["command_cap_ms"] > 60000
            or set(plan["artifacts"]) != set(previous["artifacts"])
        ):
            raise ModelError("solution85_derivative_limits")
        if any(plan["artifacts"][name] != value for name, value in previous["artifacts"].items() if name != "sdk.whl"):
            raise ModelError("solution85_derivative_original_changed")
        value = dict(body, plan_digest=pd, previous_plan_digest=oldpd, generation=generation)
        key = "plan-derivative:" + generation
        prior = c.execute(
            "SELECT body FROM completion_intents11 WHERE trial_id=?AND operation_id=?AND kind='solution85_plan_derivative'",
            (b["id"], key),
        ).fetchone()
        if prior:
            if json.loads(prior[0]) != value:
                raise ModelError("solution85_derivative_conflict")
            return value
        if oldpd not in _plans(c, b) or reserved not in b["preparation_plans"]:
            raise ModelError("solution85_derivative_predecessor")
        # A namespace/timeout/PID absence is never proof. Check canonical terminal
        # settlement plus the exact trusted preparation cleanup event and owners.
        with reader(Path(home) / "personal.sqlite3") as db:
            task = db.execute("SELECT *FROM tasks WHERE id=?", (body["previous_task"],)).fetchone()
            if (
                task is None
                or task["id"] in pin["baseline_tasks"]
                or task["original_request"] != "Trusted environment preparation73:" + oldpd
                or task["state"] not in {"failed", "cancelled", "expired"}
            ):
                raise ModelError("solution85_derivative_task_not_closed")
            if (
                json.loads(task["budget"])["reserved_actions"]
                or db.execute("SELECT 1 FROM holds WHERE task_id=?AND resolved=0", (task["id"],)).fetchone()
            ):
                raise ModelError("solution85_derivative_task_not_closed")
            if db.execute(
                "SELECT 1 FROM tasks WHERE original_request=?", ("Trusted environment preparation73:" + reserved,)
            ).fetchone():
                raise ModelError("solution85_derivative_slot_used")
        allocation = "sandbox12infra:" + previous["generation"] + ":process"
        events = [
            json.loads(r[0])
            for r in c.execute("SELECT body FROM preparation_events WHERE allocation=?ORDER BY ordinal", (allocation,))
        ]
        identity = dict(
            plan_digest=oldpd,
            owner_id=pin["owner_id"],
            installation_id=pin["installation_id"],
            authority_id=host.authority_id,
            generation=previous["generation"],
            prefix=str(Path(home) / "tasks" / body["previous_task"] / "environment73"),
        )
        cleanup = [
            v
            for v in events
            if v.get("step") == "cleanup"
            and v.get("state") == "retired"
            and all(v.get("identity", {}).get(k) == value for k, value in identity.items())
            and v.get("receipt", {}).get("process_end") is True
            and v.get("receipt", {}).get("storage_removed") is True
        ]
        if not cleanup:
            raise ModelError("solution85_derivative_END_unproven")
        if (
            c.execute(
                "SELECT 1 FROM allocations WHERE uncertainty IS NOT NULL OR(state NOT IN('released','cancelled','expired')AND json_extract(demand,'$.resource_class')!='retained_storage')"
            ).fetchone()
            or c.execute("SELECT 1 FROM file_io WHERE state!='ended'").fetchone()
        ):
            raise ModelError("solution85_derivative_owner_not_ended")
        for other, otherpin in b["homes"].items():
            with reader(Path(other) / "personal.sqlite3") as db:
                if (
                    any(
                        r["id"] not in otherpin["baseline_tasks"]
                        and (
                            r["state"] not in {"succeeded", "failed", "cancelled", "expired"}
                            or json.loads(r["budget"])["reserved_actions"]
                        )
                        for r in db.execute("SELECT id,state,budget FROM tasks")
                    )
                    or db.execute("SELECT 1 FROM holds WHERE resolved=0").fetchone()
                ):
                    raise ModelError("solution85_derivative_children_not_closed")
        c.execute(
            "INSERT INTO completion_intents11 VALUES(?,?,?,?,?)",
            (b["id"], key, "solution85_plan_derivative", 0, json.dumps(value)),
        )
        return value


def active(c, home=None):
    out = []
    for row in c.execute(
        "SELECT t.*,e.body event FROM qualification11_trials t JOIN campaign11_events e ON e.id=t.id WHERE e.seq=(SELECT max(seq)FROM campaign11_events x WHERE x.id=t.id) AND json_extract(t.body,'$.scope')=?AND json_extract(e.body,'$.state')='active'",
        (SCOPE,),
    ):
        b = json.loads(row["body"])
        e = json.loads(row["event"])
        if digest(b) != row["digest"]:
            raise ModelError("solution85_grant_changed")
        if home is None or str(home) in b["homes"]:
            out.append((b, e))
    if len(out) > 1:
        raise ModelError("solution85_scope_conflict")
    return out[0] if out else (None, None)


def enrol(host, body):
    from .host_resources import controller_identity
    import re

    keys = {
        "id",
        "authority_id",
        "grant_digest",
        "implementation_digest",
        "source",
        "homes",
        "preparation_plans",
        "limits",
        "expires_at",
    }
    if (
        type(body) is not dict
        or set(body) != keys
        or body["authority_id"] != host.authority_id
        or body["limits"] != LIMITS
        or type(body["expires_at"]) not in {int, float}
        or not time.time() < body["expires_at"] <= time.time() + 14400
    ):
        raise ModelError("solution85_invalid_grant")
    validate("personal_id", body["id"])
    if (
        type(body["homes"]) is not dict
        or not 1 <= len(body["homes"]) <= 2
        or type(body["preparation_plans"]) is not list
        or not 1 <= len(body["preparation_plans"]) <= 3
    ):
        raise ModelError("solution85_invalid_grant")
    source = body.get("source")
    if isinstance(source, dict) and source.get("kind") == "MCP14_REVIEW92_V1":
        from spl.personal.mcp_grants14 import checked

        checked(source)
    if isinstance(source, dict) and source.get("kind") == CONTINUATION88:
        slots = source.get("preparation_slots")
        goals = source.get("goals")
        if (
            type(slots) is not dict
            or set(slots) != {"prep85a", "prep85b", "prep85c"}
            or set(slots.values()) != set(body["preparation_plans"])
            or len(set(slots.values())) != 3
            or type(goals) is not list
            or not 1 <= len(goals) <= 16
        ):
            raise ModelError("solution85_invalid_goal_scope")
        seen = set()
        for g in goals:
            if (
                type(g) is not dict
                or set(g) != {"id", "owner_id", "solution_id", "kinds"}
                or type(g["id"]) is not str
                or not re.fullmatch("[a-zA-Z0-9_-]{1,80}", g["id"])
                or g["id"] in seen
                or g["kinds"] not in (["test"], ["ordinary"], ["test", "ordinary"])
            ):
                raise ModelError("solution85_invalid_goal_scope")
            validate("personal_id", g["owner_id"])
            validate("personal_id", g["solution_id"])
            seen.add(g["id"])
    import re

    if any(
        type(v) is not str or not re.fullmatch("[a-f0-9]{64}", v)
        for v in [body["grant_digest"], body["implementation_digest"], *body["preparation_plans"]]
    ):
        raise ModelError("solution85_invalid_grant")
    with reader(host.root / "host.sqlite3") as hc:
        existing = hc.execute("SELECT * FROM qualification11_trials WHERE id=?", (body["id"],)).fetchone()
    baseline_rows = {}
    for home, pin in body["homes"].items():
        if (
            str(Path(home).absolute()) != home
            or type(pin) is not dict
            or set(pin) != {"installation_id", "owner_id", "project_id", "baseline_tasks"}
            or type(pin["baseline_tasks"]) is not list
            or len(set(pin["baseline_tasks"])) != len(pin["baseline_tasks"])
        ):
            raise ModelError("solution85_invalid_home")
        for k in ("installation_id", "owner_id", "project_id"):
            validate("personal_id", pin[k])
        with reader(Path(home) / "personal.sqlite3") as db:
            rows = [dict(r) for r in db.execute("SELECT * FROM tasks")]
            ids = {r["id"] for r in rows}
            if not set(pin["baseline_tasks"]) <= ids:
                raise ModelError("solution85_baseline_changed")
            baseline = [r for r in rows if r["id"] in pin["baseline_tasks"]]
            if any(r["state"] not in {"succeeded", "failed", "cancelled", "expired"} for r in baseline):
                raise ModelError("solution85_baseline_changed")
            if existing is None and ids != set(pin["baseline_tasks"]):
                raise ModelError("solution85_baseline_changed")
            baseline_rows[home] = digest(baseline)
    value = dict(body, scope=SCOPE, root=str(host.root), baseline_rows=baseline_rows)
    h = digest(value)
    with host.transaction() as c:
        rows = c.execute(
            "SELECT * FROM qualification11_trials WHERE json_extract(body,'$.grant_digest')=?", (body["grant_digest"],)
        ).fetchall()
        if rows and (len(rows) != 1 or rows[0]["id"] != body["id"] or rows[0]["digest"] != h):
            raise ModelError("solution85_grant_conflict")
        b, e = active(c)
        if b and b["id"] != body["id"]:
            raise ModelError("solution85_scope_conflict")
        old = c.execute(
            "SELECT body FROM campaign11_events WHERE id=? ORDER BY seq DESC LIMIT 1", (body["id"],)
        ).fetchone()
        if old and json.loads(old[0])["state"] == "closed":
            raise ModelError("solution85_closed")
        if not rows:
            c.execute("INSERT INTO qualification11_trials VALUES(?,?,?)", (body["id"], h, json.dumps(value)))
        event = dict(state="active", epoch=host.epoch, controller=controller_identity(), at=time.time())
        c.execute("INSERT INTO campaign11_events(id,body)VALUES(?,?)", (body["id"], json.dumps(event)))
    return dict(id=body["id"], digest=h, event=event)


def _current(host, b, e):
    from .host_resources import controller_identity
    from .qualification11 import same_controller

    if (
        e["epoch"] != host.epoch
        or not same_controller(e["controller"], controller_identity())
        or time.time() >= b["expires_at"]
    ):
        raise ModelError("solution85_current_owner_required")


def reserve_task(host, store, key, snapshot, *, connection=None):
    def reserve(c):
        b, e = active(c, store.home)
        if b is None:
            return None
        _current(host, b, e)
        pin = b["homes"][str(store.home)]
        if (pin["installation_id"], pin["project_id"], pin["owner_id"]) != (
            store.installation_id,
            store.project_id,
            store.owner_id,
        ):
            raise ModelError("solution85_foreign_home")
        text = snapshot["payload"]["text"]
        prep = text.startswith("Trusted environment preparation73:")
        if prep and text.removeprefix("Trusted environment preparation73:") not in _plans(c, b):
            raise ModelError("solution85_foreign_preparation")
        if not prep and not (
            text.startswith("QualificationRequest12 ") or snapshot["context"]["route"] == "approved_solution"
        ):
            raise ModelError("solution85_Task_class")
        limits = PREP if prep else CANDIDATE
        if any(
            type(snapshot["budget_limits"].get(k)) is not int or not 0 < snapshot["budget_limits"][k] <= v
            for k, v in limits.items()
        ):
            raise ModelError("solution85_Task_budget")
        kind = "solution85_prep" if prep else "solution85_candidate"
        intent = dict(
            home=str(store.home),
            installation_id=store.installation_id,
            owner_id=store.owner_id,
            operation_key=key,
            request_digest=digest(snapshot),
            kind=kind,
            budget_slot=limits,
            scope=SCOPE,
        )
        if isinstance(b.get("source"), dict) and b["source"].get("kind") == "MCP14_REVIEW92_V1":
            from spl.personal.mcp_grants14 import caller as exact_caller

            intent["caller_id"] = exact_caller(b["source"], store, key, snapshot, prep)
        goal = _goal(store, snapshot, b, prep)
        if goal is not None:
            intent["goal"] = goal
        old = c.execute(
            "SELECT body FROM completion_intents11 WHERE trial_id=? AND operation_id=? AND ordinal=0", (b["id"], key)
        ).fetchall()
        if old:
            if len(old) != 1 or json.loads(old[0][0]) != intent:
                raise ModelError("solution85_intent_conflict")
            return intent
        rows = c.execute(
            "SELECT kind FROM completion_intents11 WHERE trial_id=? AND kind IN('solution85_prep','solution85_candidate')",
            (b["id"],),
        ).fetchall()
        if len(rows) >= 19 or sum(r["kind"] == kind for r in rows) >= (3 if prep else 16):
            raise ModelError("solution85_Task_cap")
        if (
            goal is not None
            and c.execute(
                "SELECT count(*)FROM completion_intents11 WHERE trial_id=?AND kind='solution85_candidate'AND json_extract(body,'$.goal')=?",
                (b["id"], goal),
            ).fetchone()[0]
            >= 3
        ):
            raise ModelError("solution85_goal_attempt_cap")
        c.execute("INSERT INTO completion_intents11 VALUES(?,?,?,?,?)", (b["id"], key, kind, 0, json.dumps(intent)))
        return intent

    if connection is not None:
        return reserve(connection)
    with host.transaction() as c:
        return reserve(c)


def bind_store(host, store):
    def guard(c, caller, operation, key, snapshot):
        with reader(host.root / "host.sqlite3") as hc:
            b, e = active(hc, store.home)
            if b is None:
                return
            _current(host, b, e)
            rows = hc.execute(
                "SELECT body FROM completion_intents11 WHERE trial_id=? AND operation_id=? AND ordinal=0",
                (b["id"], key),
            ).fetchall()
            if operation != "admit" or len(rows) != 1:
                raise ModelError("solution85_admission_unfunded")
            r = json.loads(rows[0][0])
            expected_caller = (
                r.get("caller_id", store.owner_id)
                if isinstance(b.get("source"), dict) and b["source"].get("kind") == "MCP14_REVIEW92_V1"
                else store.owner_id
            )
            if (
                caller != expected_caller
                or r["home"] != str(store.home)
                or r["owner_id"] != store.owner_id
                or r["request_digest"] != digest(snapshot)
            ):
                raise ModelError("solution85_admission_changed")

    store.solution85_guard = guard


def reserve_container(host, doc):
    with host.transaction() as c:
        b, e = active(c)
        if b is None:
            raise ModelError("solution85_container_scope_missing")
        _current(host, b, e)
        if not any(
            x["installation_id"] == doc["installation_id"] and x["owner_id"] == doc["owner_id"]
            for x in b["homes"].values()
        ):
            raise ModelError("solution85_foreign_container")
        homes = [
            home
            for home, pin in b["homes"].items()
            if pin["installation_id"] == doc["installation_id"] and pin["owner_id"] == doc["owner_id"]
        ]
        if len(homes) != 1:
            raise ModelError("solution85_foreign_container")
        counted = c.execute(
            "SELECT body FROM completion_intents11 WHERE trial_id=?AND operation_id=?AND kind='solution85_candidate'",
            (b["id"], doc.get("task_key")),
        ).fetchone()
        if counted is None:
            raise ModelError("solution85_container_Task_unfunded")
        counted = json.loads(counted[0])
        with reader(Path(homes[0]) / "personal.sqlite3") as db:
            expected_caller = (
                counted.get("caller_id", doc["owner_id"])
                if isinstance(b.get("source"), dict) and b["source"].get("kind") == "MCP14_REVIEW92_V1"
                else doc["owner_id"]
            )
            op = db.execute(
                "SELECT *FROM operations WHERE caller=?AND operation='admit'AND key=?AND status='accepted'",
                (expected_caller, doc["task_key"]),
            ).fetchone()
            t = db.execute("SELECT *FROM tasks WHERE id=?", (op["task_id"],)).fetchone() if op else None
            if (
                op is None
                or t is None
                or t["state"] not in {"running", "cancel_requested"}
                or op["digest"] != counted["request_digest"]
                or counted["home"] != homes[0]
            ):
                raise ModelError("solution85_container_Task_unfunded")
        intent = dict(
            attempt_id=doc["id"],
            attempt_digest=doc["digest"],
            request_digest=doc["request_digest"],
            installation_id=doc["installation_id"],
            owner_id=doc["owner_id"],
            container_spec_digest=digest(doc["runtime"]),
            effect="one_container_CREATE_intent_not_END",
        )
        old = c.execute(
            "SELECT body FROM completion_intents11 WHERE trial_id=? AND operation_id=? AND kind='solution85_container'",
            (b["id"], doc["id"]),
        ).fetchone()
        if old:
            if json.loads(old[0]) != intent:
                raise ModelError("solution85_container_changed")
            return intent
        if (
            c.execute(
                "SELECT count(*)FROM completion_intents11 WHERE trial_id=?AND kind='solution85_container'", (b["id"],)
            ).fetchone()[0]
            >= 16
        ):
            raise ModelError("solution85_container_cap")
        c.execute(
            "INSERT INTO completion_intents11 VALUES(?,?,?,?,?)",
            (b["id"], doc["id"], "solution85_container", 0, json.dumps(intent)),
        )
        return intent


def close(host, entity):
    with host.transaction() as c:
        b, e = active(c)
        if not b or b["id"] != entity:
            raise ModelError("solution85_scope_missing")
        for home, pin in b["homes"].items():
            with reader(Path(home) / "personal.sqlite3") as db:
                if any(
                    r["id"] not in pin["baseline_tasks"]
                    and r["state"] not in {"succeeded", "failed", "cancelled", "expired"}
                    for r in db.execute("SELECT id,state FROM tasks")
                ):
                    raise ModelError("solution85_Tasks_not_terminal")
                if db.execute(
                    "SELECT 1 FROM action_ledger WHERE task_id NOT IN(SELECT value FROM json_each(?))AND state='reserved'",
                    (json.dumps(pin["baseline_tasks"]),),
                ).fetchone():
                    raise ModelError("solution85_actions_reserved")
        if c.execute(
            "SELECT 1 FROM allocations WHERE json_extract(consumer,'$.nested81')IS NOT NULL AND state NOT IN('released','cancelled')"
        ).fetchone():
            raise ModelError("solution85_container_not_ended")
        c.execute(
            "INSERT INTO campaign11_events(id,body)VALUES(?,?)",
            (entity, json.dumps(dict(state="closed", at=time.time()))),
        )
    return dict(id=entity, state="closed")
