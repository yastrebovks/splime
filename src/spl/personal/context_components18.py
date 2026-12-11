"""Current component availability, separate from policies, grants and END."""

from .database import decode
from .validation import digest, integer, validate, next_counter
from .context_policy import closed
from .errors import PersonalError, ErrorCode
from .model_catalog import ModelError

KIND = "component_state18"


def state(c, target):
    if not isinstance(target, str) or len(target) != 64 or any(x not in "0123456789abcdef" for x in target):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    row = c.execute("SELECT body FROM context09_components WHERE digest=?", (target,)).fetchone()
    if not row or digest(decode(row[0])) != target:
        raise PersonalError(ErrorCode.PIN_MISSING)
    old = c.execute(
        "SELECT digest,result FROM context09_commands WHERE kind=? AND json_extract(result,'$.target')=? ORDER BY rowid DESC LIMIT 1",
        (KIND, target),
    ).fetchone()
    if not old:
        return dict(target=target, revision=0, enabled=True)
    result = decode(old["result"])
    request = result["request"]
    if (
        old["digest"] != digest(dict(kind=KIND, body=request))
        or request["target"] != target
        or result["revision"] != request["expected_revision"] + 1
        or result["enabled"] != request["enabled"]
    ):
        raise PersonalError(ErrorCode.PIN_MISSING)
    return {k: result[k] for k in ("target", "revision", "enabled")}


def require(c, descriptor):
    if not state(c, digest(descriptor))["enabled"]:
        raise ModelError("context_component_disabled")


def change(context, body):
    closed(body, {"operation_id", "target", "expected_revision", "enabled"})
    validate("personal_id", body["operation_id"])
    integer(body["expected_revision"])
    if type(body["enabled"]) is not bool:
        raise PersonalError(ErrorCode.INVALID_SCHEMA)

    def prior(c):
        row = c.execute(
            "SELECT kind,digest,result FROM context09_commands WHERE id=?", (body["operation_id"],)
        ).fetchone()
        if row:
            if row["kind"] != KIND or row["digest"] != digest(dict(kind=KIND, body=body)):
                raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            return decode(row["result"])

    # Lost ACK/reopen can read an already committed result even after deletion,
    # a new controller epoch, or restore. A receipt never authorizes new work.
    with context.store.transaction() as c:
        old = prior(c)
        if old is not None:
            return old
    # Same serialization as Retrieval.start_fence: after disable ACK no later
    # start can pass its current-state check. This command does not stop/release.
    with context.host.transaction(), context.store.transaction() as c:
        old = prior(c)
        if old is not None:
            return old
        current = state(c, body["target"])
        if current["revision"] != body["expected_revision"]:
            raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=current["revision"])
        from .context_retention15 import deleted
        from .restore15 import current_component, pending

        descriptor = decode(
            c.execute("SELECT body FROM context09_components WHERE digest=?", (body["target"],)).fetchone()[0]
        )
        if body["enabled"] and (
            deleted(c, "component", body["target"])
            or pending(context.store.home)
            or not current_component(context.store.home, descriptor)
        ):
            raise PersonalError(ErrorCode.REVOKED)
        result = dict(
            target=body["target"],
            revision=next_counter(current["revision"]),
            enabled=body["enabled"],
            request=body,
            physical_end="not_asserted",
            running_work="normal_end_reconciliation_required",
            source_grants_changed=False,
            files_deleted=False,
            tasks_resumed=False,
        )
        return context.policies._receipt(c, body["operation_id"], KIND, body, result)
