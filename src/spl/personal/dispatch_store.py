"""Stage04 additive, trusted commands over the existing Task/grant/action ledger.

Only the Local composition/controller calls these methods. Browser bodies never
supply documents, proofs, permission records, process identities or result data.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
import sqlite3
from jsonschema import Draft202012Validator
from referencing import Registry

from .database import decode, encode
from .dispatch_contract import data_schema, document
from .domain import TERMINAL
from .errors import ErrorCode, PersonalError
from .store import PersonalStore
from .validation import canonical, digest, integer, new_id, next_counter, timestamp, utc_now, validate


class DispatchStore(PersonalStore):
    def configure_profile(
        self,
        core: dict[str, Any],
        *,
        result_schema: dict[str, Any],
        max_runtime_ms: int = 3000,
        max_text_bytes: int = 4096,
        expires_at: str | None = None,
    ) -> str:
        """Explicit trusted-owner setup, never reachable through HTTP or import."""
        data_schema(result_schema)
        integer(max_runtime_ms, minimum=100, maximum=5000)
        integer(max_text_bytes, minimum=1, maximum=4096)
        if (
            core.get("kind") != "function"
            or core.get("distributions")
            or core.get("runtime_config", {}).get("mode", "venv") != "venv"
        ):
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
        if not self.core_version_exists(core["version_id"]):
            raise PersonalError(ErrorCode.PIN_MISSING)
        expires_at = expires_at or (timestamp(utc_now()) + timedelta(hours=24)).isoformat().replace("+00:00", "Z")
        if not timestamp(utc_now()) < timestamp(expires_at) <= timestamp(utc_now()) + timedelta(days=30):
            raise PersonalError(ErrorCode.REVOKED)
        tool = {
            "id": new_id(),
            "revision": 1,
            "object_version_id": core["version_id"],
            "argument_schema": {
                "type": "object",
                "properties": {"text": {"type": "string", "maxLength": max_text_bytes}},
                "required": ["text"],
                "additionalProperties": False,
            },
            "effects": "read_selected_write_task",
            "targets": ["selected_inputs", "task_outputs"],
        }
        tool["digest"] = digest(tool)
        profile = document(
            "dispatch_profile",
            {
                "version": 1,
                "id": new_id(),
                "installation_id": self.installation_id,
                "project_id": self.project_id,
                "owner_id": self.owner_id,
                "core_version_id": core["version_id"],
                "core_sha256": core["yaml_sha256"],
                "tool_digest": tool["digest"],
                "result_schema": result_schema,
                "max_runtime_ms": max_runtime_ms,
                "max_text_bytes": max_text_bytes,
                "max_result_bytes": 65536,
                "max_log_bytes": 65536,
                "reserved_active_ms": 15000,
                "effect_policy": "pure_task_outputs",
                "expires_at": expires_at,
            },
        )
        self.put_metadata("tool", tool)
        hashed = digest(profile)
        with self.transaction() as conn:
            conn.execute("INSERT INTO trusted_profiles VALUES(?,?)", (hashed, encode(profile)))
            conn.execute("INSERT INTO tool_permissions VALUES(?,1,0,?)", (hashed, expires_at))
        return hashed

    def profile(self, profile_digest: str, *, authorized: bool = True) -> dict[str, Any]:
        with self.transaction() as conn:
            return self._profile(conn, profile_digest, authorized=authorized)

    def _profile(self, conn: sqlite3.Connection, profile_digest: str, *, authorized: bool = True) -> dict[str, Any]:
        validate("artifact_pin", {"id": new_id(), "sha256": profile_digest})
        row = conn.execute("SELECT body FROM trusted_profiles WHERE digest=?", (profile_digest,)).fetchone()
        if row is None:
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
        profile = document("dispatch_profile", decode(row[0]))
        if (profile["installation_id"], profile["project_id"], profile["owner_id"]) != (
            self.installation_id,
            self.project_id,
            self.owner_id,
        ) or digest(profile) != profile_digest:
            raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
        if authorized:
            permission = conn.execute(
                "SELECT * FROM tool_permissions WHERE profile_digest=?", (profile_digest,)
            ).fetchone()
            if (
                permission is None
                or permission["revoked"]
                or timestamp(utc_now()) >= min(timestamp(permission["expires_at"]), timestamp(profile["expires_at"]))
            ):
                raise PersonalError(ErrorCode.REVOKED)
        return profile

    def set_profile_permission(self, profile_digest: str, *, expected_revision: int, revoked: bool) -> int:
        """Trusted owner revocation; code pin/publication alone cannot call this."""
        integer(expected_revision, minimum=1)
        if type(revoked) is not bool:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        with self.transaction() as conn:
            self._profile(conn, profile_digest, authorized=False)
            old = conn.execute(
                "SELECT revision FROM tool_permissions WHERE profile_digest=?", (profile_digest,)
            ).fetchone()[0]
            if old != expected_revision:
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=old)
            revision = next_counter(old)
            conn.execute(
                "UPDATE tool_permissions SET revision=?,revoked=? WHERE profile_digest=?",
                (revision, int(revoked), profile_digest),
            )
            return revision

    def set_execution_gates(self, *, enabled: bool, paused: bool | None = None) -> None:
        if type(enabled) is not bool or (paused is not None and type(paused) is not bool):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        with self.transaction() as conn:
            if paused is None:
                conn.execute("UPDATE dispatch_control SET enabled=? WHERE id=1", (int(enabled),))
            else:
                conn.execute("UPDATE dispatch_control SET enabled=?,paused=? WHERE id=1", (int(enabled), int(paused)))

    def _qualified_task(self, conn: sqlite3.Connection, row: sqlite3.Row, profile_digest: str) -> dict[str, Any]:
        from .restore15 import require_new

        require_new(self.home, "task", row["id"])
        if conn.execute("SELECT 1 FROM task08_work WHERE task_id=?", (row["id"],)).fetchone():
            from .task_tools import tool_authorization

            return tool_authorization(self, conn, row, profile_digest)[0]
        profile = self._profile(conn, profile_digest)
        snapshot = decode(row["snapshot"])
        ctx = snapshot["context"]
        if (
            ctx["route"] != "deterministic_core"
            or ctx["object_version_ids"] != [profile["core_version_id"]]
            or ctx["tool_digests"] != [profile["tool_digest"]]
            or snapshot["scope"]["tool_digests"] != ctx["tool_digests"]
            or snapshot["scope"]["effects"] != "read_selected_write_task"
            or snapshot["payload"]["kind"] != "freeform"
            or snapshot["scope"]["input_refs"]
            or snapshot["payload"]["input_refs"]
        ):
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
        if len(row["original_request"].encode("utf-8")) > profile["max_text_bytes"]:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        self._start_guards(conn, row)
        grants = list(conn.execute("SELECT body FROM grants WHERE task_id=?", (row["id"],)))
        if len(grants) != 1:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        grant = validate("grant", decode(grants[0][0]))
        budget = decode(row["budget"])
        if (
            grant["root_task_id"] != row["id"]
            or grant["installation_id"] != self.installation_id
            or grant["owner_id"] != self.owner_id
            or grant["issuer_id"] != self.owner_id
            or grant["caller_id"] != self.owner_id
            or grant["context"] != ctx
            or grant["effects"] != snapshot["scope"]["effects"]
            or grant["input_refs"] != snapshot["scope"]["input_refs"]
            or grant["output_namespace"] != "task:" + row["id"]
            or any(grant["budget"][k] != budget[k] for k in ["max_actions", "max_tokens", "max_active_ms"])
            or len(canonical({"text": row["original_request"]})) > grant["max_argument_bytes"]
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        tools = [decode(r[0]) for r in conn.execute("SELECT body FROM metadata WHERE kind='tool'")]
        tool = next((t for t in tools if t["digest"] == profile["tool_digest"]), None)
        if tool is None or not Draft202012Validator(tool["argument_schema"], registry=Registry()).is_valid(
            {"text": row["original_request"]}
        ):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return profile

    def _dispatch_budget(
        self, conn: sqlite3.Connection, row: sqlite3.Row, profile: dict[str, Any], *, retry: bool
    ) -> None:
        """Pure cost check before physical admission; prepare repeats it atomically.

        The initial admission already owns one zero-cost action marker. A retry
        needs an additional action. Neither this check nor host waiting charges it.
        """
        budget = self._ledger_projection(conn, row["id"], decode(row["budget"]))
        actions = budget["used_actions"] + budget["reserved_actions"] + int(retry)
        if (
            actions > budget["max_actions"]
            or budget["active_ms"] + profile["reserved_active_ms"] > budget["max_active_ms"]
        ):
            raise PersonalError(ErrorCode.BUDGET_EXHAUSTED)

    @staticmethod
    def _dispatch(row: sqlite3.Row) -> dict[str, Any]:
        return {
            **dict(row),
            "document": decode(row["document"]),
            "result": decode(row["result"]) if row["result"] else None,
        }

    def dispatch(self, task_id: str, attempt_id: str | None = None) -> dict[str, Any] | None:
        with self.transaction() as conn:
            self._task_row(conn, task_id)
            row = (
                conn.execute(
                    "SELECT * FROM dispatches WHERE task_id=? AND attempt_id=?", (task_id, attempt_id)
                ).fetchone()
                if attempt_id
                else conn.execute(
                    "SELECT * FROM dispatches WHERE task_id=? ORDER BY rowid DESC LIMIT 1", (task_id,)
                ).fetchone()
            )
            return self._dispatch(row) if row else None

    def prepare_dispatch(
        self, task_id: str, profile_digest: str, *, expected_revision: int, previous_attempt_id: str | None = None
    ) -> dict[str, Any]:
        integer(expected_revision, minimum=1)
        if previous_attempt_id is not None:
            validate("personal_id", previous_attempt_id)
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            last = conn.execute(
                "SELECT * FROM dispatches WHERE task_id=? ORDER BY rowid DESC LIMIT 1", (task_id,)
            ).fetchone()
            # Immutable intent replay precedes stale CAS; retry is a distinct explicit command.
            if last and (previous_attempt_id is None or last["attempt_id"] != previous_attempt_id):
                if last["profile_digest"] != profile_digest:
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                if previous_attempt_id is not None:
                    prior = conn.execute(
                        "SELECT 1 FROM dispatches WHERE task_id=? AND attempt_id=?", (task_id, previous_attempt_id)
                    ).fetchone()
                    if not prior:
                        raise PersonalError(ErrorCode.REVISION_CONFLICT)
                return self._dispatch(last)
            self._cas(row, expected_revision)
            profile = self._qualified_task(conn, row, profile_digest)
            gates = conn.execute("SELECT * FROM dispatch_control WHERE id=1").fetchone()
            if not gates["enabled"] or gates["paused"]:
                raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
            self._dispatch_budget(conn, row, profile, retry=last is not None)
            if last:
                if last["state"] != "retryable" or row["state"] != "waiting_resources" or self._holds(conn, task_id):
                    raise PersonalError(ErrorCode.HOLD_ACTIVE)
                action_key = new_id()
                self._reserve_action(conn, task_id, action_key, 0, profile["reserved_active_ms"])
                row = self._task_row(conn, task_id)
                outbox_id = new_id()
                conn.execute(
                    "INSERT INTO outbox VALUES(?,?,?,?,'pending')",
                    (outbox_id, task_id, action_key, encode({"kind": "dispatch_preparing"})),
                )
            else:
                if row["state"] != "queued":
                    raise PersonalError(ErrorCode.REVISION_CONFLICT)
                outbox = conn.execute("SELECT * FROM outbox WHERE task_id=?", (task_id,)).fetchall()
                if (
                    len(outbox) != 1
                    or outbox[0]["state"] != "pending"
                    or decode(outbox[0]["payload"]).get("kind") != "admission_plan"
                ):
                    raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
                action_key = outbox[0]["action_key"]
                outbox_id = outbox[0]["id"]
                action = conn.execute(
                    "SELECT * FROM action_ledger WHERE task_id=? AND action_key=?", (task_id, action_key)
                ).fetchone()
                if action is None or (action["tokens"], action["active_ms"], action["state"]) != (0, 0, "reserved"):
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                guard = getattr(self, "campaign11_guard", None)
                if guard:
                    guard(conn, canonical_ms=profile["reserved_active_ms"])
                conn.execute(
                    "UPDATE action_ledger SET active_ms=? WHERE task_id=? AND action_key=?",
                    (profile["reserved_active_ms"], task_id, action_key),
                )
                projected = self._ledger_projection(conn, task_id, decode(row["budget"]))
                self._change(
                    conn,
                    row,
                    "action_materialized",
                    {"action_key": action_key, "active_ms": profile["reserved_active_ms"]},
                    budget=encode(projected),
                )
                row = self._task_row(conn, task_id)
            epoch = next_counter(gates["epoch"])
            attempt_id = new_id()
            grant_row = conn.execute("SELECT body FROM grants WHERE task_id=?", (task_id,)).fetchone()
            grant = decode(grant_row[0])
            permission = conn.execute(
                "SELECT * FROM tool_permissions WHERE profile_digest=?", (profile_digest,)
            ).fetchone()
            task08 = conn.execute("SELECT 1 FROM task08_work WHERE task_id=?", (task_id,)).fetchone() is not None
            arguments = {"text": row["original_request"]}
            if task08:
                from .task_tools import tool_authorization

                _, arguments = tool_authorization(self, conn, row, profile_digest)
            doc = document(
                "dispatch_document",
                {
                    "capability_version": 2 if task08 else 1,
                    "scope": {
                        "installation_id": self.installation_id,
                        "project_id": self.project_id,
                        "owner_id": self.owner_id,
                        "caller_id": grant["caller_id"],
                    },
                    "key": attempt_id,
                    "task_id": task_id,
                    "attempt_id": attempt_id,
                    "action_key": action_key,
                    "accepted_epoch": epoch,
                    "profile_digest": profile_digest,
                    "authorization_revision": permission["revision"],
                    "authorization_expires_at": permission["expires_at"],
                    "core_version_id": profile["core_version_id"],
                    "core_sha256": profile["core_sha256"],
                    "tool_digest": profile["tool_digest"],
                    "context": decode(row["snapshot"])["context"],
                    "grant": grant,
                    "arguments": arguments,
                    "effect_policy": "pure_task_outputs",
                    "output_namespace": "task:" + task_id,
                    "deadline": decode(row["budget"])["wall_deadline"],
                    "cost": {"tokens": 0, "active_ms": profile["reserved_active_ms"]},
                },
            )
            hashed = digest(doc)
            conn.execute(
                "INSERT INTO attempts VALUES(?,?,?,?,?,?,NULL,'pending')",
                (attempt_id, task_id, action_key, row["context_digest"], epoch, hashed),
            )
            conn.execute(
                "INSERT INTO dispatches(attempt_id,task_id,action_key,epoch,profile_digest,document,digest,state,reason) VALUES(?,?,?,?,?,?,?,'prepared','dispatch_pending')",
                (attempt_id, task_id, action_key, epoch, profile_digest, encode(doc), hashed),
            )
            conn.execute(
                "UPDATE outbox SET payload=? WHERE id=?",
                (encode({"kind": "trusted_dispatch", "attempt_id": attempt_id, "digest": hashed}), outbox_id),
            )
            conn.execute("UPDATE dispatch_control SET epoch=? WHERE id=1", (epoch,))
            self._change(
                conn,
                row,
                "dispatch_prepared",
                {"attempt_id": attempt_id, "epoch": epoch, "digest": hashed},
                phase="preparing",
                reason="dispatch_pending",
            )
            self._hit("dispatch_prepare_before_commit")
            result = self._dispatch(
                conn.execute("SELECT * FROM dispatches WHERE attempt_id=?", (attempt_id,)).fetchone()
            )
        self._hit("dispatch_prepare_ack")
        return result

    def bind_dispatch(self, task_id: str, receipt: dict[str, Any]) -> dict[str, Any]:
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            dispatch = conn.execute(
                "SELECT * FROM dispatches WHERE task_id=? AND attempt_id=?", (task_id, receipt.get("key"))
            ).fetchone()
            if dispatch is None:
                raise PersonalError(ErrorCode.MISSING_ENTITY)
            doc = decode(dispatch["document"])
            if (receipt.get("scope"), receipt.get("digest"), receipt.get("accepted_epoch")) != (
                doc["scope"],
                dispatch["digest"],
                dispatch["epoch"],
            ):
                raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
            run_id = receipt.get("run_id")
            if run_id is not None:
                validate("daemon_run_id", run_id)
            if dispatch["run_id"] is not None:
                if dispatch["run_id"] != run_id:
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                return self._dispatch(dispatch)
            if dispatch["state"] not in {"prepared", "cancel_requested"}:
                return self._dispatch(dispatch)
            if receipt.get("state") == "cancelled" and run_id is None:
                conn.execute(
                    "UPDATE outbox SET state='suppressed' WHERE task_id=? AND action_key=?",
                    (task_id, dispatch["action_key"]),
                )
                conn.execute(
                    "UPDATE dispatches SET state='cancel_requested',cancel_requested=1 WHERE attempt_id=?",
                    (dispatch["attempt_id"],),
                )
            elif receipt.get("state") == "accepted" and run_id:
                conn.execute(
                    "UPDATE attempts SET run_id=?,classification='known' WHERE id=?", (run_id, dispatch["attempt_id"])
                )
                conn.execute(
                    "UPDATE dispatches SET run_id=?,state=CASE WHEN cancel_requested=1 THEN 'cancel_requested' ELSE 'bound' END WHERE attempt_id=?",
                    (run_id, dispatch["attempt_id"]),
                )
                conn.execute(
                    "UPDATE outbox SET state='acked' WHERE task_id=? AND action_key=?",
                    (task_id, dispatch["action_key"]),
                )
            else:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if row["state"] not in TERMINAL:
                self._change(
                    conn,
                    row,
                    "dispatch_bound",
                    {"attempt_id": dispatch["attempt_id"], "run_id": run_id, "receipt": receipt},
                )
            self._hit("dispatch_bind_before_commit")
            return self._dispatch(
                conn.execute("SELECT * FROM dispatches WHERE attempt_id=?", (dispatch["attempt_id"],)).fetchone()
            )

    def request_cancel(self, task_id: str, *, expected_revision: int) -> dict[str, Any]:
        integer(expected_revision, minimum=1)
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            if row["state"] in TERMINAL or row["state"] == "cancel_requested":
                return self._task(conn, task_id)
            self._cas(row, expected_revision)
            conn.execute(
                "UPDATE dispatches SET cancel_requested=1,state=CASE WHEN state IN('prepared','bound','running') THEN 'cancel_requested' ELSE state END WHERE task_id=? AND state NOT IN('terminal','retryable')",
                (task_id,),
            )
            self._change(
                conn, row, "cancel_intent", {}, state="cancel_requested", phase="cancelling", reason="cancel_requested"
            )
            self._hit("dispatch_cancel_before_commit")
            return self._task(conn, task_id)

    def start_dispatch(
        self, task_id: str, attempt_id: str, writer_token: str, process: dict[str, Any], start: Any
    ) -> None:
        """Actual ready child witness + daemon fence callback, under Personal start/cancel lock."""
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            d = conn.execute(
                "SELECT * FROM dispatches WHERE task_id=? AND attempt_id=?", (task_id, attempt_id)
            ).fetchone()
            if (
                d is None
                or d["run_id"] is None
                or d["cancel_requested"]
                or row["state"] not in {"queued", "waiting_resources"}
            ):
                raise PersonalError(ErrorCode.REVOKED)
            profile = self._qualified_task(conn, row, d["profile_digest"])
            doc = decode(d["document"])
            permission = conn.execute(
                "SELECT * FROM tool_permissions WHERE profile_digest=?", (d["profile_digest"],)
            ).fetchone()
            gates = conn.execute("SELECT * FROM dispatch_control WHERE id=1").fetchone()
            if not gates["enabled"] or gates["paused"] or permission["revision"] != doc["authorization_revision"]:
                raise PersonalError(ErrorCode.REVOKED)
            if profile["core_sha256"] != doc["core_sha256"] or digest(doc) != d["digest"]:
                raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
            from .fleet_target110 import start_guard

            start_guard(self, conn, row, physical=True)
            start()  # Verified ready child and same immutable inbox/Run/epoch; no nested Personal transaction.
            conn.execute(
                "UPDATE dispatches SET writer_token=?,state='running',reason='tool_running' WHERE attempt_id=?",
                (writer_token, attempt_id),
            )
            self._change(
                conn,
                row,
                "process_started",
                {"attempt_id": attempt_id, "run_id": d["run_id"], "epoch": d["epoch"], "process": process},
                state="running",
                phase="tool",
                reason="tool_running",
            )
            self._hit("dispatch_start_before_commit")

    def adopt_dispatch(self, task_id: str, attempt_id: str, writer_token: str, owns_writer: Any) -> None:
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            d = conn.execute(
                "SELECT * FROM dispatches WHERE task_id=? AND attempt_id=?", (task_id, attempt_id)
            ).fetchone()
            if d is None or row["state"] in TERMINAL or d["result"] is not None or not owns_writer():
                raise PersonalError(ErrorCode.REVISION_CONFLICT)
            conn.execute("UPDATE dispatches SET writer_token=? WHERE attempt_id=?", (writer_token, attempt_id))

    def finish_dispatch(
        self, task_id: str, attempt_id: str, *, writer_token: str, outcome: dict[str, Any]
    ) -> dict[str, Any]:
        """Verified daemon outcome -> ledger/output/terminal CAS in one Personal commit."""
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            d = conn.execute(
                "SELECT * FROM dispatches WHERE task_id=? AND attempt_id=?", (task_id, attempt_id)
            ).fetchone()
            if d is None:
                raise PersonalError(ErrorCode.MISSING_ENTITY)
            if d["result"] is not None:
                return self._task(conn, task_id)
            if row["state"] in TERMINAL:
                raise PersonalError(ErrorCode.REVISION_CONFLICT)
            latest = conn.execute(
                "SELECT attempt_id FROM dispatches WHERE task_id=? ORDER BY rowid DESC LIMIT 1", (task_id,)
            ).fetchone()[0]
            if (
                latest != attempt_id
                or d["writer_token"] not in (None, writer_token)
                or outcome.get("run_id") != d["run_id"]
                or outcome.get("epoch") != d["epoch"]
            ):
                raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
            kind = outcome["status"]
            active = outcome.get("active_ms")
            unknown = kind == "needs_review" or type(active) is not int or active > 15000 or active < 0
            if kind == "succeeded":
                ref = outcome.get("artifact")
                if (
                    not ref
                    or self._artifact(conn, ref["id"]) != ref
                    or not conn.execute(
                        "SELECT 1 FROM artifact_roots WHERE artifact_id=? AND kind='task_output' AND root_id=?",
                        (ref["id"], task_id),
                    ).fetchone()
                ):
                    raise PersonalError(ErrorCode.RESULT_INVALID)
            conn.execute(
                "UPDATE action_ledger SET state=?,actual_tokens=?,actual_ms=? WHERE task_id=? AND action_key=?",
                (
                    "unknown" if unknown else "charged",
                    None if unknown else 0,
                    None if unknown else active,
                    task_id,
                    d["action_key"],
                ),
            )
            budget = self._ledger_projection(conn, task_id, decode(row["budget"]))
            if unknown:
                if d["hold_id"]:
                    return self._task(conn, task_id)
                hold_id = new_id()
                conn.execute("INSERT INTO holds VALUES(?,?,?,0,NULL)", (hold_id, task_id, digest(outcome)))
                conn.execute("UPDATE dispatches SET hold_id=? WHERE attempt_id=?", (hold_id, attempt_id))
                state, phase, reason = "needs_review", "review", "process_or_usage_unknown"
            elif kind == "succeeded":
                state, phase, reason = "succeeded", "complete", "validated_result"
            elif kind == "cancelled":
                state, phase, reason = "cancelled", "complete", "proven_ended"
            elif kind == "retryable":
                state, phase, reason = "waiting_resources", "safe_retry", "tool_failed_retry_available"
            else:
                state, phase, reason = "failed", "complete", outcome.get("reason", "tool_failed")
            if not unknown and d["hold_id"]:
                conn.execute(
                    "UPDATE holds SET resolved=1,resolution_digest=? WHERE id=?", (digest(outcome), d["hold_id"])
                )
            if not unknown and self._holds(conn, task_id):
                raise PersonalError(ErrorCode.HOLD_ACTIVE)
            conn.execute(
                "UPDATE dispatches SET state=?,reason=?,result=? WHERE attempt_id=?",
                (
                    "needs_review" if unknown else "retryable" if kind == "retryable" else "terminal",
                    reason,
                    None if unknown else encode(outcome),
                    attempt_id,
                ),
            )
            conn.execute(
                "UPDATE attempts SET classification=? WHERE id=?", ("unknown" if unknown else "known", attempt_id)
            )
            if conn.execute("SELECT 1 FROM task08_work WHERE task_id=?", (task_id,)).fetchone():
                conn.execute("UPDATE task08_work SET result=? WHERE task_id=?", (encode(outcome), task_id))
                conn.execute(
                    "UPDATE task08_actions SET state=?,result=?,retained_bytes=? WHERE task_id=? AND kind='tool'",
                    (
                        "unknown" if unknown else "completed",
                        encode(outcome),
                        65536 if unknown else outcome.get("artifact", {}).get("bytes", 0),
                        task_id,
                    ),
                )
            self._change(
                conn,
                row,
                "dispatch_outcome",
                {"attempt_id": attempt_id, "outcome": outcome},
                state=state,
                phase=phase,
                reason=reason,
                budget=encode(budget),
            )
            self._hit("dispatch_terminal_before_commit")
            return self._task(conn, task_id)

    def defer_dispatch(self, task_id: str, code: ErrorCode) -> None:
        """Observable typed diagnostic, never a terminal refusal or usage proof."""
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            if row["state"] in TERMINAL or row["reason"] == code.value:
                return
            self._change(conn, row, "dispatch_deferred", {"reason": code.value}, reason=code.value)

    def finish_unprepared_cancel(self, task_id: str) -> dict[str, Any]:
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            if row["state"] in TERMINAL:
                return self._task(conn, task_id)
            if self._holds(conn, task_id):
                raise PersonalError(ErrorCode.HOLD_ACTIVE)
            outbox = conn.execute("SELECT * FROM outbox WHERE task_id=?", (task_id,)).fetchall()
            actions = conn.execute("SELECT * FROM action_ledger WHERE task_id=?", (task_id,)).fetchall()
            # Positive admission-only lineage, not mere absence of a dispatch.
            if (
                row["state"] != "cancel_requested"
                or conn.execute("SELECT 1 FROM dispatches WHERE task_id=?", (task_id,)).fetchone()
                or conn.execute("SELECT 1 FROM attempts WHERE task_id=?", (task_id,)).fetchone()
                or conn.execute(
                    "SELECT 1 FROM task_events WHERE task_id=? AND "
                    "(kind IN ('process_started','attempt_prepared') OR "
                    "(kind='transition' AND json_extract(body,'$.state')='running'))",
                    (task_id,),
                ).fetchone()
                or len(outbox) != 1
                or len(actions) != 1
                or outbox[0]["state"] != "pending"
                or decode(outbox[0]["payload"]).get("kind") != "admission_plan"
                or set(decode(outbox[0]["payload"])) != {"kind", "context_digest", "grant_id"}
                or decode(outbox[0]["payload"])["context_digest"] != digest(decode(row["snapshot"])["context"])
                or not conn.execute(
                    "SELECT 1 FROM grants WHERE id=? AND task_id=?",
                    (decode(outbox[0]["payload"])["grant_id"], task_id),
                ).fetchone()
                or outbox[0]["action_key"] != actions[0]["action_key"]
                or (actions[0]["tokens"], actions[0]["active_ms"], actions[0]["state"]) != (0, 0, "reserved")
                or (actions[0]["actual_tokens"], actions[0]["actual_ms"]) != (None, None)
                or not conn.execute(
                    "SELECT 1 FROM operations WHERE task_id=? AND key=? AND status='accepted'",
                    (task_id, outbox[0]["action_key"]),
                ).fetchone()
            ):
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            conn.execute("UPDATE outbox SET state='suppressed' WHERE task_id=? AND state='pending'", (task_id,))
            conn.execute(
                "UPDATE action_ledger SET state='charged',actual_tokens=0,actual_ms=0 WHERE task_id=? AND state='reserved' AND tokens=0 AND active_ms=0",
                (task_id,),
            )
            budget = self._ledger_projection(conn, task_id, decode(row["budget"]))
            self._change(
                conn,
                row,
                "unstarted_cancel",
                {},
                state="cancelled",
                phase="complete",
                reason="never_dispatched",
                budget=encode(budget),
            )
            return self._task(conn, task_id)

    def cancel_safe_failure(self, task_id: str) -> dict[str, Any]:
        with self.transaction() as conn:
            row = self._task_row(conn, task_id)
            if row["state"] in TERMINAL:
                return self._task(conn, task_id)
            d = conn.execute(
                "SELECT * FROM dispatches WHERE task_id=? ORDER BY rowid DESC LIMIT 1", (task_id,)
            ).fetchone()
            if (
                row["state"] != "cancel_requested"
                or d is None
                or d["state"] != "retryable"
                or d["result"] is None
                or self._holds(conn, task_id)
            ):
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            self._change(
                conn,
                row,
                "cancel_after_known_failure",
                {"attempt_id": d["attempt_id"]},
                state="cancelled",
                phase="complete",
                reason="stopped_after_safe_failure",
            )
            return self._task(conn, task_id)
