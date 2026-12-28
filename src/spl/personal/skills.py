"""Optional installation-local manual references, separate from Agent definitions."""
import json
import os
from spl.fleet.inference import has_request

from .local_python.service import PythonFailure, operation_id
from .validation import digest, new_id


def enabled():
    return os.environ.get("SPL_MANUAL_SKILLS") == "1"


def denied():
    raise PythonFailure("skill_changed", 409, "The reference is unavailable or changed. Review it again.")


def invalid():
    raise PythonFailure("skill_invalid", 422, "Check the reference version, requirements and Agent.")


def identity(owner):
    return [owner.store.installation_id, owner.store.project_id, owner.store.owner_id]


def read_verified(owner, db, key):
    if type(key) is not str:
        invalid()
    row = db.execute("SELECT * FROM skill_versions WHERE id=?", (key,)).fetchone()
    if row is None or row["snapshot"] is None:
        denied()
    doc = json.loads(row["snapshot"])
    if (doc.get("profile") != 1 or digest([identity(owner), doc]) != row["fingerprint"]):
        denied()
    return dict(doc, id=key, family=row["family"], version=row["version"], revision=row["revision"],
                state=row["state"], fingerprint=row["fingerprint"])


def candidates(owner, agent):
    if not enabled():
        return []
    with owner.transaction() as db:
        rows = db.execute("""SELECT v.id,b.revision FROM skill_bindings b JOIN skill_versions v ON v.id=b.skill
            WHERE b.agent=? AND b.installation=? AND b.mode='manual' AND v.state='reviewed'""",
            (agent, owner.store.installation_id)).fetchall()
        return [dict(id=row[0], revision=row[1], fingerprint=read_verified(owner, db, row[0])["fingerprint"])
                for row in rows]


def catalog(owner, *, include_intents=True):
    with owner.transaction() as db:
        rows = db.execute("SELECT id FROM skill_versions WHERE snapshot IS NOT NULL ORDER BY rowid DESC").fetchall()
        items = []
        for row in rows:
            item = read_verified(owner, db, row[0])
            item.pop("body")
            item["bindings"] = [dict(b) for b in db.execute(
                "SELECT agent,revision,mode FROM skill_bindings WHERE skill=? AND installation=?",
                (row[0], owner.store.installation_id))]
            items.append(item)
        from .workload_limits import current
        result = dict(enabled=enabled(), items=items, prompt_bytes=current(owner.service)["request_bytes"] // 2)
        if include_intents:
            from .skill_intents import latest
            result.update(intent_version=1, intents=latest(owner, db))
        return result


def inspect(owner, key):
    import difflib
    with owner.transaction() as db:
        doc = read_verified(owner, db, key)
        previous = db.execute("""SELECT id FROM skill_versions WHERE family=? AND version<?
            AND snapshot IS NOT NULL ORDER BY version DESC LIMIT 1""", (doc["family"], doc["version"])).fetchone()
        if previous:
            old = read_verified(owner, db, previous[0])
            def lines(item):
                return [json.dumps(item["fields"], ensure_ascii=False, sort_keys=True)] + item["body"].splitlines()
            doc["changes"] = "\n".join(difflib.unified_diff(lines(old), lines(doc), lineterm=""))
            if not doc["changes"] and doc["source_digest"] != old["source_digest"]:
                doc["changes"] = "format_only"
        return doc


def require(values, names):
    if type(values) is not dict or set(values) != set(names.split()):
        invalid()


def command(owner, values):
    owner.service.local_python._mutation()
    if type(values) is not dict or type(values.get("action")) is not str:
        invalid()
    action = values["action"]
    operation_id(values.get("operation_id"))
    if not enabled() and action not in ("pause", "revoke", "delete"):
        denied()
    if action == "import":
        require(values, "operation_id action folder")
        if type(values["folder"]) is not str:
            invalid()
    else:
        require(values, "operation_id action id revision" + (" agent" if action in ("bind", "pause") else ""))
        if type(values["revision"]) is not int:
            invalid()
    key = values["operation_id"]
    signature = digest([identity(owner), values])

    def prior(db):
        row = db.execute("SELECT fingerprint,receipt FROM skill_commands WHERE id=?", (key,)).fetchone()
        if row and row[0] != signature:
            raise PythonFailure("idempotency_conflict", 409, "This operation ID was already used.")
        return json.loads(row[1]) if row else None

    if action == "import":
        from .skill_import import snapshot
        with owner.transaction() as db:
            old = prior(db)
            if old:
                return old
        doc = snapshot(values["folder"])
    with owner.lock, owner.transaction() as db:
        old = prior(db)
        if old:
            return old
        if action == "import":
            family = digest([identity(owner), os.path.normpath(values["folder"])])
            pin = digest([identity(owner), doc])
            found = db.execute("""SELECT id,revision FROM skill_versions WHERE family=? AND fingerprint=?
                AND snapshot IS NOT NULL ORDER BY version DESC LIMIT 1""", (family, pin)).fetchone()
            if found:
                result = dict(id=found[0], revision=found[1])
            else:
                if db.execute("SELECT count(*) FROM skill_versions WHERE snapshot IS NOT NULL").fetchone()[0] >= 64:
                    raise PythonFailure("skill_limit", 409, "Remove an old reference before adding another.")
                version = db.execute("SELECT COALESCE(max(version),0)+1 FROM skill_versions WHERE family=?", (family,)).fetchone()[0]
                result = dict(id=new_id(), revision=1)
                db.execute("""INSERT INTO skill_versions VALUES(?,?,?,?,?,1,'proposed')""",
                           (result["id"], family, version, pin, json.dumps(doc, ensure_ascii=False)))
        else:
            doc = read_verified(owner, db, values["id"])
            if doc["revision"] != values["revision"]:
                # Binding revisions are globally monotonic within one immutable
                # snapshot. A stale catalogue may pause only the exact pair it saw.
                if action != "pause" or type(values["agent"]) is not str or not db.execute(
                    """SELECT 1 FROM skill_bindings WHERE skill=? AND agent=? AND installation=?
                       AND revision=? AND mode='manual'""",
                    (doc["id"], values["agent"], owner.store.installation_id, values["revision"])
                ).fetchone():
                    denied()
            state = doc["state"]
            version = doc["revision"] + 1
            if action == "approve" and state == "proposed" and not doc["requirements"]:
                state = "reviewed"
            elif action in ("bind", "pause") and state == "reviewed":
                agent = values["agent"]
                if type(agent) is not str:
                    invalid()
                if action == "bind":
                    a = owner.get(agent, db)
                    if a["id"] != agent or a["state"] != "approved" or a.get("hub_origin"):
                        denied()
                elif not db.execute("""SELECT 1 FROM skill_bindings WHERE skill=? AND agent=?
                                     AND installation=? AND mode='manual'""",
                                    (doc["id"], agent, owner.store.installation_id)).fetchone():
                    denied()
                db.execute("""INSERT INTO skill_bindings VALUES(?,?,?,?,?)
                    ON CONFLICT(skill,agent) DO UPDATE SET revision=excluded.revision,mode=excluded.mode""",
                    (doc["id"], agent, owner.store.installation_id, version, "manual" if action == "bind" else "paused"))
            elif action == "delete" or action == "revoke" and state != "revoked":
                state = "deleted" if action == "delete" else "revoked"
                db.execute("DELETE FROM skill_bindings WHERE skill=?", (doc["id"],))
            else:
                invalid()
            db.execute("""UPDATE skill_versions SET state=?,revision=?,
                          snapshot=CASE WHEN ?='deleted' THEN NULL ELSE snapshot END WHERE id=?""",
                       (state, version, state, doc["id"]))
            result = dict(id=doc["id"], revision=version)
        db.execute("INSERT INTO skill_commands VALUES(?,?,?)", (key, signature, json.dumps(result)))
        return result


def active(owner, db, selection, agent):
    require(selection, "id revision fingerprint")
    if not enabled() or type(selection["revision"]) is not int:
        denied()
    doc = read_verified(owner, db, selection["id"])
    if (doc["state"] != "reviewed" or doc["requirements"] or selection["fingerprint"] != doc["fingerprint"]
            or not db.execute("""SELECT 1 FROM skill_bindings WHERE skill=? AND agent=? AND installation=?
                AND mode='manual' AND revision=?""", (doc["id"], agent, owner.store.installation_id,
                                                       selection["revision"])).fetchone()):
        denied()
    return doc


def choose(owner, db, run, selection):
    definition = run["pinned"]["definition"]
    if (run.get("mcp_connection_id") or run.get("parent_run_id") or run.get("hub_origin")
            or run["caller"] != {"kind": "owner", "owner_id": owner.store.owner_id}
            or definition.get("manage_splime") or definition.get("propose_function")
            or definition.get("delegates") or any(t["engine"] != "native" for t in definition["tools"])):
        invalid()
    doc = active(owner, db, selection, run["agent_version_id"])
    run["skill_use"] = dict(selection=dict(selection), version=doc["version"], name=doc["fields"]["name"],
                            reason="owner_selected", tokens=0, requests=0)


def verified(owner, run):
    if (run.get("chat_context") or run.get("parent_run_id") or run.get("mcp_connection_id")
            or run["agent_version_id"] != run["pinned"]["id"]
            or run["caller"] != {"kind": "owner", "owner_id": owner.store.owner_id}):
        denied()
    def read(db):
        return active(owner, db, run["skill_use"]["selection"], run["agent_version_id"])
    current = getattr(owner._transactions, "db", None)
    if current is not None:
        return read(current)
    with owner.store.transaction() as db:
        return read(db)


def project(owner, run, messages):
    doc = verified(owner, run)
    if not messages or messages[0].get("role") != "system":
        denied()
    block = "Optional reference only. Explicit request takes precedence.\n" + doc["body"]
    return [messages[0], dict(role="user", content=block), *messages[1:]]


def measure(owner, run, ai, payload, total, counter, reply, remaining):
    rows = payload["messages"]
    original = [rows[0], *rows[2:]]
    baseline = counter(ai, dict(payload, messages=original))
    extra = max(0, total-baseline)
    window = ai.loaded["context_tokens"]
    if extra > min(1024, window//10) or total+reply > min(remaining, window):
        raise PythonFailure("skill_context_limit", 409,
                            "This reference does not fit the remaining context. Start a new turn without it.")
    return extra
