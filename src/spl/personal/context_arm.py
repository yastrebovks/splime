"""Versioned single-request context envelope on the ordinary accounting path.

Explicit campaign scope, original accepted budget and persisted plan are required.
This grants no replay, alternate launcher or authority to settle another Task.
Legacy sequence and ordinary inference limits do not select this protocol.
"""

import json
import math
import time
from .model_catalog import ModelError
from .validation import digest, validate
from .inference_adapter import output_schema

VERSION = "bounded-context-arm-v1"
SOURCE = "BOUNDED_CONTEXT_ARM_V1"
KIND = "bounded_context_arm"
REQUEST_KEYS = {"protocol_version", "plan_digest", "schema", "max_tokens", "step_seconds", "payload_deadline"}
POLICY_KEYS = {"protocol_version", "operations", "max_output_tokens", "step_seconds", "payload_deadline"}


def require(ok, code="context_arm_contract_invalid"):
    if not ok:
        raise ModelError(code)


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def request(value):
    require(type(value) is dict and set(value) == REQUEST_KEYS)
    require(type(value["protocol_version"]) is int and value["protocol_version"] == 1)
    require(type(value["max_tokens"]) is int and 1 <= value["max_tokens"] <= 512)
    require(type(value["step_seconds"]) is int and value["step_seconds"] == 90)
    require(finite(value["payload_deadline"]) and value["payload_deadline"] > 0)
    require(type(value["plan_digest"]) is str and len(value["plan_digest"]) == 64)
    output_schema(value["schema"])
    return value


def policy(body):
    require(
        type(body) is dict
        and type(body.get("source")) is dict
        and type(body.get("limits")) is dict
        and "expires_at" in body
        and type(body.get("allowed_self_tests")) is list
    )
    require(
        body.get("limits_version") == VERSION and body.get("source", {}).get("kind") == SOURCE,
        "context_arm_scope_required",
    )
    p = body["source"].get("context_arm")
    require(type(p) is dict and set(p) == POLICY_KEYS)
    require(type(p["protocol_version"]) is int and p["protocol_version"] == 1)
    require(
        type(p["max_output_tokens"]) is int
        and 1 <= p["max_output_tokens"] <= 512
        and p["max_output_tokens"] == body["limits"]["max_output_tokens"]
    )
    require(type(p["step_seconds"]) is int and p["step_seconds"] == 90)
    require(finite(p["payload_deadline"]) and 0 < p["payload_deadline"] <= body["expires_at"])
    ops = p["operations"]
    require(
        type(ops) is list
        and 1 <= len(ops) <= 4
        and all(type(v) is str for v in ops)
        and len(set(ops)) == len(ops)
        and not set(ops).intersection(body["allowed_self_tests"])
    )
    for op in ops:
        validate("personal_id", op)
    return p


def matches(body, op, value):
    p = policy(body)
    request(value)
    require(
        op in p["operations"]
        and value["max_tokens"] <= p["max_output_tokens"]
        and value["step_seconds"] == p["step_seconds"]
        and value["payload_deadline"] == p["payload_deadline"],
        "context_arm_scope_mismatch",
    )
    return p


def authorize(host, store, op, value):
    from spl.daemon.scoped_campaign11 import active
    from spl.daemon.qualification11 import same_controller
    from spl.daemon.host_resources import controller_identity

    with host.transaction() as c:
        body, event = active(c, store.home)
    require(body is not None, "context_arm_scope_required")
    matches(body, op, value)
    require(
        body["authority_id"] == host.authority_id
        and body["installation_id"] == store.installation_id
        and event["epoch"] == host.epoch
        and same_controller(event["controller"], controller_identity()),
        "campaign_current_owner_required",
    )
    require(time.time() < min(body["expires_at"], value["payload_deadline"]), "context_arm_deadline_expired")
    return body


def context_plan(store, value):
    request(value)
    with store.transaction() as c:
        row = c.execute("SELECT body FROM context09_plans WHERE digest=?", (value["plan_digest"],)).fetchone()
    require(row is not None, "context_plan_changed")
    p = json.loads(row[0])
    require(
        p.get("digest") == value["plan_digest"] == digest({k: v for k, v in p.items() if k != "digest"})
        and p.get("profile") in ("core09-v1", "core09-v2")
        and p.get("execution_state") == "materialized"
        and (p.get("installation_id"), p.get("project_id"), p.get("owner_id"))
        == (store.installation_id, store.project_id, store.owner_id),
        "context_plan_changed",
    )
    return p


def runtime_row(plan, value):
    cp = dict(
        messages=plan["messages"],
        plan_digest=plan["digest"],
        cache_namespace=plan["cache_namespace"] if plan["methods"]["cache"] == "on" else None,
        resource_profile=plan["resource_profile"],
        policy_ref=plan["policy_ref"],
    )
    return dict(prompt="ContextPlan09", schema=value["schema"], max_tokens=value["max_tokens"], context09=cp)


def standalone_budget(store, op, value):
    """Read the original standalone receipt; Context child links are not funding."""
    with store.transaction() as db:
        row = db.execute(
            "SELECT digest,result FROM context09_commands WHERE id=? AND kind='context_budget'", (op,)
        ).fetchone()
        if row is None:
            return None
        rows = db.execute(
            "SELECT digest,body FROM context09_plans WHERE json_extract(body,'$.kind')='context_budget_intent' AND json_extract(body,'$.operation_id')=?",
            (op,),
        ).fetchall()
        require(len(rows) == 1, "context_arm_budget_changed")
        intent = json.loads(rows[0]["body"])
        command = intent["command_body"]
        receipt = json.loads(row["result"])
        require(
            digest(intent) == rows[0]["digest"]
            and command["request"] == dict(kind=KIND, request=value)
            and command["plan_digest"] == value["plan_digest"]
            and digest(dict(kind="context_budget", body=command)) == row["digest"]
            and receipt
            == dict(task_id=receipt["task_id"], action_key=receipt["action_key"], request_digest=digest(command)),
            "context_arm_budget_changed",
        )
        return command


def funding(db, campaign, op, ordinal, max_tokens):
    """Pure canonical query under the existing Host POST-intent transaction."""
    try:
        require(type(ordinal) is int and ordinal == 0)
        row = db.execute(
            "SELECT digest,result FROM context09_commands WHERE id=? AND kind='context_budget'", (op,)
        ).fetchone()
        require(row is not None)
        receipt = json.loads(row["result"])
        tid = receipt["task_id"]
        key = receipt["action_key"]
        intents = db.execute(
            "SELECT digest,body FROM context09_plans WHERE json_extract(body,'$.kind')='context_budget_intent' AND json_extract(body,'$.operation_id')=?",
            (op,),
        ).fetchall()
        require(len(intents) == 1)
        intent = json.loads(intents[0]["body"])
        command = intent["command_body"]
        job = command["request"]
        require(set(job) == {"kind", "request"} and job["kind"] == KIND)
        value = job["request"]
        matches(campaign, op, value)
        require(type(max_tokens) is int and max_tokens == value["max_tokens"])
        require(
            digest(intent) == intents[0]["digest"]
            and row["digest"] == digest(dict(kind="context_budget", body=command))
            and receipt == dict(task_id=tid, action_key=key, request_digest=digest(command))
        )
        tasks = db.execute(
            "SELECT t.*,l.tokens,l.active_ms FROM tasks t JOIN action_ledger l ON l.task_id=t.id WHERE t.id=? AND t.state='running' AND l.action_key=? AND l.state='reserved' AND l.tokens>0 AND l.active_ms>0",
            (tid, key),
        ).fetchall()
        require(len(tasks) == 1)
        task = tasks[0]
        require(
            json.loads(task["original_request"]) == {"context_job": job}
            and type(command["tokens"]) is int
            and command["tokens"] == task["tokens"]
            and type(command["active_ms"]) is int
            and command["active_ms"] == task["active_ms"] == 120000
            and command["plan_digest"] == value["plan_digest"]
        )
        p_row = db.execute("SELECT body FROM context09_plans WHERE digest=?", (value["plan_digest"],)).fetchone()
        require(p_row is not None)
        p = json.loads(p_row[0])
        require(
            p.get("digest") == value["plan_digest"] == digest({k: v for k, v in p.items() if k != "digest"})
            and p.get("execution_state") == "materialized"
            and p.get("profile") in ("core09-v1", "core09-v2")
        )
        identity = db.execute("SELECT installation,project,owner FROM identity").fetchone()
        require(
            identity is not None
            and tuple(identity) == tuple(p[k] for k in ("installation_id", "project_id", "owner_id"))
        )
        require(p["resource_profile"]["authority_id"] == campaign["authority_id"])
        snapshot = json.loads(task["snapshot"])
        require(
            snapshot == intent["snapshot"]
            and snapshot["context"]["context_plan_digest"] == p["digest"]
            and snapshot["context"]["resource_profile"] == p["resource_profile"]
            and snapshot["context"]["policy_ref"] == p["policy_ref"]
        )
        runtime = db.execute(
            "SELECT body,digest,generation,state FROM runtime07_operations WHERE id=?", (op,)
        ).fetchone()
        require(runtime is not None)
        body = json.loads(runtime["body"])
        require(
            runtime["state"] == "generating"
            and digest(body) == runtime["digest"]
            and body.get("_resource_profile09") == p["resource_profile"]
            and body.get("kind") == "inference"
            and body.get("context_arm") == value
            and body.get("requests09") == [runtime_row(p, value)]
            and body.get("prompt") == "ContextPlan09"
            and body.get("schema") == value["schema"]
            and body.get("max_tokens") == value["max_tokens"]
            and type(body.get("generation")) is int
            and body["generation"] == runtime["generation"]
        )
        require(
            set(body)
            == {
                "kind",
                "generation",
                "prompt",
                "schema",
                "max_tokens",
                "requests09",
                "context_arm",
                "_resource_profile09",
            }
        )
        from .context_registration96 import BOUND, PROTOCOL

        bindings = db.execute(
            "SELECT digest,body FROM context09_plans WHERE json_extract(body,'$.kind')=? AND json_extract(body,'$.operation_id')=?",
            (BOUND, op),
        ).fetchall()
        require(len(bindings) == 1)
        bound = json.loads(bindings[0]["body"])
        require(
            digest(bound) == bindings[0]["digest"]
            and bound
            == dict(
                kind=BOUND,
                protocol=PROTOCOL,
                operation_id=op,
                task_id=tid,
                action_key=key,
                family="runtime07",
                request_digest=runtime["digest"],
            )
        )
        loads = db.execute(
            "SELECT id,body,digest,result FROM runtime07_operations WHERE generation=? AND state='ready' AND json_extract(body,'$.kind')='load'",
            (body["generation"],),
        ).fetchall()
        require(len(loads) == 1)
        load = json.loads(loads[0]["body"])
        result = json.loads(loads[0]["result"])
        require(
            digest(load) == loads[0]["digest"]
            and load.get("_resource_profile09") == p["resource_profile"]
            and p.get("model_tuple") == result.get("tuple")
        )
        slots = db.execute(
            "SELECT operation_id,identity_digest FROM runtime11_slots WHERE generation=?", (body["generation"],)
        ).fetchall()
        require(
            len(slots) == 1
            and slots[0]["operation_id"] == loads[0]["id"]
            and slots[0]["identity_digest"] == digest(result["tuple"])
        )
        context = load["settings"]["context_tokens"]
        require(type(context) is int and context > 0 and command["tokens"] == context)
        return tid
    except (ModelError, KeyError, TypeError, ValueError, IndexError):
        return None
