"""Authoritative admission/operation primitives. No transport or dispatcher."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any, cast

from .database import decode, encode
from .domain import DomainStore, TERMINAL
from .errors import ErrorCode, PersonalError
from .validation import (
    digest,
    integer,
    revision_integer,
    new_id,
    next_counter,
    nominal_seconds,
    text_bytes,
    timestamp,
    utc_now,
    validate,
)

OPERATIONS = {"admit", "manual_run", "schedule_occurrence"}


class PersonalStore(DomainStore):
    """One explicit owner/installation/project home; callers are not authenticated here.

    Future transport must authenticate/scope callers before calling this trusted API.
    Imported Core resolution is a pure callback over the existing registry.
    """

    def _identity(self, caller: str, operation: str, key: str, request_digest: str) -> tuple[str, str, str]:
        validate("personal_id", caller)
        validate("personal_id", key)
        validate("artifact_pin", {"id": key, "sha256": request_digest})
        if not isinstance(operation, str) or operation not in OPERATIONS:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return caller, operation, key

    def record_intent(
        self, caller: str, operation: str, key: str, request_digest: str, *, draft_id: str, draft_revision: int
    ) -> dict[str, Any]:
        identity = self._identity(caller, operation, key, request_digest)
        validate("revision_ref", {"id": draft_id, "revision": draft_revision})
        with self.transaction() as conn:
            outcome = self._operation_row(conn, identity, request_digest)
            old = conn.execute(
                "SELECT * FROM correlations WHERE caller=? AND operation=? AND key=?", identity
            ).fetchone()
            if old:
                if (old["digest"], old["draft_id"], old["draft_revision"]) != (
                    request_digest,
                    draft_id,
                    draft_revision,
                ):
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                return dict(old)
            pending = conn.execute(
                "SELECT key FROM pending_intents WHERE caller=? AND operation=?", identity[:2]
            ).fetchone()
            if pending:
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            conn.execute(
                "INSERT INTO correlations VALUES(?,?,?,?,?,?)", (*identity, request_digest, draft_id, draft_revision)
            )
            if outcome is None or outcome["status"] == "pending":
                conn.execute("INSERT INTO pending_intents VALUES(?,?,?)", identity)
            return dict(
                conn.execute("SELECT * FROM correlations WHERE caller=? AND operation=? AND key=?", identity).fetchone()
            )

    def pending_intent(self, caller: str, operation: str) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT c.* FROM correlations c JOIN pending_intents p USING(caller,operation,key) WHERE c.caller=? AND c.operation=?",
                (caller, operation),
            ).fetchone()
            return dict(row) if row else None

    @staticmethod
    def _operation_row(
        conn: sqlite3.Connection, identity: tuple[str, str, str], request_digest: str
    ) -> sqlite3.Row | None:
        correlation = conn.execute(
            "SELECT digest FROM correlations WHERE caller=? AND operation=? AND key=?", identity
        ).fetchone()
        if correlation and correlation[0] != request_digest:
            raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
        row = conn.execute("SELECT * FROM operations WHERE caller=? AND operation=? AND key=?", identity).fetchone()
        if row and row["digest"] != request_digest:
            raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
        return cast(sqlite3.Row | None, row)

    def _outcome(self, row: sqlite3.Row | None, identity: tuple[str, str, str], request_digest: str) -> dict[str, Any]:
        if row is None:
            return {
                "status": "unknown",
                "observation": "unknown",
                "operation_key": identity[2],
                "request_digest": request_digest,
                "task_id": None,
                "revision": 0,
                "receipt": None,
            }
        receipt = None
        if row["status"] == "accepted":
            receipt = validate(
                "receipt",
                {
                    "schema_version": 1,
                    "scope": f"{self.installation_id}/{self.project_id}/{identity[0]}/{identity[1]}",
                    "operation_key": identity[2],
                    "request_digest": request_digest,
                    "task_id": row["task_id"],
                    "run_id": None,
                    "state": "accepted",
                    "commit_id": row["commit_id"],
                },
            )
        return {
            "status": row["status"],
            "observation": row["observation"],
            "operation_key": identity[2],
            "request_digest": request_digest,
            "task_id": row["task_id"],
            "revision": row["revision"],
            "commit_id": row["commit_id"],
            "reason": row["reason"],
            "receipt": receipt,
        }

    def lookup_operation(self, caller: str, operation: str, key: str, request_digest: str) -> dict[str, Any]:
        identity = self._identity(caller, operation, key, request_digest)
        with self.transaction() as conn:
            return self._outcome(self._operation_row(conn, identity, request_digest), identity, request_digest)

    @staticmethod
    def _op_event(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
        conn.execute(
            "INSERT INTO operation_events VALUES(?,?,?,?,?,?,?)",
            (
                row["caller"],
                row["operation"],
                row["key"],
                row["revision"],
                row["status"],
                row["commit_id"],
                row["reason"],
            ),
        )

    def register_operation(
        self,
        caller: str,
        operation: str,
        key: str,
        snapshot: dict[str, Any],
        *,
        schedule_id: str | None = None,
        schedule_revision: int | None = None,
    ) -> dict[str, Any]:
        snapshot = validate("acceptance_snapshot", snapshot)
        if schedule_revision is not None:
            integer(schedule_revision, minimum=1)
        request_digest = digest(snapshot)
        identity = self._identity(caller, operation, key, request_digest)
        with self.transaction() as conn:
            old = self._operation_row(conn, identity, request_digest)
            if old:
                return self._outcome(old, identity, request_digest)
            intent = conn.execute(
                "SELECT * FROM correlations WHERE caller=? AND operation=? AND key=?", identity
            ).fetchone()
            if not intent or (intent["digest"], intent["draft_id"], intent["draft_revision"]) != (
                request_digest,
                snapshot["draft_id"],
                snapshot["draft_revision"],
            ):
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            if operation == "admit":
                if schedule_id is not None or schedule_revision is not None:
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                if caller == self.owner_id:
                    if snapshot["authorization_template_ref"] is not None:
                        raise PersonalError(ErrorCode.SCOPE_DENIED)
                else:
                    # Only an installed, server-owned connection resolver may
                    # bind a non-owner caller. Bare stores remain fail closed.
                    if snapshot["authorization_template_ref"] is None:
                        raise PersonalError(ErrorCode.SCOPE_DENIED)
                    self._parent(conn, snapshot, caller)
            else:
                if schedule_id != caller or schedule_revision is None:
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                source = self._schedule(conn, schedule_id, schedule_revision)
                if (
                    source["context"] != snapshot["context"]
                    or source["payload"] != snapshot["payload"]
                    or source["authorization_template_ref"] != snapshot["authorization_template_ref"]
                ):
                    raise PersonalError(ErrorCode.SUMMARY_CHANGED)
            self._snapshot(conn, snapshot, current_draft=operation == "admit")
            conn.execute(
                "INSERT INTO operations VALUES(?,?,?,?, 'pending',1,'known',?,?,?,NULL,?,NULL)",
                (*identity, request_digest, encode(snapshot), schedule_id, schedule_revision, new_id()),
            )
            for ref in snapshot["payload"]["input_refs"]:
                self._pin(conn, ref["id"], "operation", self._op_root(identity))
            row = self._operation_row(conn, identity, request_digest)
            assert row is not None
            self._op_event(conn, row)
            return self._outcome(row, identity, request_digest)

    @staticmethod
    def _op_root(identity: tuple[str, str, str]) -> str:
        return "/".join(identity)

    def mark_operation_unknown(
        self, caller: str, operation: str, key: str, request_digest: str, *, observed_revision: int
    ) -> dict[str, Any]:
        integer(observed_revision)
        identity = self._identity(caller, operation, key, request_digest)
        with self.transaction() as conn:
            correlation = conn.execute(
                "SELECT digest FROM correlations WHERE caller=? AND operation=? AND key=?", identity
            ).fetchone()
            if correlation and correlation[0] != request_digest:
                raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            row = self._operation_row(conn, identity, request_digest)
            if (
                row
                and row["status"] == "pending"
                and row["revision"] == observed_revision
                and row["observation"] != "unknown"
            ):
                next_counter(row["revision"])
                conn.execute(
                    "UPDATE operations SET observation='unknown',revision=revision+1,commit_id=? WHERE caller=? AND operation=? AND key=?",
                    (new_id(), *identity),
                )
                row = self._operation_row(conn, identity, request_digest)
                assert row is not None
                self._op_event(conn, row)
            return self._outcome(row, identity, request_digest)

    def _decide_unaccepted(
        self,
        caller: str,
        operation: str,
        key: str,
        request_digest: str,
        *,
        status: str,
        reason: str,
        _before_commit: Any = None,
        _guard: Any = None,
    ) -> dict[str, Any]:
        identity = self._identity(caller, operation, key, request_digest)
        with self.transaction() as conn:
            correlation = conn.execute(
                "SELECT digest FROM correlations WHERE caller=? AND operation=? AND key=?", identity
            ).fetchone()
            if correlation and correlation[0] != request_digest:
                raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            row = self._operation_row(conn, identity, request_digest)
            if row and row["status"] != "pending":
                if _before_commit is not None:
                    _before_commit(conn)
                return self._outcome(row, identity, request_digest)
            if _guard is not None:
                _guard(conn)
            if row is not None and status == "registration_refused":
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=row["revision"])
            if row is None:
                # A current authoritative fence, not fabricated registration/payload.
                conn.execute(
                    "INSERT INTO operations VALUES(?,?,?,?,?,1,'known',NULL,NULL,NULL,?,?,NULL)",
                    (*identity, request_digest, status, reason, new_id()),
                )
            else:
                next_counter(row["revision"])
                conn.execute(
                    "UPDATE operations SET status=?,observation='known',reason=?,revision=revision+1,commit_id=? WHERE caller=? AND operation=? AND key=?",
                    (status, reason, new_id(), *identity),
                )
            conn.execute("DELETE FROM artifact_roots WHERE kind='operation' AND root_id=?", (self._op_root(identity),))
            row = self._operation_row(conn, identity, request_digest)
            assert row is not None
            self._op_event(conn, row)
            if _before_commit is not None:
                _before_commit(conn)
            self._hit("operation_decision_before_commit")
            return self._outcome(row, identity, request_digest)

    def refuse_registration(
        self, caller: str, operation: str, key: str, request_digest: str, *, reason: str
    ) -> dict[str, Any]:
        if reason not in {"summary_changed", "revision_conflict", "pin_missing", "revoked"}:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return self._decide_unaccepted(
            caller, operation, key, request_digest, status="registration_refused", reason=reason
        )

    def close_operation(self, caller: str, operation: str, key: str, request_digest: str) -> dict[str, Any]:
        return self._decide_unaccepted(
            caller, operation, key, request_digest, status="rejected", reason="owner_closed_unaccepted"
        )

    def reject_admission(
        self, caller: str, operation: str, key: str, request_digest: str, *, reason: str
    ) -> dict[str, Any]:
        """Authoritative current rejection of an already registered intent."""
        if reason not in {
            "summary_changed",
            "revision_conflict",
            "pin_missing",
            "revoked",
            "budget_exhausted",
            "queue_full",
            "runtime_unavailable",
        }:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        identity = self._identity(caller, operation, key, request_digest)
        # _decide_unaccepted rechecks under its own transaction; missing must
        # never become an invented historical registration or Task receipt.
        with self.transaction() as conn:
            if self._operation_row(conn, identity, request_digest) is None:
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
        return self._decide_unaccepted(caller, operation, key, request_digest, status="rejected", reason=reason)

    def settle_intent(
        self, caller: str, operation: str, key: str, request_digest: str, *, commit_id: str, revision: int
    ) -> bool:
        integer(revision, minimum=1)
        identity = self._identity(caller, operation, key, request_digest)
        with self.transaction() as conn:
            row = self._operation_row(conn, identity, request_digest)
            if not row or row["status"] == "pending" or (row["commit_id"], row["revision"]) != (commit_id, revision):
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            return (
                conn.execute("DELETE FROM pending_intents WHERE caller=? AND operation=? AND key=?", identity).rowcount
                == 1
            )

    def purge_operation_payload(self, caller: str, operation: str, key: str, request_digest: str) -> None:
        identity = self._identity(caller, operation, key, request_digest)
        with self.transaction() as conn:
            row = self._operation_row(conn, identity, request_digest)
            if not row or row["status"] == "pending":
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            conn.execute("UPDATE operations SET snapshot=NULL WHERE caller=? AND operation=? AND key=?", identity)

    def _parent(self, conn: sqlite3.Connection, snapshot: dict[str, Any], caller: str) -> dict[str, Any] | None:
        ref = snapshot["authorization_template_ref"]
        if ref is None:
            if caller != self.owner_id or snapshot["scope"]["effects"] != "read_selected_write_task":
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            return None
        parent = self._authorization(conn, ref)
        binding = parent["binding"]
        if binding["kind"] == "connection":
            guard = getattr(self, "connection14_parent", None)
            if guard is None or binding["connection_id"] != caller:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            return guard(conn, snapshot, caller, parent)
        if binding["kind"] != "schedule" or binding["schedule_id"] != caller:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        export = parent["exports"][0]
        if export["context"] != snapshot["context"] or export["effects"] != snapshot["scope"]["effects"]:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        if export["argument_schema_digest"] != snapshot["payload"].get("input_schema_digest"):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        if any(r not in parent["input_scope"]["input_refs"] for r in snapshot["scope"]["input_refs"]):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        if len(encode(snapshot["payload"].get("arguments", {})).encode()) > parent["max_argument_bytes"]:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        if any(snapshot["budget_limits"][k] > parent["budget_limits"][k] for k in snapshot["budget_limits"]):
            raise PersonalError(ErrorCode.BUDGET_EXHAUSTED)
        return parent

    def admit(
        self,
        caller: str,
        operation: str,
        key: str,
        request_digest: str,
        *,
        criteria: list[str] | None = None,
        nominal_utc: str | None = None,
        _guard: Any = None,
        _before_commit: Any = None,
    ) -> dict[str, Any]:
        """CommitA harness primitive. Returns only a real committed Task receipt."""
        identity = self._identity(caller, operation, key, request_digest)
        criteria = [] if criteria is None else criteria
        if not isinstance(criteria, list):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if len(criteria) > 32:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        for criterion in criteria:
            text_bytes(criterion, nonempty=True)
        with self.transaction() as conn:
            row = self._operation_row(conn, identity, request_digest)
            if row is None:
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            if row["status"] != "pending":
                return self._outcome(row, identity, request_digest)
            next_counter(row["revision"])
            if row["snapshot"] is None:
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            snapshot = decode(row["snapshot"])
            scope85 = getattr(self, "solution85_guard", None)
            if scope85:
                scope85(conn, caller, operation, key, snapshot)
            if _guard is not None:
                _guard(conn)
            context_digest = self._snapshot(conn, snapshot, current_draft=operation == "admit")
            parent = self._parent(conn, snapshot, caller)
            occurrence = None
            if row["source_schedule"] is not None:
                source = conn.execute("SELECT * FROM schedules WHERE id=?", (row["source_schedule"],)).fetchone()
                if source["deleted"] or (operation == "schedule_occurrence" and source["paused"]):
                    raise PersonalError(ErrorCode.REVOKED)
                from .calendar_pin18 import require

                require(conn, self._schedule(conn, row["source_schedule"], row["source_revision"]))
                conflicts = conn.execute(
                    "SELECT t.id,t.state FROM operations o JOIN tasks t ON o.task_id=t.id WHERE o.source_schedule=?",
                    (row["source_schedule"],),
                ).fetchall()
                if any(r["state"] not in TERMINAL or self._holds(conn, r["id"]) for r in conflicts):
                    raise PersonalError(
                        ErrorCode.HOLD_ACTIVE
                        if any(self._holds(conn, r["id"]) for r in conflicts)
                        else ErrorCode.OVERLAP
                    )
                if operation == "schedule_occurrence":
                    if nominal_utc is None:
                        raise PersonalError(ErrorCode.INVALID_SCHEMA)
                    nominal = nominal_seconds(nominal_utc)
                    occurrence = conn.execute(
                        "SELECT * FROM occurrences WHERE schedule_id=? AND nominal=?", (caller, nominal)
                    ).fetchone()
                    if (
                        not occurrence
                        or occurrence["state"] != "materialized"
                        or occurrence["payload_revision"] != row["source_revision"]
                    ):
                        raise PersonalError(ErrorCode.REVISION_CONFLICT)
            now = timestamp(utc_now())
            deadline = now + timedelta(seconds=snapshot["budget_limits"]["wall_seconds"])
            if parent:
                deadline = min(deadline, timestamp(parent["expires_at"]))
            budget = {k: snapshot["budget_limits"][k] for k in ("max_actions", "max_tokens", "max_active_ms")}
            budget.update(
                used_actions=0,
                reserved_actions=0,
                charged_tokens=0,
                active_ms=0,
                wall_deadline=deadline.isoformat().replace("+00:00", "Z"),
            )
            task_id, grant_id = new_id(), new_id()
            guard = getattr(self, "campaign11_guard", None)
            if guard:
                guard(conn, tasks=1)
            conn.execute(
                "INSERT INTO tasks VALUES(?,1,1,?,?,?,?, 'queued','admission','accepted',?,?)",
                (
                    task_id,
                    snapshot["payload"]["text"],
                    encode(snapshot),
                    encode(criteria),
                    context_digest,
                    encode(budget),
                    utc_now(),
                ),
            )
            self._event(conn, task_id, "accepted", {"operation_key": key, "request_digest": request_digest})
            grant = validate(
                "grant",
                {
                    "id": grant_id,
                    "installation_id": self.installation_id,
                    "owner_id": self.owner_id,
                    "issuer_id": self.owner_id,
                    "caller_id": caller,
                    "root_task_id": task_id,
                    "revision": 1,
                    "parent_authorization_ref": snapshot["authorization_template_ref"],
                    "authorization_export_index": parent.get("_export_index14", 0) if parent else None,
                    "context": snapshot["context"],
                    "input_refs": snapshot["scope"]["input_refs"],
                    "effects": snapshot["scope"]["effects"],
                    "output_namespace": "task:" + task_id,
                    "max_argument_bytes": parent["max_argument_bytes"] if parent else 65536,
                    "budget": budget,
                    "issued_at": now.isoformat().replace("+00:00", "Z"),
                    "expires_at": budget["wall_deadline"],
                    "revoked": False,
                },
            )
            conn.execute("INSERT INTO grants VALUES(?,?,?)", (grant_id, task_id, encode(grant)))
            for ref in snapshot["payload"]["input_refs"]:
                self._pin(conn, ref["id"], "task", task_id)
            # Admission outbox is a non-executable plan marker, not daemon commitB.
            self._reserve_action(conn, task_id, key, 0, 0)
            conn.execute(
                "INSERT INTO outbox VALUES(?,?,?,?,'pending')",
                (
                    new_id(),
                    task_id,
                    key,
                    encode({"kind": "admission_plan", "context_digest": context_digest, "grant_id": grant_id}),
                ),
            )
            if occurrence:
                conn.execute(
                    "UPDATE occurrences SET state='accepted',task_id=?,reason='accepted' WHERE schedule_id=? AND nominal=?",
                    (task_id, caller, occurrence["nominal"]),
                )
            conn.execute(
                "UPDATE operations SET status='accepted',observation='known',task_id=?,revision=revision+1,commit_id=? WHERE caller=? AND operation=? AND key=?",
                (task_id, new_id(), *identity),
            )
            conn.execute("DELETE FROM artifact_roots WHERE kind='operation' AND root_id=?", (self._op_root(identity),))
            updated = self._operation_row(conn, identity, request_digest)
            assert updated is not None
            self._op_event(conn, updated)
            validate("task", self._task(conn, task_id))
            if _before_commit is not None:
                _before_commit(conn, task_id)
            self._hit("admission_before_commit")
            outcome = self._outcome(updated, identity, request_digest)
        self._hit("admission_ack")
        return outcome

    def save_schedule(
        self,
        body: dict[str, Any],
        *,
        expected_revision: int,
        authorization: dict[str, Any] | None = None,
        _before_commit: Any = None,
    ) -> dict[str, Any]:
        integer(expected_revision)
        body = validate("schedule", body)
        if authorization is not None:
            authorization = validate("authorization_template", authorization)
        with self.transaction() as conn:
            old = conn.execute("SELECT * FROM schedules WHERE id=?", (body["id"],)).fetchone()
            revision = old["revision"] if old else 0
            if expected_revision != revision or body["revision"] != next_counter(revision) or (old and old["deleted"]):
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=revision)
            if body["fence_epoch"] != (next_counter(old["fence"]) if old else 0):
                raise PersonalError(ErrorCode.REVISION_CONFLICT)
            self._payload(conn, body["payload"])
            self._resolve_context(conn, body["context"])
            if authorization is not None:
                ref = body["authorization_template_ref"]
                if (authorization["id"], authorization["revision"]) != (ref["id"], ref["revision"]):
                    raise PersonalError(ErrorCode.PIN_MISSING)
                self._put_authorization(conn, authorization, authorization["revision"] - 1)
            parent = self._authorization(conn, body["authorization_template_ref"])
            if parent["exports"][0]["argument_schema_digest"] != body["payload"].get("input_schema_digest"):
                raise PersonalError(ErrorCode.PIN_MISSING)
            if (
                parent["binding"] != {"kind": "schedule", "schedule_id": body["id"]}
                or parent["exports"][0]["context"] != body["context"]
            ):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            pins = [{"id": r["id"], "sha256": r["sha256"]} for r in body["payload"]["input_refs"]]
            if pins != parent["input_scope"]["input_refs"]:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            if old:
                previous = self._schedule(conn, body["id"])
                if (previous["processed_nominal_count"], previous["last_nominal_utc"]) != (
                    body["processed_nominal_count"],
                    body["last_nominal_utc"],
                ):
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
            conn.execute(
                "INSERT INTO schedules VALUES(?,?,?,?,0) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision,paused=excluded.paused,fence=excluded.fence",
                (body["id"], body["revision"], int(body["paused"]), body["fence_epoch"]),
            )
            conn.execute("INSERT INTO schedule_versions VALUES(?,?,?)", (body["id"], body["revision"], encode(body)))
            from .calendar_pin18 import record

            record(conn, body)
            self._replace_roots(conn, "schedule", body["id"], [r["id"] for r in body["payload"]["input_refs"]])
            if body["paused"]:
                self._suppress_schedule(conn, body["id"], "schedule_paused")
            if _before_commit is not None:
                _before_commit(conn)
            return self._schedule(conn, body["id"])

    def _suppress_schedule(self, conn: sqlite3.Connection, schedule_id: str, reason: str) -> None:
        conn.execute(
            "UPDATE occurrences SET state='suppressed',reason=? WHERE schedule_id=? AND state='materialized'",
            (reason, schedule_id),
        )
        for row in conn.execute(
            "SELECT * FROM operations WHERE source_schedule=? AND operation='schedule_occurrence' AND status='pending'",
            (schedule_id,),
        ).fetchall():
            identity = (row["caller"], row["operation"], row["key"])
            next_counter(row["revision"])
            conn.execute(
                "UPDATE operations SET status='rejected',reason=?,revision=revision+1,commit_id=?,observation='known' WHERE caller=? AND operation=? AND key=?",
                (reason, new_id(), *identity),
            )
            updated = self._operation_row(conn, identity, row["digest"])
            assert updated is not None
            self._op_event(conn, updated)
            conn.execute("DELETE FROM artifact_roots WHERE kind='operation' AND root_id=?", (self._op_root(identity),))

    def delete_schedule(self, schedule_id: str, *, expected_revision: int) -> dict[str, Any]:
        integer(expected_revision, minimum=1)
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM schedules WHERE id=?", (schedule_id,)).fetchone()
            if not row:
                raise PersonalError(ErrorCode.MISSING_ENTITY)
            if row["revision"] != expected_revision:
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=row["revision"])
            if not row["deleted"]:
                next_counter(row["fence"])
                conn.execute("UPDATE schedules SET deleted=1,fence=fence+1 WHERE id=?", (schedule_id,))
                self._suppress_schedule(conn, schedule_id, "schedule_deleted")
                conn.execute("DELETE FROM artifact_roots WHERE kind='schedule' AND root_id=?", (schedule_id,))
            return {"id": schedule_id, "deleted": True}

    def _schedule(
        self, conn: sqlite3.Connection, schedule_id: str, revision: int | float | None = None
    ) -> dict[str, Any]:
        validate("personal_id", schedule_id)
        current_view = revision is None
        if revision is not None:
            revision = revision_integer(revision, minimum=1)
        if current_view:
            current = conn.execute("SELECT revision FROM schedules WHERE id=?", (schedule_id,)).fetchone()
            if not current:
                raise PersonalError(ErrorCode.MISSING_ENTITY)
            revision = current[0]
        row = conn.execute(
            "SELECT body FROM schedule_versions WHERE id=? AND revision=?", (schedule_id, revision)
        ).fetchone()
        if not row:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        body = validate("schedule", decode(row[0]), _historical_calendar=True)
        if current_view:
            cursor = conn.execute(
                "SELECT count(*),max(nominal) FROM occurrences WHERE schedule_id=? AND state!='materialized'",
                (schedule_id,),
            ).fetchone()
            body["processed_nominal_count"] = cursor[0]
            if cursor[1] is not None:
                from datetime import UTC, datetime

                body["last_nominal_utc"] = datetime.fromtimestamp(cursor[1], UTC).isoformat().replace("+00:00", "Z")
        return body  # type: ignore[no-any-return]

    def schedule(self, schedule_id: str, revision: int | float | None = None) -> dict[str, Any]:
        with self.transaction() as conn:
            return self._schedule(conn, schedule_id, revision)

    def prepare_occurrence(
        self, schedule_id: str, nominal_utc: str, *, expected_revision: int, _before_commit: Any = None
    ) -> dict[str, Any]:
        integer(expected_revision, minimum=1)
        nominal = nominal_seconds(nominal_utc)
        with self.transaction() as conn:
            old = conn.execute(
                "SELECT * FROM occurrences WHERE schedule_id=? AND nominal=?", (schedule_id, nominal)
            ).fetchone()
            if old:
                return dict(old)
            body = self._schedule(conn, schedule_id)
            if body["revision"] != expected_revision:
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=body["revision"])
            from .calendar_pin18 import require
            from .timezones18 import zone

            require(conn, body)
            calendar = body["calendar"]
            local = timestamp(nominal_utc).astimezone(zone(calendar["timezone"]))
            if local.strftime("%H:%M") != calendar["local_time"] or local.fold != 0:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if calendar["kind"] == "once":
                if calendar["nominal_utc"] is None or nominal_seconds(calendar["nominal_utc"]) != nominal:
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
            else:
                if local.date().isoformat() < calendar["start_date"]:
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
                if calendar["end"]["kind"] == "date" and local.date().isoformat() > calendar["end"]["last_local_date"]:
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
                count = conn.execute("SELECT count(*) FROM occurrences WHERE schedule_id=?", (schedule_id,)).fetchone()[
                    0
                ]
                if calendar["end"]["kind"] == "count" and count >= calendar["end"]["max_occurrences"]:
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
            source = conn.execute("SELECT paused,deleted FROM schedules WHERE id=?", (schedule_id,)).fetchone()
            state, reason = (
                ("suppressed", "schedule_paused") if source[0] or source[1] else ("materialized", "prepared")
            )
            conn.execute(
                "INSERT INTO occurrences VALUES(?,?,?,?,NULL,?)",
                (schedule_id, nominal, body["revision"], state, reason),
            )
            for ref in body["payload"]["input_refs"]:
                self._pin(conn, ref["id"], "occurrence", f"{schedule_id}:{nominal}")
            if _before_commit is not None:
                _before_commit(conn)
            return dict(
                conn.execute(
                    "SELECT * FROM occurrences WHERE schedule_id=? AND nominal=?", (schedule_id, nominal)
                ).fetchone()
            )

    def release_task_files(self, task_id: str) -> dict[str, Any]:
        """Explicit retention release, separate from archive; original evidence retained."""
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            if row["state"] not in TERMINAL or self._holds(conn, task_id):
                raise PersonalError(ErrorCode.HOLD_ACTIVE)
            conn.execute("DELETE FROM artifact_roots WHERE kind IN('task','task_output') AND root_id=?", (task_id,))
            return {"task_id": task_id, "released": True}
