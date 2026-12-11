"""Private owner-scoped exact-pair trial on the existing Host writer.

No HTTP/SDK selector, public flag, allocator, registry or alternate launcher.
Durable scope is immutable; an in-process capability proves its current owner.
"""

import json
import time
from contextlib import contextmanager
from contextvars import ContextVar
from spl.personal.validation import digest
from spl.personal.errors import PersonalError, ErrorCode

_TRIAL = ContextVar("owned_exact_pair_trial11", default=None)
CONTROLLER_KEYS = ("pid", "start", "pgid", "command", "boot")


def same_controller(a, b):
    return all(a.get(k) == b.get(k) for k in CONTROLLER_KEYS)


def migrate(c):
    c.execute(
        "CREATE TABLE qualification11_trials(id TEXT PRIMARY KEY,digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))"
    )
    for verb in ("UPDATE", "DELETE"):
        c.execute(
            f"CREATE TRIGGER qualification11_trials_{verb} BEFORE {verb} ON qualification11_trials BEGIN SELECT RAISE(ABORT,'immutable exact trial11'); END"
        )


def migrate_completions(c):
    c.execute(
        "CREATE TABLE completion_intents11(trial_id TEXT NOT NULL REFERENCES qualification11_trials(id),operation_id TEXT NOT NULL,kind TEXT NOT NULL,ordinal INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),PRIMARY KEY(trial_id,operation_id,kind,ordinal))"
    )
    for verb in ("UPDATE", "DELETE"):
        c.execute(
            f"CREATE TRIGGER completion_intents11_{verb} BEFORE {verb} ON completion_intents11 BEGIN SELECT RAISE(ABORT,'immutable completion intent11'); END"
        )


def completion(host, op, *, self_test=False, ordinal=0, max_tokens=64, store=None):
    """Atomic finite trial POST intent, including lost/failed/unknown attempts."""
    from spl.personal.model_catalog import ModelError

    with host.transaction() as c:
        from .scoped_campaign11 import completion as campaign_completion

        intent = campaign_completion(
            host,
            c,
            op,
            self_test=self_test,
            ordinal=ordinal,
            max_tokens=max_tokens,
            home=store.home if store is not None else None,
        )
        if intent is not None:
            return intent
        body = current(host, c)
        if body is None or body.get("scope") == "SELECTED_EXACT_PAIR11":
            return None
        if type(max_tokens) is not int or not 1 <= max_tokens <= 64:
            raise ModelError("exact_trial_output_cap")
        if type(ordinal) is not int or ordinal < 0:
            raise ModelError("exact_trial_completion_scope")
        kind = "self_test" if self_test else "request"
        rows = c.execute(
            "SELECT i.kind FROM completion_intents11 i JOIN qualification11_trials t ON t.id=i.trial_id WHERE json_extract(t.body,'$.grant_digest')=?",
            (body["grant_digest"],),
        ).fetchall()
        if len(rows) >= 16 or (self_test and sum(r[0] == "self_test" for r in rows) >= 4):
            raise ModelError("exact_trial_completion_cap")
        if c.execute(
            "SELECT 1 FROM completion_intents11 i JOIN qualification11_trials t ON t.id=i.trial_id WHERE json_extract(t.body,'$.grant_digest')=? AND i.operation_id=? AND i.kind=? AND i.ordinal=?",
            (body["grant_digest"], op, kind, ordinal),
        ).fetchone():
            raise ModelError("exact_trial_completion_already_attempted")
        intent = dict(
            operation_id=op,
            kind=kind,
            ordinal=ordinal,
            max_tokens=max_tokens,
            trial_digest=digest(body),
            grant_digest=body["grant_digest"],
            effect="completion_POST_intent_not_end",
        )
        c.execute(
            "INSERT INTO completion_intents11 VALUES(?,?,?,?,?)", (body["id"], op, kind, ordinal, json.dumps(intent))
        )
        return intent


def enrol(host, body):
    """Called by the trusted operator after its grant/PRE_ACTUAL; no effects."""
    from .host_resources import controller_identity

    wanted = {
        "id",
        "authority_id",
        "epoch",
        "grant_digest",
        "implementation_digest",
        "members",
        "tasks",
        "operations",
        "expires_at",
    }
    if (
        set(body) != wanted
        or body["authority_id"] != host.authority_id
        or body["epoch"] != host.epoch
        or len(body["grant_digest"]) != 64
        or len(body["implementation_digest"]) != 64
        or not time.time() < body["expires_at"] <= time.time() + 14400
    ):
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    members = body["members"]
    if (
        not isinstance(members, list)
        or len(members) != 2
        or any(
            set(m)
            != {
                "profile_id",
                "profile_revision",
                "technical_digest",
                "tuple_digest",
                "weights_sha256",
                "runtime_digest",
                "settings_digest",
            }
            for m in members
        )
    ):
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    if (
        len({m["profile_id"] for m in members}) != 2
        or len({m["weights_sha256"] for m in members}) != 2
        or len({m["runtime_digest"] for m in members}) != 1
    ):
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    if (
        not 1 <= len(body["tasks"]) <= 24
        or len(set(body["tasks"])) != len(body["tasks"])
        or not 1 <= len(body["operations"]) <= 100
        or len(set(body["operations"])) != len(body["operations"])
    ):
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    value = {
        **body,
        "controller": controller_identity(),
        "root": str(host.root),
        "public_enabled": False,
        "scope": "OWNER_EXACT_PAIR_TRIAL11",
    }
    hashed = digest(value)
    with host.transaction() as c:
        row = c.execute("SELECT digest FROM qualification11_trials WHERE id=?", (body["id"],)).fetchone()
        if row and row[0] != hashed:
            raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
        if not row:
            c.execute("INSERT INTO qualification11_trials VALUES(?,?,?)", (body["id"], hashed, json.dumps(value)))
    return dict(id=body["id"], digest=hashed)


def current(host, c=None):
    proof = _TRIAL.get()
    if proof is None:
        if c is None:
            with host.transaction() as conn:
                return current(host, conn)
        from .parallel_profiles11 import selected

        return selected(host, c)
    if c is None:
        with host.transaction() as conn:
            return current(host, conn)
    from .host_resources import controller_identity

    row = c.execute("SELECT * FROM qualification11_trials WHERE id=?", (proof["id"],)).fetchone()
    if row is None or row["digest"] != proof["digest"]:
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    body = json.loads(row["body"])
    if (
        digest(body) != row["digest"]
        or body["root"] != str(host.root)
        or body["authority_id"] != host.authority_id
        or body["epoch"] != host.epoch
        or not same_controller(body["controller"], controller_identity())
        or time.time() >= body["expires_at"]
    ):
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    return body


@contextmanager
def trial(host, proof):
    token = _TRIAL.set(dict(proof))
    try:
        current(host)
        yield
    finally:
        _TRIAL.reset(token)


def weights_sha25611(entry):
    # Bundle identity also includes executable/dependencies. Two bundles may
    # still contain the same weights; that is not an exact two-model pair.
    rows = [f for f in entry["technical"]["files"] if "weights" in f["roles"]]
    if len(rows) != 1:
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    return rows[0]["sha256"]


def member(host, entry, exact, op, store=None):
    body = current(host)
    if body is None:
        return None
    from spl.personal.inference import InferenceService

    group = InferenceService._group11(entry)
    found = next(
        (
            m
            for m in body["members"]
            if all(m[k] == v for k, v in group.items())
            and m["tuple_digest"] == exact["digest"]
            and m["settings_digest"] == digest(entry["technical"]["settings"])
            and m["weights_sha256"] == weights_sha25611(entry)
            and m["runtime_digest"] == entry["technical"]["identity"]["runtime_digest"]
        ),
        None,
    )
    if body.get("scope") == "SELECTED_EXACT_PAIR11":
        allowed = (
            store is not None
            and str(store.home) == body["actor"]["home"]
            and store.installation_id == body["actor"]["installation_id"]
        )
    else:
        allowed = op in body["operations"] or (store is not None and canonical_member11(store, entry, op, body))
    if found is None or not allowed:
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    return body


def canonical_member11(store, entry, op, body):
    """Re-read funded canonical intent under its store fence, including pre-GO."""
    with store.transaction() as c:
        rows = c.execute(
            "SELECT a.task_id,a.body,a.action_key,l.state,w.plan,t.snapshot,t.context_digest FROM task08_actions a JOIN action_ledger l ON l.task_id=a.task_id AND l.action_key=a.action_key JOIN tasks t ON t.id=a.task_id JOIN task08_work w ON w.task_id=a.task_id WHERE a.kind='inference' AND a.state='reserved' AND l.state='reserved' AND t.state='running' AND (json_extract(a.body,'$.load_op')=? OR json_extract(a.body,'$.request_op')=?)",
            (op, op),
        ).fetchall()
        if len(rows) != 1:
            return False
        if body.get("scope") == "SELECTED_EXACT_PAIR11":
            if (
                str(store.home) != body["actor"]["home"]
                or store.installation_id != body["actor"]["installation_id"]
                or json.loads(rows[0]["plan"])["profile_digest"] != body["actor"].get("task_profile_digest")
            ):
                return False
        elif rows[0]["task_id"] not in body["tasks"]:
            return False
        plan = json.loads(rows[0]["plan"])
        context = json.loads(
            c.execute("SELECT body FROM contexts WHERE digest=?", (rows[0]["context_digest"],)).fetchone()[0]
        )
        identity = entry["technical"]["identity"]
        pin = context.get("model_pin") or {}
        if (
            plan.get("entry") != entry
            or plan.get("context") != context
            or not all(pin.get(k) == identity[k] for k in ("id", "revision", "artifact_sha256", "runtime_digest"))
        ):
            return False
        store._start_guards(c, store._task_row(c, rows[0]["task_id"]))
        return True


def attach(host, c, meta, consumer):
    body = current(host, c)
    if body is None:
        return
    if body.get("scope") == "SELECTED_EXACT_PAIR11":
        from .parallel_profiles11 import attach as attach_selected

        attach_selected(host, c, meta, consumer)
        return
    model = meta.get("model")
    task = (consumer or {}).get("task_id")
    if model is not None and not any(all(m[k] == v for k, v in model.items()) for m in body["members"]):
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    if task is not None and task not in body["tasks"]:
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    if meta["role"] in {"task", "tool"} and task is None:
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    if meta["role"] in {"residency", "request"} and model is None:
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    meta["trial11"] = dict(id=body["id"], digest=digest(body))


def applicable(host, c, meta, key=None):
    if meta.get("parallel11") is not None:
        from .parallel_profiles11 import applicable as selected_applicable

        return selected_applicable(host, c, meta, key)
    proof = meta.get("trial11")
    if proof is None:
        return False
    body = current(host, c)
    if body is not None:
        return proof == dict(id=body["id"], digest=digest(body))
    # A supervisor receives no ambient trial capability. Its only wider start
    # right is the exact already-funded tool row whose ready/GO preparation
    # witness the existing Host fence bound to this process.
    if meta.get("role") != "tool" or key is None:
        return False
    from .host_resources import controller_identity, alive, controller_live

    row = c.execute("SELECT digest,body FROM qualification11_trials WHERE id=?", (proof["id"],)).fetchone()
    if row is None or row["digest"] != proof["digest"]:
        return False
    body = json.loads(row["body"])
    if (
        digest(body) != row["digest"]
        or body["root"] != str(host.root)
        or body["authority_id"] != host.authority_id
        or body["epoch"] != host.epoch
        or time.time() >= body["expires_at"]
        or not controller_live(body["controller"])
    ):
        return False
    if meta.get("task_id") not in body["tasks"]:
        return False
    now = controller_identity()
    rows = c.execute(
        "SELECT * FROM allocations WHERE key=? AND epoch=? AND state IN('reserved','preparing','starting','active') AND prep IS NOT NULL AND uncertainty IS NULL",
        (key, host.epoch),
    ).fetchall()
    for allocation in rows:
        saved = json.loads(allocation["admission11"] or "{}")
        consumer = json.loads(allocation["consumer"] or "{}")
        witness = json.loads(allocation["prep"])
        if (
            {k: v for k, v in saved.items() if k != "scope"} == {k: v for k, v in meta.items() if k != "scope"}
            and allocation["scope"] == meta.get("scope")
            and saved.get("trial11") == proof
            and saved.get("role") == "tool"
            and consumer.get("task_id") == meta.get("task_id")
            and allocation["link"]
            and same_controller(witness, now)
            and alive(witness)
        ):
            return True
    return False
