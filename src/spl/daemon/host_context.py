"""Context resource-end methods delegated by the existing HostAccess.

Uses the existing gate/SQLite authority, OS-session checkpoint and physical-
reconciliation tables. No allocator, PID adoption, Task GO or user bool proof.
Provider functions below must be monkeypatched in offline fixtures; calling the
explicit production checkpoint/recovery APIs otherwise samples the OS session.
"""

from __future__ import annotations
from contextlib import contextmanager
import json
import re
from typing import Any
from spl.daemon.host_resources import _physical_binding, ended, controller_identity, controller_session_identity
from spl.personal.os_session import session_witness, prior_session_ended
from spl.personal.errors import ErrorCode, PersonalError
from spl.personal.validation import digest, validate

LINEAGE_KEYS = {
    "schema_version",
    "kind",
    "home",
    "installation_id",
    "project_id",
    "owner_id",
    "operation_id",
    "task_id",
    "lease",
    "scope",
    "job_digest",
    "process",
    "action_key",
    "accounting_kind",
    "historical_reason",
    "historical_result_digest",
    "stored_io_end",
}


def _same_controller(a: dict, b: dict) -> bool:
    session = controller_session_identity(a)
    return (
        all(k in a and k in b and a[k] == b[k] for k in ("pid", "start"))
        and session is not None
        and session == controller_session_identity(b)
    )


def _possibly_same_producer(a: Any, b: Any) -> bool:
    """Negative filter only; uncertainty cannot authorise ownership or END.

    FileIO retains legacy witnesses while new Host owners carry typed sessions.
    Incompatible/malformed session evidence does not prove unrelated I/O. Only
    distinct, well-formed process births exclude a producer from this guard.
    """

    def process_birth(value: Any) -> tuple[int, str] | None:
        if (
            isinstance(value, dict)
            and type(value.get("pid")) is int
            and 1 < value["pid"] <= 2**31 - 1
            and isinstance(value.get("start"), str)
            and 1 <= len(value["start"]) <= 128
            and "\x00" not in value["start"]
        ):
            return value["pid"], value["start"]
        return None

    left, right = process_birth(a), process_birth(b)
    return left is None or right is None or left == right


def _possibly_open_io(c: Any, controller: Any) -> bool:
    # NULL/unrecognised states and malformed witnesses remain uncertainty.
    for io in c.execute("SELECT controller FROM file_io WHERE state IS NOT 'ended'"):
        try:
            producer = json.loads(io["controller"])
        except (TypeError, ValueError):
            return True
        if _possibly_same_producer(producer, controller):
            return True
    return False


def _context_row(host: Any, c: Any, key: str, lineage: dict) -> Any:
    if (
        not isinstance(lineage, dict)
        or set(lineage) != LINEAGE_KEYS
        or lineage["schema_version"] != 1
        or lineage["kind"] != "context09"
        or lineage["scope"] != "context09:" + lineage["installation_id"]
        or key != lineage["lease"]
        or key != lineage["scope"] + ":" + lineage["operation_id"]
        or lineage["stored_io_end"] not in ("unknown", "parent_handles_closed")
        or lineage["accounting_kind"] not in ("context_budget", "context_task_helper")
    ):
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    for k in ("installation_id", "project_id", "owner_id", "operation_id", "task_id", "action_key"):
        validate("personal_id", lineage[k])
    for k in ("job_digest", "historical_result_digest"):
        if not isinstance(lineage[k], str) or re.fullmatch("[0-9a-f]{64}", lineage[k]) is None:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
    authority = c.execute("SELECT home FROM authority WHERE id=1").fetchone()
    row = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
    if row is None or authority is None or authority["home"] != lineage["home"] or row["scope"] != lineage["scope"]:
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    consumer = json.loads(row["consumer"])
    if consumer.get("kind") != "xerj_lexical09" or consumer.get("operation_id") != lineage["operation_id"]:
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    # A lost Personal bind ACK may leave process=NULL there. Do not invent a
    # historical witness: use only the already canonical Host consumer binding.
    if lineage["process"] is not None and (
        row["process"] is None or json.loads(lineage["process"]) != json.loads(row["process"])
    ):
        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
    return row


def _fd_end(c: Any, row: Any, lineage: dict) -> bool:
    controller = json.loads(row["controller"])
    if _possibly_open_io(c, controller):
        return False
    if lineage["stored_io_end"] == "parent_handles_closed":
        return True  # only the trusted stored job result supplied this binding
    for event in c.execute("SELECT body FROM preparation_events WHERE allocation=? ORDER BY ordinal", (row["key"],)):
        body = json.loads(event[0])
        if body.get("kind") == "context_io_end" and body.get("lineage") == lineage:
            return True
    return False


def record_context_io_end(self: Any, key: str, lineage: dict, producer: Any) -> dict:
    """Private owned-producer call. Never expose producer/bool through HTTP.

    Integration requirement: producer.context_io_end_proven() must inspect the
    retained HTTP/FD owners and joins, not return a user flag. Missing hook fails
    closed; an absent non-ended FileIO row alone is insufficient.
    """
    hook = getattr(producer, "context_io_end_proven", None)
    if (
        getattr(producer, "host", None) is not self
        or getattr(producer, "job_op", None) != lineage["operation_id"]
        or not callable(hook)
        or hook() is not True
        or str(producer.store.home) != lineage["home"]
        or (producer.store.installation_id, producer.store.project_id, producer.store.owner_id)
        != (lineage["installation_id"], lineage["project_id"], lineage["owner_id"])
    ):
        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
    with self.transaction() as c:
        row = _context_row(self, c, key, lineage)
        if row["epoch"] != self.epoch or not _same_controller(json.loads(row["controller"]), controller_identity()):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        if _possibly_open_io(c, json.loads(row["controller"])):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        events = [
            json.loads(e[0])
            for e in c.execute("SELECT body FROM preparation_events WHERE allocation=? ORDER BY ordinal", (key,))
        ]
        old = next((e for e in events if e.get("kind") == "context_io_end" and e.get("lineage") == lineage), None)
        if old:
            return old
        body = dict(
            kind="context_io_end",
            lineage=lineage,
            authority_id=self.authority_id,
            epoch=self.epoch,
            controller=json.loads(row["controller"]),
            proof="same_owned_producer_all_handles_closed_joined",
        )
        c.execute("INSERT INTO preparation_events VALUES(?,?,?)", (key, len(events) + 1, json.dumps(body)))
        return body


def checkpoint_context(self: Any, key: str, lineage: dict) -> dict:
    """Context workload checkpoint; accepted Dispatch preparation remains separate."""
    with self.transaction() as c:
        row = _context_row(self, c, key, lineage)
        old = c.execute("SELECT body FROM os_session_checkpoints WHERE allocation=?", (key,)).fetchone()
        if old:
            body = json.loads(old[0])
            if body.get("purpose") != "context_physical_end_only_no_success_no_GO" or body.get("lineage") != lineage:
                raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            return dict(checkpoint_id=digest(body), **body)  # no fresh OS sampling
        witness = session_witness()
        if (
            row["uncertainty"] != "workload_start_unwitnessed"
            or row["process"] is not None
            or row["prep"] is not None
            or row["no_start_proven"]
        ):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        body = dict(
            schema_version=1,
            authority_id=self.authority_id,
            root=str(self.root),
            lineage=lineage,
            allocation=_physical_binding(row),
            os_session=witness,
            session_bound="current_qualified_os_session_upper_bound",
            purpose="context_physical_end_only_no_success_no_GO",
        )
        c.execute("INSERT INTO os_session_checkpoints VALUES(?,?,?)", (key, digest(body), json.dumps(body)))
        return dict(checkpoint_id=digest(body), **body)


def recover_context_session(self: Any, key: str, checkpoint_id: str, lineage: dict) -> dict:
    with self.transaction() as c:
        row = _context_row(self, c, key, lineage)
        old = c.execute("SELECT body FROM physical_reconciliations WHERE allocation=?", (key,)).fetchone()
        if old:
            proof = json.loads(old[0])
            if (
                proof.get("lineage") != lineage
                or proof.get("checkpoint_id") != checkpoint_id
                or proof.get("authority_id") != self.authority_id
                or proof.get("root") != str(self.root)
                or proof.get("allocation") != key
            ):
                raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            return proof  # before OS producer; no re-execution
        stored = c.execute(
            "SELECT body FROM os_session_checkpoints WHERE allocation=? AND digest=?", (key, checkpoint_id)
        ).fetchone()
        if not stored:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        cp = json.loads(stored[0])
        if (
            cp.get("purpose") != "context_physical_end_only_no_success_no_GO"
            or cp.get("authority_id") != self.authority_id
            or cp.get("root") != str(self.root)
            or cp.get("lineage") != lineage
            or digest(cp) != checkpoint_id
            or cp.get("allocation") != _physical_binding(row)
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        current = session_witness()
        if not prior_session_ended(cp["os_session"], current):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        proof = dict(
            schema_version=1,
            authority_id=self.authority_id,
            root=str(self.root),
            allocation=key,
            lineage=lineage,
            checkpoint_id=checkpoint_id,
            previous=cp["allocation"],
            current_os_session=current,
            proof="qualified_context_prior_os_session_ended",
            physical_end="owned_tree_ended",
            fd_end="proven",
            task_success=False,
            no_start_proven=False,
            replay_permitted=False,
        )
        c.execute("INSERT INTO physical_reconciliations VALUES(?,?)", (key, json.dumps(proof)))
        c.execute(
            "UPDATE allocations SET state='released',reason='prior_os_session_ended',uncertainty=NULL,epoch=? WHERE key=?",
            (self.epoch, key),
        )
        return proof


@contextmanager
def context_end_fence(self: Any, key: str, lineage: dict):
    """Host→Personal fence; yields end proof only, never launch permission."""
    with self.transaction() as c:
        row = _context_row(self, c, key, lineage)
        old = c.execute("SELECT body FROM physical_reconciliations WHERE allocation=?", (key,)).fetchone()
        if old:
            proof = json.loads(old[0])
            if (
                proof.get("lineage") != lineage
                or proof.get("authority_id") != self.authority_id
                or proof.get("root") != str(self.root)
                or proof.get("allocation") != key
            ):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            if row["state"] != "released" or row["uncertainty"] is not None:
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            yield proof
            return
        no_start = bool(
            row["no_start_proven"]
            and row["process"] is None
            and row["prep"] is None
            and row["uncertainty"] is None
            and row["state"] in ("reserved", "queued", "cancelled", "released")
        )
        witnessed = row["process"] is not None and row["prep"] is None and row["uncertainty"] is None
        durable_end = witnessed and row["state"] == "released" and row["reason"] == "physical_tree_ended"
        observed_end = witnessed and not durable_end and ended(json.loads(row["process"]))
        if not (no_start or durable_end or observed_end) or not _fd_end(c, row, lineage):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        proof = dict(
            schema_version=1,
            authority_id=self.authority_id,
            root=str(self.root),
            allocation=key,
            lineage=lineage,
            previous=_physical_binding(row),
            proof="canonical_no_start" if no_start else "canonical_owned_tree_end",
            physical_end="payload_never_dispatched" if no_start else "owned_tree_ended",
            fd_end="proven",
            task_success=False,
            no_start_proven=no_start,
            replay_permitted=False,
        )
        c.execute("INSERT INTO physical_reconciliations VALUES(?,?)", (key, json.dumps(proof)))
        c.execute(
            "UPDATE allocations SET state='released',reason='context_physical_end_proven',uncertainty=NULL WHERE key=?",
            (key,),
        )
        c.commit()  # Host receipt survives a later Personal commit failure
        yield proof  # gate still held until the consumer Personal transaction ends


@contextmanager
def context_file_end_fence(self: Any, key: str, lineage: dict):
    """Exact canonical FileIO end for a context helper that never starts a child."""
    with self.transaction() as c:
        if (
            lineage.get("kind") != "context09_file"
            or lineage.get("lease") is not None
            or lineage.get("process") is not None
            or lineage.get("accounting_kind") != "context_task_helper"
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        b = lineage.get("file_io")
        if (
            not isinstance(b, dict)
            or set(b) != {"authority_id", "root", "row", "requested"}
            or b["authority_id"] != self.authority_id
            or b["root"] != str(self.root)
            or b["row"].get("key") != key
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        authority = c.execute("SELECT home FROM authority WHERE id=1").fetchone()
        if authority is None or authority["home"] != lineage["home"]:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        row = c.execute("SELECT * FROM file_io WHERE key=?", (key,)).fetchone()
        request = c.execute("SELECT requested FROM file_io_requests WHERE key=?", (key,)).fetchone()
        if (
            row is None
            or request is None
            or {k: row[k] for k in ("key", "epoch", "owner", "controller", "demand", "policy_revision")} != b["row"]
            or request[0] != b["requested"]
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        owner = json.loads(row["owner"])
        from pathlib import Path

        if Path(owner.get("root", "")) != Path(lineage["home"]) / "model-files":
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        if row["state"] != "ended" or row["reason"] not in ("io_handles_closed_joined", "recovered_io_ended"):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        # The existing canonical ended FileIO row is already durable. This is
        # not a compute allocation: never write its key into the allocation-FK
        # recovery table. The consumer commits the append-only Personal receipt
        # while this Host gate remains held; failed commit repeats only readback.
        proof = dict(
            schema_version=1,
            authority_id=self.authority_id,
            root=str(self.root),
            allocation=key,
            lineage=lineage,
            proof="canonical_context_file_io_ended",
            physical_end="payload_never_dispatched",
            fd_end="proven",
            task_success=False,
            replay_permitted=False,
            canonical_reason=row["reason"],
        )
        yield proof
