"""Current quiescent-scope END fence for a trusted missing-context consumer.

This is a new current proof, never a retrospective job/no-start receipt. It uses
the existing Host gate and operations journal; the missing job has no allocation
FK and must not acquire a fabricated one. No payload/Task/GO API is called.
"""

from contextlib import contextmanager
from copy import deepcopy
from spl.personal.database import encode, decode
from spl.personal.errors import ErrorCode, PersonalError
from spl.personal.validation import digest, validate


def require(ok, code=ErrorCode.PROCESS_UNCERTAIN):
    if not ok:
        raise PersonalError(code)


def stable_end_evidence(physical):
    value = deepcopy(physical)
    for row in value["allocations"]:
        if (
            row["no_start_proven"] == 1
            and row["uncertainty"] is None
            and row["prep"] is None
            and row["process"] is None
        ):
            # HostAuthority's supported new-epoch open remaps these two fields
            # for canonical no-start rows. No other old fact is normalized.
            row["epoch"] = "current_control_epoch_of_same_authority"
            row["controller"] = "current_control_owner_of_same_authority"
    return value


def campaign_state(host, connection, campaign_id, home):
    validate("personal_id", campaign_id)
    authority = connection.execute("SELECT * FROM authority WHERE id=1").fetchone()
    trial = connection.execute("SELECT * FROM qualification11_trials WHERE id=?", (campaign_id,)).fetchone()
    require(authority is not None and trial is not None, ErrorCode.PIN_MISSING)
    body = decode(trial["body"])
    events = [
        dict(row)
        for row in connection.execute("SELECT * FROM campaign11_events WHERE id=? ORDER BY seq", (campaign_id,))
    ]
    for event in events:
        event["body"] = decode(event["body"])
    require(bool(events) and events[-1]["body"].get("state") == "active")
    source = body.get("source", {})
    require(
        body.get("scope") == "ORDINARY_QUALIFICATION_CAMPAIGN11"
        and body.get("authority_id") == host.authority_id == authority["authority_id"]
        and authority["home"] == body.get("home") == source.get("home") == home
        and body.get("root") == source.get("host_root") == str(host.root)
        and source.get("identity", {}).get("authority_id") == host.authority_id
        and digest(body) == trial["digest"],
        ErrorCode.SCOPE_DENIED,
    )
    return dict(campaign=dict(id=trial["id"], body=body), campaign_events=events)


def quiescent(host, connection, binding):
    state = campaign_state(host, connection, binding["campaign_id"], binding["home"])
    body = state["campaign"]["body"]
    require(
        digest(body) == binding["campaign_digest"]
        and digest(state["campaign_events"]) == binding["campaign_events_digest"]
        and binding["authority_id"] == host.authority_id
        and binding["root"] == str(host.root)
        and body["installation_id"] == binding["installation_id"]
        and tuple(body["source"]["identity"][key] for key in ("installation_id", "project_id", "owner_id"))
        == tuple(binding[key] for key in ("installation_id", "project_id", "owner_id")),
        ErrorCode.SCOPE_DENIED,
    )
    # A control epoch may be new. It may not re-enrol the consumed campaign or
    # enable execution. A current controller alone is not physical END proof.
    old_epoch = state["campaign_events"][-1]["body"]["epoch"]
    require(host.epoch > old_epoch and old_epoch == binding["campaign_epoch"])
    lifecycle = connection.execute("SELECT * FROM lifecycle WHERE id=1").fetchone()
    require(lifecycle is not None and lifecycle["enabled"] == 0)
    posts = [
        dict(r)
        for r in connection.execute(
            "SELECT * FROM completion_intents11 WHERE trial_id=? ORDER BY operation_id,kind,ordinal",
            (binding["campaign_id"],),
        )
    ]
    require(
        digest(posts) == binding["campaign_POST_digest"]
        and not any(p["operation_id"] == binding["operation_id"] for p in posts)
    )
    if binding["compatibility"].get("protocol") == "legacy95-exact-checkpoint":
        require(not posts)
    allocations = [dict(row) for row in connection.execute("SELECT * FROM allocations ORDER BY seq")]
    io = [dict(row) for row in connection.execute("SELECT * FROM file_io ORDER BY key")]
    from spl.personal.context_registration96 import PROTOCOL

    if binding["compatibility"].get("protocol") != PROTOCOL:
        require(bool(allocations) and bool(io))
    # A new-protocol scope may never have registered any producer/resource.
    # Only the atomically accepted REGISTRATION + absent immutable BOUND journal
    # and committed registration barrier make that empty scope eligible. The
    # trusted Personal consumer rechecks them while this current Host gate is
    # held; a bare empty Host database/old missing row never gets this path.
    for row in allocations:
        require(row["uncertainty"] is None)
        positive_end = row["state"] == "released" and row["reason"] == "physical_tree_ended"
        no_start = (
            row["state"] in ("cancelled", "expired")
            and row["no_start_proven"] == 1
            and row["process"] is None
            and row["prep"] is None
        )
        # A released supervised Run retains its historical prep/process witness.
        # It is the canonical positive END, not witness deletion, that matters.
        require(positive_end or no_start)
    for row in io:
        require(row["state"] == "ended" and row["reason"] in ("io_handles_closed_joined", "recovered_io_ended"))
    requests = [dict(row) for row in connection.execute("SELECT * FROM file_io_requests ORDER BY key")]
    require({r["key"] for r in requests} == {r["key"] for r in io})
    events = [dict(row) for row in connection.execute("SELECT * FROM preparation_events ORDER BY allocation,ordinal")]
    require(all(e["allocation"] in {r["key"] for r in allocations} for e in events))
    # Keep the positive/negative R94 identity predicates unchanged. Looking at
    # ALL FileIO rows here includes malformed and different-producer uncertainty.
    from .host_context import _possibly_open_io
    from .host_resources import controller_session_identity

    for row in allocations:
        controller = decode(row["controller"])
        require(controller_session_identity(controller) is not None and not _possibly_open_io(connection, controller))
    return dict(
        campaign=state,
        lifecycle=dict(lifecycle),
        allocations=allocations,
        file_io=io,
        file_io_requests=requests,
        preparation_events=events,
        completion_intents=posts,
    )


@contextmanager
def missing_context_end_fence96(host, binding, command_id):
    validate("personal_id", command_id)
    require(
        binding.get("kind") == "context_missing_end96" and binding.get("schema_version") == 1, ErrorCode.SCOPE_DENIED
    )
    key = "context-missing-end96:" + command_id
    request_digest = digest(binding)
    with host.transaction() as connection:
        physical = quiescent(host, connection, binding)

        def prove():
            # Called only after the trusted Personal consumer rechecked its
            # original binding under Host→Personal locks. Gate remains held
            # across both durable Host proof and the Personal CAS/receipt.
            old = connection.execute("SELECT digest,result FROM operations WHERE key=?", (key,)).fetchone()
            result = dict(
                schema_version=1,
                kind="context_missing_end96",
                authority_id=host.authority_id,
                root=str(host.root),
                current_epoch=host.epoch,
                lineage=binding,
                proof="current_canonical_scope_quiescence_after_registration_barrier96",
                physical_end="owned_scope_ended",
                fd_end="proven",
                no_start_proven=False,
                task_success=False,
                replay_permitted=False,
                evidence=physical,
                historical_no_start_receipt_created=False,
                cost_measurement="unknown_original_ceiling_and_NULL_preserved",
            )
            if old is not None:
                require(old["digest"] == request_digest, ErrorCode.IDEMPOTENCY_CONFLICT)
                stored = decode(old["result"])
                require(
                    type(stored.get("current_epoch")) is int
                    and binding["campaign_epoch"] < stored["current_epoch"] <= host.epoch
                )
                # Match the entire trusted result, including current canonical
                # physical evidence. Root/lineage fields alone are insufficient.
                old_physical = stored.get("evidence")
                require(
                    isinstance(old_physical, dict)
                    and stable_end_evidence(old_physical) == stable_end_evidence(physical),
                    ErrorCode.SCOPE_DENIED,
                )
                require(
                    stored == dict(result, current_epoch=stored["current_epoch"], evidence=old_physical),
                    ErrorCode.SCOPE_DENIED,
                )
                return stored
            connection.execute("INSERT INTO operations VALUES(?,?,?)", (key, request_digest, encode(result)))
            connection.commit()  # durable even if the Personal commit is interrupted
            return result

        yield prove
