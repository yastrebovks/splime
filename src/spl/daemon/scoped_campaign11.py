"""Finite trusted qualification campaign on ordinary consumers, not a launch right.

Immutable grants and POST intents reuse qualification11 tables. Canonical costs
are projected from the existing Personal ledger under its writer, never refunded
by END or selection changes. No HTTP enrollment or global user lifetime cap.
"""

import json
import sqlite3
import time
from pathlib import Path
from contextlib import contextmanager
from spl.personal.validation import digest
from spl.personal.model_catalog import ModelError

SCOPE = "ORDINARY_QUALIFICATION_CAMPAIGN11"
MAXIMA = dict(
    tasks=16, actions=64, canonical_ms=2400000, charged_tokens=8192, POST=12, self_tests=4, max_output_tokens=64
)


def migrate(c):
    c.execute(
        "CREATE TABLE campaign11_events(seq INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT NOT NULL REFERENCES qualification11_trials(id),body TEXT NOT NULL CHECK(json_valid(body)))"
    )
    for verb in ("UPDATE", "DELETE"):
        c.execute(
            f"CREATE TRIGGER campaign11_events_{verb} BEFORE {verb} ON campaign11_events BEGIN SELECT RAISE(ABORT,'immutable campaign11 event'); END"
        )


@contextmanager
def reader(path):
    c = sqlite3.connect(Path(path).absolute().as_uri() + "?mode=ro", uri=True, timeout=5)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA query_only=ON")
        yield c
    finally:
        c.close()


def active(c, home=None):
    rows = c.execute(
        "SELECT t.*,e.body event FROM qualification11_trials t JOIN campaign11_events e ON e.id=t.id WHERE e.seq=(SELECT max(seq)FROM campaign11_events x WHERE x.id=t.id) AND json_extract(e.body,'$.state')='active'"
    ).fetchall()
    values = []
    for r in rows:
        b = json.loads(r["body"])
        if b.get("scope") == SCOPE and (home is None or b["home"] == str(home)):
            if digest(b) != r["digest"]:
                raise ModelError("campaign_evidence_changed")
            values.append((b, json.loads(r["event"])))
    if len(values) > 1:
        raise ModelError("campaign_scope_conflict")
    return values[0] if values else (None, None)


def projection(c, b, **more):
    old = set(b["baseline_tasks"])
    fresh = [r["id"] for r in c.execute("SELECT id FROM tasks") if r["id"] not in old]
    rows = [r for r in c.execute("SELECT *FROM action_ledger") if r["task_id"] in fresh]
    values = dict(
        tasks=len(fresh),
        actions=len(rows),
        canonical_ms=sum(r["active_ms"] for r in rows),
        charged_tokens=sum(r["tokens"] for r in rows),
    )
    if any(type(v) is not int or v < 0 for v in more.values()) or any(
        values[k] + more.get(k, 0) > b["limits"][k] for k in values
    ):
        raise ModelError("campaign_canonical_cap")
    return values


def bind_store(host, store):
    # Pure query-only Host snapshot while Personal owns its writer: no Host BEGIN,
    # no writer lock acquisition and no Personal->Host lock inversion. Immutable
    # grant supplies caps, Personal serializes both prospective check and insert.
    def guard(c, **more):
        with reader(host.root / "host.sqlite3") as hc:
            b, event = active(hc, store.home)
        if b is None:
            return
        if b["authority_id"] != host.authority_id or b["installation_id"] != store.installation_id:
            raise ModelError("campaign_scope_conflict")
        if time.time() >= b["expires_at"]:
            raise ModelError("campaign_expired")
        projection(c, b, **more)

    store.campaign11_guard = guard


def enrol(host, store, body, *, binding=None):
    from .host_resources import controller_identity

    wanted = {
        "id",
        "authority_id",
        "grant_digest",
        "implementation_digest",
        "home",
        "installation_id",
        "baseline_tasks",
        "limits",
        "expires_at",
        "allowed_self_tests",
        "source",
    }
    version = body.get("limits_version") if isinstance(body, dict) else None
    # Keep the accepted85 envelope (including64-output cap) intact. The new
    # explicitly named scope funds ordinary file Tasks, whose closed-schema
    # proposal already uses256 output tokens. It grants no extra POSTs or costs;
    # each immutable grant still supplies its own possibly smaller limit.
    scope95 = (
        version == "bounded-sub-envelope95-v1"
        and isinstance(body.get("source"), dict)
        and body["source"].get("kind") == "STAGE16_EXACT_QUALIFICATION95"
    )
    from spl.personal.context_arm import VERSION, policy

    arm_scope = version == VERSION
    if arm_scope:
        policy(body)
    versioned = (
        isinstance(body, dict)
        and set(body) == wanted | {"limits_version"}
        and (version == "bounded-sub-envelope85-v1" or scope95 or arm_scope)
    )
    maxima = (
        dict(MAXIMA, max_output_tokens=512) if arm_scope else dict(MAXIMA, max_output_tokens=256) if scope95 else MAXIMA
    )
    limits = body.get("limits") if isinstance(body, dict) else None
    valid_limits = (
        limits == MAXIMA
        or versioned
        and type(limits) is dict
        and set(limits) == set(maxima)
        and all(type(v) is int and 0 <= v <= maxima[k] for k, v in limits.items())
        and limits["tasks"] > 0
        and limits["actions"] > 0
        and limits["canonical_ms"] > 0
        and limits["max_output_tokens"] > 0
    )
    if (
        not isinstance(body, dict)
        or (set(body) != wanted and not versioned)
        or body["authority_id"] != host.authority_id
        or body["home"] != str(store.home)
        or body["installation_id"] != store.installation_id
        or not valid_limits
        or not time.time() < body["expires_at"] <= time.time() + 14400
        or any(not isinstance(body[k], str) or len(body[k]) != 64 for k in ("grant_digest", "implementation_digest"))
        or not isinstance(body["baseline_tasks"], list)
        or len(set(body["baseline_tasks"])) != len(body["baseline_tasks"])
        or not isinstance(body["allowed_self_tests"], list)
        or len(body["allowed_self_tests"]) > 4
    ):
        raise ModelError("campaign_invalid_scope")
    value = {**body, "scope": SCOPE, "root": str(host.root)}
    hashed = digest(value)
    with host.transaction() as c:
        rows = c.execute(
            "SELECT *FROM qualification11_trials WHERE json_extract(body,'$.grant_digest')=?", (value["grant_digest"],)
        ).fetchall()
        if rows and (len(rows) != 1 or rows[0]["id"] != value["id"] or rows[0]["digest"] != hashed):
            raise ModelError("campaign_grant_conflict")
        b, event = active(c)
        if b is not None and b["id"] != value["id"]:
            raise ModelError("campaign_scope_conflict")
        previous = c.execute(
            "SELECT body FROM campaign11_events WHERE id=? ORDER BY seq DESC LIMIT 1", (value["id"],)
        ).fetchone()
        if previous and json.loads(previous[0])["state"] == "closed":
            raise ModelError("campaign_closed")
        if not rows:
            c.execute("INSERT INTO qualification11_trials VALUES(?,?,?)", (value["id"], hashed, json.dumps(value)))
        event = dict(
            state="active",
            controller=controller_identity(),
            epoch=host.epoch,
            at=time.time(),
            implementation_binding=binding or body["implementation_digest"],
        )
        c.execute("INSERT INTO campaign11_events(id,body)VALUES(?,?)", (value["id"], json.dumps(event)))
    bind_store(host, store)
    return dict(id=value["id"], digest=hashed, event=event)


def close(host, id):
    with host.transaction() as c:
        b, e = active(c)
        if b is None or b["id"] != id:
            raise ModelError("campaign_scope_conflict")
        with reader(Path(b["home"]) / "personal.sqlite3") as db:
            projection(db, b)
            if any(
                r["id"] not in b["baseline_tasks"] and r["state"] not in {"succeeded", "failed", "cancelled", "expired"}
                for r in db.execute("SELECT id,state FROM tasks")
            ):
                raise ModelError("campaign_tasks_not_terminal")
        from .parallel_profiles11 import busy

        if busy(c):
            raise ModelError("campaign_resources_not_ended")
        c.execute(
            "INSERT INTO campaign11_events(id,body)VALUES(?,?)", (id, json.dumps(dict(state="closed", at=time.time())))
        )
    return dict(id=id, state="closed")


def _context_sequence95(db, op, ordinal, max_tokens):
    """Fund the existing bounded sequence from its ORIGINAL Context Task.

    No Task/action is created here. Immutable intent, receipt, accepted request,
    runtime sequence and still-reserved ledger row must agree. Old scopes never
    enter this path; Context children/ordinary unfunded inference cannot borrow it.
    """
    row = db.execute(
        "SELECT digest,result FROM context09_commands WHERE id=?AND kind='context_budget'", (op,)
    ).fetchone()
    if row is None:
        return None
    try:
        receipt = json.loads(row["result"])
        tid = receipt["task_id"]
        key = receipt["action_key"]
        intents = db.execute(
            "SELECT digest,body FROM context09_plans WHERE json_extract(body,'$.kind')='context_budget_intent'AND json_extract(body,'$.operation_id')=?",
            (op,),
        ).fetchall()
        if len(intents) != 1:
            return None
        intent = json.loads(intents[0]["body"])
        command = intent["command_body"]
        request = command["request"]
        if (
            digest(intent) != intents[0]["digest"]
            or digest(dict(kind="context_budget", body=command)) != row["digest"]
            or receipt["request_digest"] != digest(command)
        ):
            return None
        if set(request) != {"kind", "requests"} or request["kind"] != "bounded_model_sequence":
            return None
        requests = request["requests"]
        if type(requests) is not list or not 1 <= len(requests) <= 4 or not 0 <= ordinal < len(requests):
            return None
        if any(
            type(r) is not dict
            or set(r) != {"plan_digest", "schema", "max_tokens"}
            or type(r["max_tokens"]) is not int
            or not 1 <= r["max_tokens"] <= 128
            for r in requests
        ):
            return None
        if sum(r["max_tokens"] for r in requests) > 512 or requests[ordinal]["max_tokens"] != max_tokens:
            return None
        funded = db.execute(
            "SELECT t.original_request,l.tokens,l.active_ms FROM tasks t JOIN action_ledger l ON l.task_id=t.id WHERE t.id=?AND t.state='running'AND l.action_key=?AND l.state='reserved'AND l.tokens>0 AND l.active_ms>0",
            (tid, key),
        ).fetchall()
        if len(funded) != 1 or json.loads(funded[0]["original_request"]) != {"context_job": request}:
            return None
        if (
            type(command["tokens"]) is not int
            or command["tokens"] != funded[0]["tokens"]
            or command["active_ms"] != 120000
            or command["active_ms"] != funded[0]["active_ms"]
        ):
            return None
        runtime = db.execute("SELECT body,generation FROM runtime07_operations WHERE id=?", (op,)).fetchone()
        body = json.loads(runtime[0]) if runtime else None
        if type(body) is not dict or body.get("kind") != "inference" or type(body.get("requests09")) is not list:
            return None
        if type(body.get("generation")) is not int or body["generation"] != runtime["generation"]:
            return None
        loads = db.execute(
            "SELECT body FROM runtime07_operations WHERE generation=?AND state='ready'AND json_extract(body,'$.kind')='load'",
            (body["generation"],),
        ).fetchall()
        if len(loads) != 1:
            return None
        context = json.loads(loads[0]["body"])["settings"]["context_tokens"]
        if type(context) is not int or context < 1 or command["tokens"] != context * len(requests):
            return None
        observed = [
            dict(plan_digest=r["context09"]["plan_digest"], schema=r["schema"], max_tokens=r["max_tokens"])
            for r in body["requests09"]
        ]
        return tid if observed == requests else None
    except (KeyError, TypeError, ValueError):
        return None


def completion(host, c, op, *, self_test, ordinal, max_tokens, home=None):
    from .host_resources import controller_identity
    from .qualification11 import same_controller

    b, event = active(c, home)
    if b is None:
        return None
    if (
        event["epoch"] != host.epoch
        or not same_controller(event["controller"], controller_identity())
        or time.time() >= b["expires_at"]
    ):
        raise ModelError("campaign_current_owner_required")
    if (
        type(max_tokens) is not int
        or not 1 <= max_tokens <= b["limits"]["max_output_tokens"]
        or type(ordinal) is not int
        or ordinal < 0
        or (self_test and ordinal != 0)
    ):
        raise ModelError("campaign_output_cap")
    from spl.personal.context_arm import VERSION, funding

    arm_scope = b.get("limits_version") == VERSION
    if arm_scope and self_test and max_tokens > 64:
        raise ModelError("campaign_output_cap")
    kind = "self_test" if self_test else "request"
    with reader(Path(b["home"]) / "personal.sqlite3") as db:
        cost = projection(db, b)
        if self_test:
            if op not in b["allowed_self_tests"]:
                raise ModelError("campaign_self_test_not_funded")
            row = db.execute(
                "SELECT result FROM context09_commands WHERE id=? AND kind='context_budget'", (op,)
            ).fetchone()
            if not row:
                raise ModelError("campaign_self_test_not_funded")
            r = json.loads(row[0])
            tid = r.get("task_id")
            key = r.get("action_key")
            funded = db.execute(
                "SELECT 1 FROM action_ledger l JOIN tasks t ON t.id=l.task_id WHERE l.task_id=? AND l.action_key=? AND l.state='reserved' AND l.active_ms>0 AND l.tokens>=64 AND t.state='running'",
                (tid, key),
            ).fetchone()
        else:
            rows = (
                []
                if arm_scope
                else db.execute(
                    "SELECT a.task_id FROM task08_actions a JOIN action_ledger l ON l.task_id=a.task_id AND l.action_key=a.action_key JOIN tasks t ON t.id=a.task_id WHERE a.kind='inference' AND a.state='reserved' AND l.state='reserved' AND l.tokens>=? AND l.active_ms>0 AND t.state='running' AND json_extract(a.body,'$.request_op')=?",
                    (max_tokens, op),
                ).fetchall()
            )
            funded = len(rows) == 1
            tid = rows[0]["task_id"] if rows else None
            if arm_scope:
                tid = funding(db, b, op, ordinal, max_tokens)
                funded = tid is not None
            if (
                not funded
                and b.get("limits_version") == "bounded-sub-envelope95-v1"
                and b.get("source", {}).get("kind") == "STAGE16_EXACT_QUALIFICATION95"
            ):
                tid = _context_sequence95(db, op, ordinal, max_tokens)
                funded = tid is not None
        if not funded or tid in b["baseline_tasks"]:
            raise ModelError("campaign_canonical_funding_required")
    rows = c.execute("SELECT kind FROM completion_intents11 WHERE trial_id=?", (b["id"],)).fetchall()
    if c.execute(
        "SELECT 1 FROM completion_intents11 WHERE trial_id=? AND operation_id=? AND kind=? AND ordinal=?",
        (b["id"], op, kind, ordinal),
    ).fetchone():
        raise ModelError("campaign_completion_already_attempted")
    if len(rows) >= b["limits"]["POST"] or (
        self_test and sum(r[0] == "self_test" for r in rows) >= b["limits"]["self_tests"]
    ):
        raise ModelError("campaign_completion_cap")
    intent = dict(
        operation_id=op,
        kind=kind,
        ordinal=ordinal,
        max_tokens=max_tokens,
        grant_digest=b["grant_digest"],
        campaign_digest=digest(b),
        task_id=tid,
        canonical_cost=cost,
        effect="completion_POST_intent_not_end",
    )
    c.execute("INSERT INTO completion_intents11 VALUES(?,?,?,?,?)", (b["id"], op, kind, ordinal, json.dumps(intent)))
    return intent
