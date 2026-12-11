"""Published exact-pair facts and explicit owner selection in the one Host journal.

No launch, model registry, allocator, client-provided evidence or ambient trial.
"""

from importlib.resources import files
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import sqlite3
import time
from spl.personal.validation import digest, new_id
from spl.personal.model_catalog import ModelError

SCOPE = "SELECTED_EXACT_PAIR11"


def migrate(c):
    c.execute(
        "CREATE TABLE parallel11_facts(id TEXT PRIMARY KEY,digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))"
    )
    c.execute(
        "CREATE TABLE parallel11_selection(id INTEGER PRIMARY KEY CHECK(id=1),revision INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))"
    )
    c.execute(
        "CREATE TABLE parallel11_operations(id TEXT PRIMARY KEY,digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))"
    )
    c.execute("CREATE TABLE parallel11_previews(id TEXT PRIMARY KEY,body TEXT NOT NULL CHECK(json_valid(body)))")
    c.execute("CREATE TABLE parallel11_revocations(id TEXT PRIMARY KEY,body TEXT NOT NULL CHECK(json_valid(body)))")
    for table in ("parallel11_facts", "parallel11_operations", "parallel11_revocations"):
        for verb in ("UPDATE", "DELETE"):
            c.execute(
                f"CREATE TRIGGER {table}_{verb} BEFORE {verb} ON {table} BEGIN SELECT RAISE(ABORT,'immutable parallel11 evidence'); END"
            )
    from .scoped_campaign11 import migrate as campaign_migrate

    campaign_migrate(c)
    c.execute("INSERT INTO parallel11_selection VALUES(1,0,?)", (json.dumps(dict(profile_id=None, actor=None)),))


def published():
    p = files("spl.personal").joinpath("parallel-profile11.json")
    return json.loads(p.read_text())


def _code_compatibility(want):
    root = Path(__file__).resolve().parents[1]
    return all(hashlib.sha256((root / name).read_bytes()).hexdigest() == sha for name, sha in json.loads(want).items())


def install(host):
    """Only trusted installed package publishes facts. API never accepts this DTO."""
    value = published()
    body = json.dumps(value, sort_keys=True)
    hashed = digest(value)
    if (
        value.get("schema_version") != 1
        or value.get("source_review") != "Review83"
        or value.get("qualification") != "ACCEPTED_COMPOSITE_COMPONENTS"
        or len(value.get("members", [])) != 2
        or len({m["weights_sha256"] for m in value["members"]}) != 2
    ):
        raise ModelError("parallel_published_profile_invalid")
    with host.transaction() as c:
        row = c.execute("SELECT digest FROM parallel11_facts WHERE id=?", (value["id"],)).fetchone()
        if row and row[0] != hashed:
            raise ModelError("parallel_published_profile_conflict")
        if not row:
            c.execute("INSERT INTO parallel11_facts VALUES(?,?,?)", (value["id"], hashed, body))


ACTOR_KEYS = ("home", "installation_id", "project_id", "owner_id")


def same_actor(a, b):
    return a is not None and b is not None and all(a.get(k) == b.get(k) for k in ACTOR_KEYS)


def state(c):
    row = c.execute("SELECT *FROM parallel11_selection WHERE id=1").fetchone()
    return dict(revision=row["revision"], **json.loads(row["body"]))


def fact(c, profile):
    r = c.execute("SELECT *FROM parallel11_facts WHERE id=?", (profile,)).fetchone()
    if not r:
        raise ModelError("parallel_profile_unavailable")
    body = json.loads(r["body"])
    if digest(body) != r["digest"]:
        raise ModelError("parallel_evidence_changed")
    return body, r["digest"]


def applicability(host, c, f):
    from spl.personal.model_assessment import hardware_v2
    from .resource_modes import current

    if c.execute("SELECT 1 FROM parallel11_revocations WHERE id=?", (f["id"],)).fetchone():
        return "profile_revoked"
    if f != published():
        return "profile_publication_changed"
    if not _code_compatibility(json.dumps(f["implementation"], sort_keys=True)):
        return "implementation_changed"
    if hardware_v2()["fingerprint"] != f["hardware"]:
        return "hardware_changed"
    if digest(current(host, c)) != f["resource_profile_digest"]:
        return "execution_profile_changed"
    return None


def selected(host, c):
    s = state(c)
    if not s["profile_id"]:
        return None
    f, h = fact(c, s["profile_id"])
    if applicability(host, c, f):
        return None
    return dict(
        id=f["id"],
        profile_id=f["id"],
        qualification_digest=h,
        selection_revision=s["revision"],
        actor=s["actor"],
        members=f["members"],
        scope=SCOPE,
        root=str(host.root),
        authority_id=host.authority_id,
        epoch=host.epoch,
        grant_digest=h,
        implementation_digest=digest(f["implementation"]),
        limits=f["limits"],
    )


def ordinary(host, c, meta):
    body = selected(host, c)
    if body is None:
        return None
    actor = body["actor"]
    scope = meta.get("scope")
    if scope not in ("personal:" + actor["installation_id"], "personal07:" + actor["installation_id"]):
        return None
    model = meta.get("model")
    if model is not None and not any(all(m.get(k) == v for k, v in model.items()) for m in body["members"]):
        return None
    return body


def task_member(host, c, task_id, body):
    """Read immutable committed canonical plan under Host fence, no second writer.

    Only existing bounded Task08 plans qualify; no arbitrary Task ID/client claim.
    """
    actor = body["actor"]
    p = Path(actor["home"]) / "personal.sqlite3"
    if not p.is_absolute() or p.is_symlink() or p.parent != Path(actor["home"]):
        return False
    db = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        row = db.execute(
            "SELECT t.*,w.plan FROM tasks t JOIN task08_work w ON w.task_id=t.id WHERE t.id=?", (task_id,)
        ).fetchone()
        if not row or row["state"] not in {"queued", "running", "waiting_resources"}:
            return False
        from spl.personal.validation import timestamp, utc_now

        if (
            db.execute("SELECT 1 FROM holds WHERE task_id=? AND resolved=0", (task_id,)).fetchone()
            or db.execute("SELECT 1 FROM task_events WHERE task_id=? AND kind='cancel_intent'", (task_id,)).fetchone()
            or timestamp(utc_now()) >= timestamp(json.loads(row["budget"])["wall_deadline"])
        ):
            return False
        for grant in db.execute("SELECT body FROM grants WHERE task_id=?", (task_id,)):
            g = json.loads(grant[0])
            if g["revoked"] or timestamp(utc_now()) >= timestamp(g["expires_at"]):
                return False
            ref = g.get("parent_authorization_ref")
            if ref:
                a = db.execute(
                    "SELECT a.body,a.revision current_revision FROM authorizations a JOIN authorization_current x ON x.id=a.id AND x.revision=a.revision WHERE a.id=?",
                    (ref["id"],),
                ).fetchone()
                if not a or a["current_revision"] != ref["revision"]:
                    return False
                a = json.loads(a["body"])
                if a["revoked"] or not timestamp(a["issued_at"]) <= timestamp(utc_now()) < timestamp(a["expires_at"]):
                    return False
        plan = json.loads(row["plan"])
        ctx = db.execute("SELECT body FROM contexts WHERE digest=?", (row["context_digest"],)).fetchone()
        if not ctx:
            return False
        ctx = json.loads(ctx[0])
        entry = plan.get("entry")
        pin = ctx.get("model_pin") or {}
        if (
            plan.get("context") != ctx
            or plan.get("profile_digest") != actor.get("task_profile_digest")
            or plan.get("route") not in {"answer", "bounded_agent", "deterministic"}
            or ctx.get("object_version_ids") != plan.get("snapshot", {}).get("context", {}).get("object_version_ids")
        ):
            return False
        if plan["route"] == "deterministic":
            return entry is None and ctx.get("model_pin") is None
        if not isinstance(entry, dict) or not entry.get("technical"):
            return False
        ident = entry["technical"]["identity"]
        return (
            any(
                m["profile_id"] == entry["id"]
                and m["profile_revision"] == entry["revision"]
                and m["technical_digest"] == digest(entry["technical"])
                and m["settings_digest"] == digest(entry["technical"]["settings"])
                for m in body["members"]
            )
            and all(pin.get(k) == ident[k] for k in ("id", "revision", "artifact_sha256", "runtime_digest"))
            and ctx.get("object_version_ids") == plan.get("snapshot", {}).get("context", {}).get("object_version_ids")
        )
    finally:
        db.close()


def tool_wait_member(host, c, row):
    """Only the canonical pre-dispatch Task08 marker can donate its queue position."""
    body = selected(host, c)
    if body is None:
        return False
    consumer = json.loads(row["consumer"] or "{}")
    tid = consumer.get("task_id")
    request = consumer.get("body")
    if (
        set(consumer) != {"task_id", "body", "retry"}
        or consumer["retry"] is not False
        or not isinstance(request, dict)
        or set(request) != {"expected_revision", "capability_version", "profile_digest"}
        or type(request["capability_version"]) is not int
        or request["capability_version"] != 2
        or type(request["expected_revision"]) is not int
        or request["expected_revision"] < 1
        or request["profile_digest"] != body["actor"].get("task_profile_digest")
        or not task_member(host, c, tid, body)
    ):
        return False
    base = "personal:" + tid + ":initial"
    if row["key"] not in (base, base + ":" + digest(consumer)[:16]):
        return False
    from .scoped_campaign11 import reader

    with reader(Path(body["actor"]["home"]) / "personal.sqlite3") as db:
        t = db.execute(
            "SELECT t.revision,t.context_digest,g.id AS grant_id FROM tasks t JOIN grants g ON g.task_id=t.id WHERE t.id=?",
            (tid,),
        ).fetchone()
        if (
            t is None
            or request["expected_revision"] > t["revision"]
            or db.execute("SELECT 1 FROM dispatches WHERE task_id=?", (tid,)).fetchone()
        ):
            return False
        actions = db.execute(
            "SELECT a.action_key,a.body,l.tokens,l.active_ms,l.actual_tokens,l.actual_ms FROM task08_actions a JOIN action_ledger l ON l.task_id=a.task_id AND l.action_key=a.action_key WHERE a.task_id=? AND a.kind='tool'AND a.state='reserved'AND l.state='reserved'",
            (tid,),
        ).fetchall()
        if len(actions) != 1:
            return False
        a = actions[0]
        outbox = db.execute(
            "SELECT payload FROM outbox WHERE task_id=? AND action_key=?", (tid, a["action_key"])
        ).fetchall()
        return (
            json.loads(a["body"]) == dict(profile_digest=request["profile_digest"], target="task:" + tid)
            and a["tokens"] == 0
            and a["active_ms"] == 0
            and a["actual_tokens"] is None
            and a["actual_ms"] is None
            and len(outbox) == 1
            and json.loads(outbox[0]["payload"])
            == dict(kind="admission_plan", context_digest=t["context_digest"], grant_id=t["grant_id"])
        )


def attach(host, c, meta, consumer):
    body = ordinary(host, c, meta)
    if body is None:
        return
    role = meta["role"]
    task = (consumer or {}).get("task_id")
    if role in {"task", "tool"}:
        if task is None or not task_member(host, c, task, body):
            return
    if role in {"residency", "request"} and meta.get("model") is None:
        return
    meta["parallel11"] = dict(id=body["id"], digest=body["qualification_digest"], revision=body["selection_revision"])


def applicable(host, c, meta, key=None):
    body = ordinary(host, c, meta)
    proof = meta.get("parallel11")
    if body is None or proof != dict(
        id=body["id"], digest=body["qualification_digest"], revision=body["selection_revision"]
    ):
        return False
    if meta["role"] in {"task", "tool"} and not task_member(host, c, meta.get("task_id"), body):
        return False
    return True


def busy(c, actor=None):
    if (
        c.execute(
            "SELECT 1 FROM allocations WHERE (state IN('queued','reserved','preparing','starting','active','draining','quarantined') OR uncertainty IS NOT NULL) AND json_extract(demand,'$.resource_class')!='retained_storage' LIMIT 1"
        ).fetchone()
        is not None
        or c.execute("SELECT 1 FROM file_io WHERE state!='ended' LIMIT 1").fetchone() is not None
    ):
        return True
    # Before the first Host turn a committed canonical Task is already queued.
    # Inspect both the selected owner and requester, without a second writer.
    from .scoped_campaign11 import reader

    owners = [a for a in (state(c).get("actor"), actor) if a is not None]
    for home in {a["home"] for a in owners}:
        with reader(Path(home) / "personal.sqlite3") as db:
            if db.execute(
                "SELECT 1 FROM tasks WHERE state IN('queued','running','waiting_resources','cancel_requested') OR(state='needs_review'AND EXISTS(SELECT 1 FROM holds WHERE holds.task_id=tasks.id AND resolved=0)) LIMIT 1"
            ).fetchone():
                return True
            if db.execute(
                "SELECT 1 FROM runtime07_operations WHERE state NOT IN('completed','failed','cancelled','unavailable','paused') AND(state!='unknown'OR json_extract(result,'$.host_end.state')='unknown'OR json_extract(result,'$.transport_end.state')='unknown'OR EXISTS(SELECT 1 FROM runtime11_slots WHERE operation_id=runtime07_operations.id)) LIMIT 1"
            ).fetchone():
                return True
    return False


def view(host, actor):
    with host.transaction() as c:
        s = state(c)
        items = []
        for row in c.execute("SELECT *FROM parallel11_facts"):
            f, h = fact(c, row["id"])
            why = applicability(host, c, f)
            limits = host._policy(c)["limits"]
            minimum = f["minimum_policy"]
            fit = all(limits[k] >= v for k, v in minimum.items())
            items.append(
                dict(
                    id=f["id"],
                    name=f["name"],
                    qualification=f["qualification"],
                    source_review=f["source_review"],
                    composite=True,
                    members=[
                        {k: m[k] for k in ("profile_id", "profile_revision", "name", "weights_sha256")}
                        for m in f["members"]
                    ],
                    limits=f["limits"],
                    control_reserve=f["control_reserve"],
                    applicable=why is None,
                    reason=why,
                    current_cap_fit=fit,
                    current_cap_reason=None if fit else "current_policy_below_pair_envelope",
                    minimum_policy=minimum,
                    evidence_digest=h,
                )
            )
        return dict(
            schema_version=1,
            revision=s["revision"],
            selected=s["profile_id"],
            selection_owned=s["actor"] is None or same_actor(s["actor"], actor),
            profiles=items,
            busy=busy(c, actor),
            readiness="read_runtime_generations_separately",
            guarantee="native_admission_monitoring_no_os_hard_caps",
            quality_effect="none",
            Auto="OFF",
        )


def preview(host, actor, body):
    if (
        not isinstance(body, dict)
        or set(body) != {"schema_version", "expected_revision", "action", "profile_id"}
        or type(body["schema_version"]) is not int
        or body["schema_version"] != 1
        or type(body["expected_revision"]) is not int
        or body["expected_revision"] < 0
        or not isinstance(body["action"], str)
        or body["action"] not in {"select", "serial", "revoke"}
        or not (
            body["profile_id"] is None or isinstance(body["profile_id"], str) and 1 <= len(body["profile_id"]) <= 160
        )
    ):
        raise ModelError("parallel_invalid_schema")
    with host.transaction() as c:
        s = state(c)
        if s["revision"] != body["expected_revision"]:
            raise ModelError("revision_conflict")
        if s["actor"] is not None and not same_actor(s["actor"], actor):
            raise ModelError("parallel_selection_owned_elsewhere")
        f, h = fact(c, body["profile_id"]) if body["profile_id"] is not None else (None, None)
        if body["action"] != "serial" and f is None or body["action"] == "serial" and body["profile_id"] is not None:
            raise ModelError("parallel_invalid_schema")
        why = applicability(host, c, f) if body["action"] == "select" else None
        reason = why or ("parallel_busy_cancel_unload_reconcile_first" if busy(c, actor) else None)
        value = dict(
            schema_version=1,
            preview_id=new_id(),
            authority_id=host.authority_id,
            epoch=host.epoch,
            actor=actor,
            selection_revision=s["revision"],
            action=body["action"],
            profile_id=body["profile_id"],
            qualification_digest=h,
            blocked_reason=reason,
            expires_at=time.time() + 300,
        )
        value["preview_digest"] = digest(value)
        c.execute("DELETE FROM parallel11_previews WHERE json_extract(body,'$.expires_at')<?", (time.time(),))
        c.execute("INSERT INTO parallel11_previews VALUES(?,?)", (value["preview_id"], json.dumps(value)))
        return value


def commit(host, actor, body):
    if (
        not isinstance(body, dict)
        or set(body) != {"schema_version", "operation_id", "preview_id", "preview_digest", "expected_revision"}
        or type(body["schema_version"]) is not int
        or body["schema_version"] != 1
        or type(body["expected_revision"]) is not int
        or body["expected_revision"] < 0
        or not isinstance(body["preview_id"], str)
        or not isinstance(body["preview_digest"], str)
        or len(body["preview_digest"]) != 64
    ):
        raise ModelError("parallel_invalid_schema")
    from spl.personal.validation import validate

    validate("personal_id", body["operation_id"])
    hashed = digest(dict(body=body, actor=actor))
    with host.transaction() as c:
        op = c.execute("SELECT *FROM parallel11_operations WHERE id=?", (body["operation_id"],)).fetchone()
        if op:
            if op["digest"] != hashed:
                raise ModelError("idempotency_conflict")
            return json.loads(op["body"])
        r = c.execute("SELECT body FROM parallel11_previews WHERE id=?", (body["preview_id"],)).fetchone()
        if not r:
            raise ModelError("parallel_preview_missing")
        p = json.loads(r[0])
        s = state(c)
        if (
            p["actor"] != actor
            or p["authority_id"] != host.authority_id
            or p["epoch"] != host.epoch
            or p["preview_digest"] != body["preview_digest"]
            or p["expires_at"] < time.time()
            or s["revision"] != p["selection_revision"]
            or s["revision"] != body["expected_revision"]
        ):
            raise ModelError("parallel_preview_stale")
        if p["blocked_reason"] or busy(c, actor):
            raise ModelError(p["blocked_reason"] or "parallel_busy_cancel_unload_reconcile_first")
        if s["actor"] is not None and not same_actor(s["actor"], actor):
            raise ModelError("parallel_selection_owned_elsewhere")
        if p["profile_id"]:
            f, h = fact(c, p["profile_id"])
            if h != p["qualification_digest"]:
                raise ModelError("parallel_profile_changed")
            if p["action"] == "select":
                why = applicability(host, c, f)
                if why:
                    raise ModelError(why)
        if p["action"] == "revoke":
            c.execute(
                "INSERT OR IGNORE INTO parallel11_revocations VALUES(?,?)",
                (p["profile_id"], json.dumps(dict(actor=actor, operation_id=body["operation_id"]))),
            )
        choice = p["profile_id"] if p["action"] == "select" else None
        revision = s["revision"] + 1
        c.execute(
            "UPDATE parallel11_selection SET revision=?,body=? WHERE id=1",
            (revision, json.dumps(dict(profile_id=choice, actor=actor if choice else None))),
        )
        result = dict(
            schema_version=1,
            actor=actor,
            operation_id=body["operation_id"],
            revision=revision,
            selected=choice,
            action=p["action"],
            models_started=False,
            policy_changed=False,
        )
        c.execute("INSERT INTO parallel11_operations VALUES(?,?,?)", (body["operation_id"], hashed, json.dumps(result)))
        return result


def operation(host, actor, op):
    with host.transaction() as c:
        row = c.execute("SELECT body FROM parallel11_operations WHERE id=?", (op,)).fetchone()
        if not row:
            raise ModelError("receipt_pending")
        result = json.loads(row[0])
        if not same_actor(result["actor"], actor):
            raise ModelError("parallel_selection_owned_elsewhere")
        return result
