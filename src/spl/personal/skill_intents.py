"""Local owner receipts. Preparing, reading and closing never dispatch work."""
import json

from . import skills
from .local_python.service import PythonFailure, operation_id
from .validation import digest
from .workload_limits import current


def _version(value):
    if type(value) is not int or value != 1:
        skills.invalid()


def _number(value):
    if type(value) is not int or not 0 <= value < 2**53:
        skills.invalid()
    return value


def _signature(owner, value, selection, generation):
    return digest(["manual-skill/1", skills.identity(owner), value["operation_id"],
                   generation, value["agent_id"], selection, value["prompt"]])


def _lookup(owner, db, key):
    row = db.execute("SELECT * FROM skill_intents WHERE id=?", (key,)).fetchone()
    if row and row["owner"] != digest(skills.identity(owner)):
        skills.denied()
    return row


def _authorize(owner, row):
    run = owner._read(row["run"])
    if (run["caller"] != {"kind":"owner","owner_id":owner.store.owner_id}
            or run["agent_version_id"] != row["agent"]
            or run.get("skill_use", {}).get("selection") != json.loads(row["selection"])):
        skills.denied()
    return run


def _receipt(owner, row, *, reading=False):
    result = dict(operation_id=row["id"], agent_id=row["agent"], selection=json.loads(row["selection"]),
                  generation=row["generation"], state=row["state"])
    if row["run"]:
        try:
            run = _authorize(owner, row)
        except PythonFailure as exc:
            if not reading or exc.code not in ("missing_entity", "skill_changed"):
                raise
            return dict(result, run_unavailable=True)
        result.update(run_id=run["id"], run_state=run["state"])
    return result


def latest(owner, db):
    rows = db.execute("""SELECT i.* FROM skill_intents i JOIN
        (SELECT owner,agent,skill,max(generation) generation FROM skill_intents
         WHERE owner=? GROUP BY owner,agent,skill) USING(owner,agent,skill,generation)""",
        (digest(skills.identity(owner)),))
    return [_receipt(owner, row, reading=True) for row in rows]


def status(owner, key):
    """Resolve one superseded receipt. This read cannot prepare, accept or release."""
    operation_id(key)
    if not skills.enabled():
        skills.denied()
    with owner.lock, owner.transaction() as db:
        row = _lookup(owner, db, key)
        if not row:
            skills.denied()
        return _receipt(owner, row, reading=True)


def slot(owner, key, agent, selection, generation):
    """Prove a displaced preparation without exposing the other receipt."""
    operation_id(key)
    if not _number(generation) or type(agent) is not str or not skills.enabled():
        skills.denied()
    with owner.lock, owner.transaction() as db:
        skills.active(owner, db, selection, agent)
        version = owner.get(agent, db)
        if version["state"] != "approved" or version["id"] != agent or version.get("hub_origin"):
            skills.denied()
        known = _lookup(owner, db, key)
        scope = digest(skills.identity(owner)), agent, selection["id"]
        row = db.execute("""SELECT * FROM skill_intents WHERE owner=? AND agent=? AND skill=?
                            AND generation=?""", (*scope, generation)).fetchone()
        if not row or json.loads(row["selection"]) != selection:
            skills.denied()
        if known:
            if row["id"] != key:
                skills.denied()
            return _receipt(owner, row, reading=True)
        # Unique generations must cover 1..latest, with only the last possibly active.
        chain = db.execute("""SELECT min(generation),count(*),max(generation),
                            min(CASE WHEN state NOT IN ('seen','closed') THEN generation END)
                            FROM skill_intents WHERE owner=? AND agent=? AND skill=?""", scope).fetchone()
        if (chain[0] != 1 or chain[1] != chain[2] or chain[3] not in (None, chain[2])
                or db.execute("SELECT 1 FROM agent_operations WHERE id=?", (key,)).fetchone()):
            skills.denied()
        return dict(operation_id=key, agent_id=agent, selection=selection,
                    generation=generation, state="occupied")


def _prepare(owner, db, value, row):
    skills.require(value, "action version expected operation_id agent_id selection prompt")
    generation = _number(value["expected"]) + 1
    selection, agent, prompt = value["selection"], value["agent_id"], value["prompt"]
    skills.require(selection, "id revision fingerprint")
    if type(prompt) is not str or type(agent) is not str or not skills.has_request(prompt):
        skills.invalid()
    try:
        signature = _signature(owner, value, selection, generation)
    except UnicodeEncodeError:
        skills.invalid()
    if row:
        if row["signature"] != signature:
            skills.denied()
        return row
    if len(prompt.encode()) > current(owner.service)["request_bytes"] // 2:
        skills.invalid()
    skills.active(owner, db, selection, agent)
    version = owner.get(agent, db)
    if version["id"] != agent or version["state"] != "approved" or version.get("hub_origin"):
        skills.denied()
    scope = digest(skills.identity(owner)), agent, selection["id"]
    prior = db.execute("""SELECT generation,state FROM skill_intents WHERE owner=? AND agent=? AND skill=?
                          ORDER BY generation DESC LIMIT 1""", scope).fetchone()
    key = value["operation_id"]
    if ((prior and prior["state"] not in ("closed","seen"))
            or (prior["generation"] if prior else 0) != value["expected"]
            or db.execute("SELECT 1 FROM agent_operations WHERE id=?", (key,)).fetchone()):
        skills.denied()
    db.execute("INSERT INTO skill_intents VALUES(?,?,?,?,?,?,?,'prepared',NULL)",
               (key, *scope, generation, json.dumps(selection), signature))
    return _lookup(owner, db, key)


def update(owner, value):
    owner.service.local_python._mutation()
    if type(value) is not dict:
        skills.invalid()
    _version(value.get("version"))
    operation_id(value.get("operation_id"))
    key = value["operation_id"]
    with owner.lock, owner.transaction() as db:
        row = _lookup(owner, db, key)
        if value.get("action") == "prepare":
            return _receipt(owner, _prepare(owner, db, value, row))
        skills.require(value, "action version generation operation_id")
        if not row or row["generation"] != _number(value["generation"]):
            skills.denied()
        if value["action"] == "close":
            old, new = "prepared", "closed"
        elif value["action"] == "seen":
            old, new = "accepted", "seen"
        else:
            skills.invalid()
        if row["state"] != new:
            if db.execute("""UPDATE skill_intents SET state=? WHERE id=? AND generation=? AND state=?""",
                          (new, key, row["generation"], old)).rowcount != 1:
                skills.denied()
        return _receipt(owner, _lookup(owner, db, key))


def replay(owner, db, request):
    """Read before pinning and again under the write transaction."""
    prior = owner._prior(db, request)
    row = _lookup(owner, db, request["operation_id"])
    if "skill_intent" not in request:
        if row:
            skills.denied()
        return owner.view(owner._read(prior)) if prior else None
    token = request["skill_intent"]
    skills.require(token, "version generation")
    _version(token["version"])
    generation = _number(token["generation"])
    if (not row or row["generation"] != generation or row["signature"] !=
            _signature(owner, request, request["manual_skill"], generation)):
        skills.denied()
    if prior and prior == row["run"] and row["state"] in ("accepted","seen"):
        return owner.view(_authorize(owner, row))
    if prior or row["state"] != "prepared":
        skills.denied()
    return None


def accept(db, request, run):
    if db.execute("""UPDATE skill_intents SET state='accepted',run=?
            WHERE id=? AND generation=? AND state='prepared'""",
            (run["id"], request["operation_id"], request["skill_intent"]["generation"])).rowcount != 1:
        skills.denied()
