"""Durable END-only registration fence in the existing Context plan journal.

Checked inside the same Personal writer as payload registration. A cancelled
missing registration must never become replayable after its hold is resolved.
No job, Task, action, allocation or historical no-start receipt is fabricated.
"""

from .database import encode
from .validation import digest
from .model_catalog import ModelError

BARRIER = "context_missing_end_barrier96"
REGISTRATION = "context_registration96"
BOUND = "context_registration_bound96"
PROTOCOL = "context-preparation-registration96-v1"


def fenced(connection, operation):
    return (
        connection.execute(
            "SELECT 1 FROM context09_plans WHERE json_extract(body,'$.kind')=? "
            "AND json_extract(body,'$.operation_id')=? LIMIT 1",
            (BARRIER, operation),
        ).fetchone()
        is not None
    )


def require_registration(connection, operation):
    if fenced(connection, operation):
        raise ModelError("context_operation_end_only_fenced96")


def record_registration(connection, context, operation, task_id, action_key, command):
    host = context.host
    body = dict(
        kind=REGISTRATION,
        protocol=PROTOCOL,
        operation_id=operation,
        task_id=task_id,
        action_key=action_key,
        home=str(context.store.home),
        installation_id=context.store.installation_id,
        project_id=context.store.project_id,
        owner_id=context.store.owner_id,
        authority=host.binding(),
        command_digest=digest(dict(kind="context_budget", body=command)),
    )
    connection.execute("INSERT INTO context09_plans VALUES(?,?)", (digest(body), encode(body)))


def record_bound(connection, operation, *, family, request_digest):
    """Immutable register-before-effect history, in the INSERT transaction.

    Standalone context_budget only. Task-attached helpers remain governed by
    their existing typed consumers; this protocol does not claim to repair them.
    """
    from .database import decode

    row = connection.execute(
        "SELECT result FROM context09_commands WHERE id=? AND kind='context_budget'", (operation,)
    ).fetchone()
    if row is None:
        return
    receipt = decode(row[0])
    task_id, action_key = receipt.get("task_id"), receipt.get("action_key")
    task = connection.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
    action = connection.execute(
        "SELECT state FROM action_ledger WHERE task_id=? AND action_key=?", (task_id, action_key)
    ).fetchone()
    if (
        family not in ("runtime07", "context09")
        or task is None
        or task[0] != "running"
        or action is None
        or action[0] != "reserved"
        or connection.execute("SELECT 1 FROM holds WHERE task_id=? AND resolved=0", (task_id,)).fetchone()
        or connection.execute(
            "SELECT 1 FROM context09_plans WHERE json_extract(body,'$.kind')=? AND json_extract(body,'$.operation_id')=?",
            (BOUND, operation),
        ).fetchone()
    ):
        raise ModelError("context_original_registration_not_replayable96")
    require_registration(connection, operation)
    body = dict(
        kind=BOUND,
        protocol=PROTOCOL,
        operation_id=operation,
        task_id=task_id,
        action_key=action_key,
        family=family,
        request_digest=request_digest,
    )
    connection.execute("INSERT INTO context09_plans VALUES(?,?)", (digest(body), encode(body)))
