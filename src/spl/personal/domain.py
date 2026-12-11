"""Task/Draft aggregates. All mutations share the writer transaction and event."""

from __future__ import annotations

import sqlite3
from typing import Any, cast

from spl.core.redaction import redact_text

from .database import decode, encode
from .errors import ErrorCode, PersonalError
from .metadata import MetadataStore
from .validation import (
    LOG_BYTES,
    MESSAGE_BYTES,
    digest,
    integer,
    new_id,
    next_counter,
    revision_integer,
    text_bytes,
    timestamp,
    utc_now,
    validate,
)

TERMINAL = {"succeeded", "failed", "cancelled", "expired"}
TRANSITIONS = {
    "queued": {"running", "waiting_resources", "cancel_requested", "failed", "expired"},
    "waiting_resources": {"running", "queued", "cancel_requested", "failed", "expired"},
    "running": {
        "waiting_resources",
        "awaiting_input",
        "cancel_requested",
        "succeeded",
        "failed",
        "needs_review",
        "expired",
    },
    "awaiting_input": {"queued", "cancel_requested", "expired"},
    "cancel_requested": {"succeeded", "cancelled", "needs_review", "expired"},
    "needs_review": {"cancelled", "expired"},
}


def evidence(value: dict[str, Any], kind: str) -> None:
    if not isinstance(value, dict) or set(value) != {"kind", "digest"} or value["kind"] != kind:
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    validate("artifact_pin", {"id": new_id(), "sha256": value["digest"]})


class DomainStore(MetadataStore):
    def save_draft(self, body: dict[str, Any], *, expected_revision: int, _before_commit: Any = None) -> dict[str, Any]:
        integer(expected_revision)
        body = validate("draft", body)
        if (body["installation_id"], body["project_id"], body["owner_id"]) != (
            self.installation_id,
            self.project_id,
            self.owner_id,
        ):
            raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
        with self.transaction() as conn:
            old = conn.execute("SELECT revision FROM drafts WHERE id=?", (body["id"],)).fetchone()
            current = old[0] if old else 0
            if expected_revision != current or body["revision"] != next_counter(current):
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=current)
            if body["lineage"] is not None:
                self._task_row(conn, body["lineage"])
            self._payload(conn, body["payload"])
            conn.execute(
                "INSERT INTO drafts VALUES(?,?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision",
                (body["id"], body["revision"]),
            )
            conn.execute("INSERT INTO draft_versions VALUES(?,?,?)", (body["id"], body["revision"], encode(body)))
            self._replace_roots(conn, "draft", body["id"], [r["id"] for r in body["payload"]["input_refs"]])
            if _before_commit is not None:
                _before_commit(conn, body)
            self._hit("draft_before_commit")
        return body

    def draft(self, draft_id: str, revision: int | float | None = None) -> dict[str, Any]:
        validate("personal_id", draft_id)
        with self.transaction() as conn:
            if revision is None:
                row = conn.execute("SELECT revision FROM drafts WHERE id=?", (draft_id,)).fetchone()
                if row is None:
                    raise PersonalError(ErrorCode.MISSING_ENTITY)
                revision = row[0]
            return self._draft(conn, draft_id, revision)

    @staticmethod
    def _draft(conn: sqlite3.Connection, draft_id: str, revision: int | float) -> dict[str, Any]:
        revision = revision_integer(revision, minimum=1)
        row = conn.execute("SELECT body FROM draft_versions WHERE id=? AND revision=?", (draft_id, revision)).fetchone()
        if row is None:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        return validate("draft", decode(row[0]))  # type: ignore[no-any-return]

    def _snapshot(self, conn: sqlite3.Connection, snapshot: dict[str, Any], *, current_draft: bool = True) -> str:
        snapshot = validate("acceptance_snapshot", snapshot)
        saved = self._draft(conn, snapshot["draft_id"], snapshot["draft_revision"])
        if (saved["payload"], saved["launch_summary_digest"]) != (snapshot["payload"], snapshot["summary_digest"]):
            raise PersonalError(ErrorCode.SUMMARY_CHANGED)
        if (
            current_draft
            and conn.execute("SELECT revision FROM drafts WHERE id=?", (saved["id"],)).fetchone()[0]
            != saved["revision"]
        ):
            raise PersonalError(ErrorCode.SUMMARY_CHANGED)
        self._payload(conn, snapshot["payload"])
        return self._resolve_context(conn, snapshot["context"])

    @staticmethod
    def _task_row(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row:
        validate("personal_id", task_id)
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        return cast(sqlite3.Row, row)

    def _task(self, conn: sqlite3.Connection, task_id: str) -> dict[str, Any]:
        row = self._task_row(conn, task_id)
        snapshot = decode(row["snapshot"])
        return {
            "id": row["id"],
            "installation_id": self.installation_id,
            "project_id": self.project_id,
            "owner_id": self.owner_id,
            "revision": row["revision"],
            "original_request": row["original_request"],
            "criteria": decode(row["criteria"]),
            "inputs": snapshot["payload"]["input_refs"],
            "context": validate(
                "execution_context",
                decode(
                    conn.execute("SELECT body FROM contexts WHERE digest=?", (row["context_digest"],)).fetchone()[0]
                ),
            ),
            "state": row["state"],
            "phase": row["phase"],
            "reason": row["reason"],
            "budget": validate("budget", decode(row["budget"])),
            "grant_refs": [r[0] for r in conn.execute("SELECT id FROM grants WHERE task_id=?", (task_id,))],
            "attempt_refs": [r[0] for r in conn.execute("SELECT id FROM attempts WHERE task_id=?", (task_id,))],
            "effect_hold_refs": [
                r[0] for r in conn.execute("SELECT id FROM holds WHERE task_id=? AND resolved=0", (task_id,))
            ],
            "event_seq": row["seq"],
            "accepted_snapshot": snapshot,
            "created_at": row["created_at"],
        }

    def task(self, task_id: str) -> dict[str, Any]:
        from .accounting_readback97 import task

        return task(self, task_id)

    @staticmethod
    def _cas(row: sqlite3.Row, expected_revision: int) -> None:
        integer(expected_revision, minimum=1)
        if expected_revision != row["revision"]:
            raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=row["revision"])
        if row["state"] in TERMINAL:
            raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=row["revision"])

    def _event(self, conn: sqlite3.Connection, task_id: str, kind: str, body: dict[str, Any]) -> None:
        seq = conn.execute("SELECT seq FROM tasks WHERE id=?", (task_id,)).fetchone()[0]
        conn.execute("INSERT INTO task_events VALUES(?,?,?,?,?)", (task_id, seq, kind, encode(body), utc_now()))

    def _change(
        self, conn: sqlite3.Connection, row: sqlite3.Row, kind: str, body: dict[str, Any], **columns: Any
    ) -> None:
        if set(columns) - {"state", "phase", "reason", "budget", "context_digest"}:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        updates = {"revision": next_counter(row["revision"]), "seq": next_counter(row["seq"]), **columns}
        # A question is active only while its Task awaits an answer. Legacy v1
        # stranded questions are retired at the next supported non-awaiting boundary.
        retired = []
        if columns.get("state", row["state"]) != "awaiting_input" or kind == "question":
            retired = [
                dict(q)
                for q in conn.execute(
                    "SELECT id,revision FROM questions WHERE task_id=? AND lifecycle='open'", (row["id"],)
                )
            ]
        if retired:
            body = {**body, "retired_questions": retired}
        assignment = ",".join(f"{key}=?" for key in updates)
        result = conn.execute(
            f"UPDATE tasks SET {assignment} WHERE id=? AND revision=?", (*updates.values(), row["id"], row["revision"])
        )
        if result.rowcount != 1:
            raise PersonalError(ErrorCode.REVISION_CONFLICT)
        self._hit("task_after_state_before_event")
        self._event(conn, row["id"], kind, body)
        for question in retired:
            conn.execute(
                "UPDATE questions SET lifecycle='retired',retired_event_seq=? WHERE id=?",
                (updates["seq"], question["id"]),
            )
        self._hit("task_after_question_before_commit")

    def events(self, task_id: str, *, after: int = 0, limit: int = 100) -> list[dict[str, Any]]:
        integer(after)
        integer(limit, minimum=1, maximum=100)
        with self.transaction() as conn:
            self._task_row(conn, task_id)
            return [
                {**dict(r), "body": decode(r["body"])}
                for r in conn.execute(
                    "SELECT * FROM task_events WHERE task_id=? AND seq>? ORDER BY seq LIMIT ?", (task_id, after, limit)
                )
            ]

    def transition(
        self, task_id: str, *, expected_revision: int, state: str, reason: str, proof: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if not isinstance(state, str):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        text_bytes(reason, nonempty=True)
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            self._cas(row, expected_revision)
            if (
                state not in TRANSITIONS.get(row["state"], set())
                or state in {"awaiting_input", "needs_review"}
                or (row["state"] == "awaiting_input" and state == "queued")
            ):
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            holds = self._holds(conn, task_id)
            if state == "running":
                evidence(proof or {}, "start_guards")
                self._start_guards(conn, row)
            elif state == "succeeded":
                evidence(proof or {}, "validated_result")
                if holds:
                    raise PersonalError(ErrorCode.HOLD_ACTIVE)
            elif state == "cancelled" and row["state"] != "needs_review":
                evidence(proof or {}, "proven_ended")
                if holds:
                    raise PersonalError(ErrorCode.HOLD_ACTIVE)
            elif state == "waiting_resources":
                evidence(proof or {}, "safe_boundary")
            self._change(
                conn,
                row,
                "transition",
                {"state": state, "reason": reason, "proof": proof},
                state=state,
                phase=state,
                reason=reason,
            )
            return self._task(conn, task_id)

    @staticmethod
    def _holds(conn: sqlite3.Connection, task_id: str) -> bool:
        return (
            conn.execute("SELECT 1 FROM holds WHERE task_id=? AND resolved=0 LIMIT 1", (task_id,)).fetchone()
            is not None
        )

    def _start_guards(self, conn: sqlite3.Connection, row: sqlite3.Row) -> None:
        if decode(row["snapshot"])["context"]["route"] == "cancel_only":
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        from .fleet_target110 import start_guard

        start_guard(self, conn, row)
        from .restore15 import require_new

        require_new(self.home, "task", row["id"])
        if self._holds(conn, row["id"]):
            raise PersonalError(ErrorCode.HOLD_ACTIVE)
        budget = decode(row["budget"])
        if timestamp(utc_now()) >= timestamp(budget["wall_deadline"]):
            raise PersonalError(ErrorCode.BUDGET_EXHAUSTED)
        snapshot = decode(row["snapshot"])
        self._payload(conn, snapshot["payload"])
        context = decode(
            conn.execute("SELECT body FROM contexts WHERE digest=?", (row["context_digest"],)).fetchone()[0]
        )
        self._resolve_context(conn, context)
        for grant_row in conn.execute("SELECT body FROM grants WHERE task_id=?", (row["id"],)):
            grant = decode(grant_row[0])
            if grant["revoked"] or timestamp(utc_now()) >= timestamp(grant["expires_at"]):
                raise PersonalError(ErrorCode.REVOKED)
            if grant["parent_authorization_ref"] is not None:
                parent = self._authorization(conn, grant["parent_authorization_ref"])
                if parent["binding"]["kind"] == "connection":
                    guard = getattr(self, "connection14_start", None)
                    if guard is None:
                        raise PersonalError(ErrorCode.SCOPE_DENIED)
                    guard(conn, grant, self._task(conn, row["id"]))

    def ask(self, task_id: str, *, expected_revision: int, text: str, proof: dict[str, Any]) -> dict[str, Any]:
        text_bytes(text, MESSAGE_BYTES, nonempty=True)
        evidence(proof, "compute_released")
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            self._cas(row, expected_revision)
            if row["state"] != "running" or self._holds(conn, task_id):
                raise PersonalError(ErrorCode.HOLD_ACTIVE)
            question = {"id": new_id(), "task_id": task_id, "revision": 1, "text": text, "answered": False}
            self._change(
                conn,
                row,
                "question",
                {"question": question, "proof": proof},
                state="awaiting_input",
                phase="clarify",
                reason="question",
            )
            conn.execute(
                "INSERT INTO questions(id,task_id,revision,text,answered) VALUES(?,?,?,?,0)",
                (question["id"], task_id, 1, text),
            )
            return question

    def answer(
        self,
        task_id: str,
        *,
        expected_revision: int,
        question_id: str,
        question_revision: int,
        operation_key: str,
        text: str,
        _guard: Any = None,
        _before_commit: Any = None,
    ) -> dict[str, Any]:
        validate("personal_id", question_id)
        validate("personal_id", operation_key)
        integer(expected_revision, minimum=1)
        integer(question_revision, minimum=1)
        text_bytes(text, MESSAGE_BYTES, nonempty=True)
        request_digest = digest(
            {
                "task_id": task_id,
                "task_revision": expected_revision,
                "question_id": question_id,
                "question_revision": question_revision,
                "text": text,
            }
        )
        with self.transaction() as conn:
            if _guard is not None:
                _guard(conn)
            prior = conn.execute(
                "SELECT request_digest,body FROM messages WHERE task_id=? AND operation_key=?", (task_id, operation_key)
            ).fetchone()
            if prior:
                if prior[0] != request_digest:
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                return decode(prior[1])  # type: ignore[no-any-return]
            row = self._task_row(conn, task_id)
            self._cas(row, expected_revision)
            self._start_guards(conn, row)
            question = conn.execute(
                "SELECT * FROM questions WHERE id=? AND task_id=?", (question_id, task_id)
            ).fetchone()
            if (
                row["state"] != "awaiting_input"
                or not question
                or question["revision"] != question_revision
                or question["lifecycle"] != "open"
            ):
                raise PersonalError(ErrorCode.STALE_QUESTION)
            message = validate(
                "message",
                {
                    "id": new_id(),
                    "task_id": task_id,
                    "operation_key": operation_key,
                    "role": "user",
                    "text": text,
                    "question_id": question_id,
                    "question_revision": question_revision,
                    "accepted_event_seq": next_counter(row["seq"]),
                },
            )
            conn.execute("UPDATE questions SET answered=1,lifecycle='answered' WHERE id=?", (question_id,))
            conn.execute(
                "INSERT INTO messages VALUES(?,?,?,?,?)",
                (message["id"], task_id, operation_key, request_digest, encode(message)),
            )
            self._change(
                conn,
                row,
                "answer",
                {"message_id": message["id"], "question_id": question_id},
                state="queued",
                phase="resume",
                reason="answer_received",
            )
            if _before_commit is not None:
                _before_commit(conn, message)
            return cast(dict[str, Any], message)

    def add_hold(self, task_id: str, *, expected_revision: int, evidence_digest: str) -> str:
        validate("artifact_pin", {"id": new_id(), "sha256": evidence_digest})
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            self._cas(row, expected_revision)
            if row["state"] not in {"running", "cancel_requested"}:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            hold_id = new_id()
            conn.execute("INSERT INTO holds VALUES(?,?,?,0,NULL)", (hold_id, task_id, evidence_digest))
            for ref in decode(row["snapshot"])["payload"]["input_refs"]:
                self._pin(conn, ref["id"], "hold", hold_id)
            self._change(
                conn,
                row,
                "effect_unknown",
                {"hold_id": hold_id, "evidence_digest": evidence_digest},
                state="needs_review",
                phase="review",
                reason="unknown_effect",
            )
            return hold_id

    def resolve_hold(self, hold_id: str, *, proof: dict[str, Any]) -> None:
        evidence(proof, "authoritative_reconciliation")
        with self.transaction() as conn:
            self._resolve_hold(conn, hold_id, proof=proof)

    def _resolve_hold(self, conn, hold_id: str, *, proof: dict[str, Any]) -> None:
        """Same trusted resolution, optionally in a consumer's writer transaction."""
        evidence(proof, "authoritative_reconciliation")
        row = conn.execute("SELECT task_id,resolved,resolution_digest FROM holds WHERE id=?", (hold_id,)).fetchone()
        if row is None:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        if row[1] and row[2] != proof["digest"]:
            raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
        conn.execute("UPDATE holds SET resolved=1,resolution_digest=? WHERE id=?", (proof["digest"], hold_id))
        conn.execute("DELETE FROM artifact_roots WHERE kind='hold' AND root_id=?", (hold_id,))

    def archive(self, task_id: str, *, archived: bool, expected_revision: int | None = None) -> dict[str, Any]:
        if type(archived) is not bool:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            if row["state"] not in TERMINAL or self._holds(conn, task_id):
                raise PersonalError(ErrorCode.HOLD_ACTIVE)
            old = conn.execute("SELECT archived FROM archives WHERE task_id=?", (task_id,)).fetchone()
            current = bool(old[0]) if old else False
            event = conn.execute(
                "SELECT revision FROM task_archive_events WHERE task_id=? ORDER BY revision DESC LIMIT 1", (task_id,)
            ).fetchone()
            revision = event[0] if event else row["revision"]
            if expected_revision is not None:
                integer(expected_revision, minimum=1)
            # Same desired state is a readback after lost ACK, not another edit.
            if current != archived:
                if expected_revision is not None and revision != expected_revision:
                    raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=revision)
                revision = next_counter(revision)
                conn.execute(
                    "INSERT INTO task_archive_events VALUES(?,?,?,?)", (task_id, revision, int(archived), utc_now())
                )
                conn.execute(
                    "INSERT INTO archives VALUES(?,?) ON CONFLICT(task_id) DO UPDATE SET archived=excluded.archived",
                    (task_id, int(archived)),
                )
            return {"task_id": task_id, "archived": archived, "revision": revision}

    def reconcile_task(
        self, task_id: str, *, expected_revision: int, state: str, proof: dict[str, Any]
    ) -> dict[str, Any]:
        """Storage boundary for a trusted reconciliation consumer; never manual replay."""
        evidence(proof, "authoritative_reconciliation")
        if state not in {"queued", "succeeded", "failed", "cancelled"}:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            self._cas(row, expected_revision)
            if row["state"] != "needs_review" or self._holds(conn, task_id):
                raise PersonalError(ErrorCode.HOLD_ACTIVE)
            self._change(
                conn,
                row,
                "reconciled",
                {"state": state, "proof": proof},
                state=state,
                phase="reconciled",
                reason="authoritative_reconciliation",
            )
            return self._task(conn, task_id)

    def replan(
        self,
        task_id: str,
        *,
        expected_revision: int,
        context: dict[str, Any],
        summary_digest: str,
        _before_commit: Any = None,
    ) -> dict[str, Any]:
        context = validate("execution_context", context)
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            self._cas(row, expected_revision)
            if row["state"] not in {"queued", "waiting_resources", "awaiting_input"} or self._holds(conn, task_id):
                raise PersonalError(ErrorCode.HOLD_ACTIVE)
            old = self._task(conn, task_id)
            if context["revision"] != next_counter(old["context"]["revision"]) or summary_digest != digest(
                {"task_id": task_id, "task_revision": expected_revision, "context": context, "budget": old["budget"]}
            ):
                raise PersonalError(ErrorCode.SUMMARY_CHANGED)
            context_digest = self._resolve_context(conn, context)
            for grant_row in conn.execute("SELECT id,body FROM grants WHERE task_id=?", (task_id,)):
                grant = decode(grant_row[1])
                if grant["parent_authorization_ref"] is not None:
                    parent = self._authorization(conn, grant["parent_authorization_ref"])
                    if parent["exports"][grant["authorization_export_index"]]["context"] != context:
                        raise PersonalError(ErrorCode.SCOPE_DENIED)
                grant["context"], grant["revision"] = context, next_counter(grant["revision"])
                conn.execute("UPDATE grants SET body=? WHERE id=?", (encode(grant), grant_row[0]))
            if _before_commit is not None:
                _before_commit(conn)
            self._change(
                conn,
                row,
                "replan",
                {"old_context": row["context_digest"], "new_context": context_digest, "summary_digest": summary_digest},
                context_digest=context_digest,
            )
            return self._task(conn, task_id)

    def _reserve_action(
        self, conn: sqlite3.Connection, task_id: str, action_key: str, tokens: int, active_ms: int
    ) -> None:
        validate("personal_id", action_key)
        integer(tokens, maximum=65536)
        integer(active_ms, maximum=3600000)
        prior = conn.execute(
            "SELECT tokens,active_ms FROM action_ledger WHERE task_id=? AND action_key=?", (task_id, action_key)
        ).fetchone()
        if prior:
            if tuple(prior) != (tokens, active_ms):
                raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            return
        row = self._task_row(conn, task_id)
        if row["state"] in TERMINAL:
            raise PersonalError(ErrorCode.REVISION_CONFLICT)
        budget = decode(row["budget"])
        if timestamp(utc_now()) >= timestamp(budget["wall_deadline"]):
            raise PersonalError(ErrorCode.BUDGET_EXHAUSTED)
        guard = getattr(self, "campaign11_guard", None)
        if guard:
            guard(conn, actions=1, canonical_ms=active_ms, charged_tokens=tokens)
        conn.execute(
            "INSERT INTO action_ledger VALUES(?,?,?,?, 'reserved',NULL,NULL)", (task_id, action_key, tokens, active_ms)
        )
        budget = self._ledger_projection(conn, task_id, budget)
        self._change(conn, row, "action_reserved", {"action_key": action_key}, budget=encode(budget))

    @staticmethod
    def _ledger_projection(conn: sqlite3.Connection, task_id: str, budget: dict[str, Any]) -> dict[str, Any]:
        rows = list(conn.execute("SELECT * FROM action_ledger WHERE task_id=?", (task_id,)))
        budget.update(
            {
                "reserved_actions": sum(r["state"] == "reserved" for r in rows),
                "used_actions": sum(r["state"] != "reserved" for r in rows),
                "charged_tokens": sum(r["actual_tokens"] if r["state"] == "charged" else r["tokens"] for r in rows),
                "active_ms": sum(r["actual_ms"] if r["state"] == "charged" else r["active_ms"] for r in rows),
            }
        )
        validate("budget", budget)
        return budget

    def reserve_action(self, task_id: str, action_key: str, *, tokens: int, active_ms: int) -> dict[str, Any]:
        integer(tokens, maximum=65536)
        integer(active_ms, maximum=3600000)
        with self.transaction() as conn:
            self._reserve_action(conn, task_id, action_key, tokens, active_ms)
            return self._task(conn, task_id)["budget"]  # type: ignore[no-any-return]

    def settle_action(
        self, task_id: str, action_key: str, *, tokens: int | None, active_ms: int | None
    ) -> dict[str, Any]:
        if (tokens is None) != (active_ms is None):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if tokens is not None:
            integer(tokens, maximum=65536)
            integer(active_ms, maximum=3600000)
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM action_ledger WHERE task_id=? AND action_key=?", (task_id, action_key)
            ).fetchone()
            if not row:
                raise PersonalError(ErrorCode.MISSING_ENTITY)
            state = "unknown" if tokens is None else "charged"
            if tokens is not None and (tokens > row["tokens"] or active_ms > row["active_ms"]):
                raise PersonalError(ErrorCode.BUDGET_EXHAUSTED)
            if row["state"] == "charged":
                if (tokens, active_ms) != (row["actual_tokens"], row["actual_ms"]):
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            elif row["state"] != state or tokens is not None:
                task = self._task_row(conn, task_id)
                if task["state"] in TERMINAL:
                    # Terminal totals are immutable; store late evidence on action, not a restarted Task.
                    raise PersonalError(ErrorCode.REVISION_CONFLICT)
                conn.execute(
                    "UPDATE action_ledger SET state=?,actual_tokens=?,actual_ms=? WHERE task_id=? AND action_key=?",
                    (state, tokens, active_ms, task_id, action_key),
                )
                budget = self._ledger_projection(conn, task_id, decode(task["budget"]))
                self._change(
                    conn,
                    task,
                    "action_settled",
                    {"action_key": action_key, "classification": state},
                    budget=encode(budget),
                )
            return self._task(conn, task_id)["budget"]  # type: ignore[no-any-return]

    def grant(self, grant_id: str) -> dict[str, Any]:
        with self.transaction() as conn:
            row = conn.execute("SELECT task_id,body FROM grants WHERE id=?", (grant_id,)).fetchone()
            if not row:
                raise PersonalError(ErrorCode.MISSING_ENTITY)
            body = validate("grant", decode(row["body"]))
            task_id = row["task_id"]
        body["budget"] = self.task(task_id)["budget"]
        return body  # type: ignore[no-any-return]

    def create_attempt(self, task_id: str, action_key: str, *, epoch: int, dispatch_digest: str) -> dict[str, Any]:
        validate("artifact_pin", {"id": new_id(), "sha256": dispatch_digest})
        integer(epoch)
        with self.transaction() as conn:
            old = conn.execute(
                "SELECT * FROM attempts WHERE task_id=? AND action_key=?", (task_id, action_key)
            ).fetchone()
            if old:
                if (old["epoch"], old["dispatch_digest"]) != (epoch, dispatch_digest):
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                return dict(old)
            row = self._task_row(conn, task_id)
            self._start_guards(conn, row)
            if (
                row["state"] != "running"
                or not conn.execute(
                    "SELECT 1 FROM action_ledger WHERE task_id=? AND action_key=? AND state='reserved'",
                    (task_id, action_key),
                ).fetchone()
            ):
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            attempt_id = new_id()
            conn.execute(
                "INSERT INTO attempts VALUES(?,?,?,?,?,?,NULL,'pending')",
                (attempt_id, task_id, action_key, row["context_digest"], epoch, dispatch_digest),
            )
            self._change(conn, row, "attempt_prepared", {"attempt_id": attempt_id, "action_key": action_key})
            return dict(conn.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone())

    def map_run(self, attempt_id: str, run_id: str) -> dict[str, Any]:
        validate("daemon_run_id", run_id)
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
            if not row:
                raise PersonalError(ErrorCode.MISSING_ENTITY)
            if row["run_id"] is not None and row["run_id"] != run_id:
                raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            conn.execute("UPDATE attempts SET run_id=?,classification='known' WHERE id=?", (run_id, attempt_id))
            return dict(conn.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone())

    def append_log(self, task_id: str, action_key: str, chunk: bytes) -> int:
        if type(chunk) is not bytes or len(chunk) > LOG_BYTES:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        with self.transaction() as conn:
            old = conn.execute(
                "SELECT body FROM action_logs WHERE task_id=? AND action_key=?", (task_id, action_key)
            ).fetchone()
            body = (old[0] if old else b"") + chunk
            if len(body) > LOG_BYTES:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            body = redact_text(body.decode("utf-8", errors="replace")).encode("utf-8")
            if len(body) > LOG_BYTES:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            conn.execute(
                "INSERT INTO action_logs VALUES(?,?,?) ON CONFLICT(task_id,action_key) DO UPDATE SET body=excluded.body",
                (task_id, action_key, body),
            )
            return len(body)
