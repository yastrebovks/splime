"""Negotiated Personal inbox/Run commit B over the existing RegistryStore.

This is a server-owned producer seam, never a generic browser executor. Legacy
create_run/local-admissions keep their original guarantees and signatures.
"""

from __future__ import annotations

import fcntl
import os
import stat
from typing import Any, Callable, cast, Iterator
from contextlib import contextmanager

from spl.personal.database import decode, encode
from spl.personal.dispatch_contract import document
from spl.personal.errors import ErrorCode, PersonalError
from spl.personal.validation import digest, new_id
from spl.personal.deployment15 import core_operation15, guard_core_public15


class _Existing(Exception):
    pass


class PersonalAdmission:
    def __init__(
        self,
        registry: Any,
        scope: dict[str, str],
        *,
        authorize: Callable[[dict[str, Any]], None] | None = None,
        before_admit: Callable[[dict[str, Any]], None] | None = None,
        fault: Callable[[str], None] = lambda _: None,
    ):
        self.registry = registry
        self.storage = registry._storage
        self.scope = scope
        self.scoped = encode(scope)
        self.authorize = authorize
        self.before_admit = before_admit
        self.fault = fault

    @contextmanager
    def serial_admission(self) -> Iterator[None]:
        with core_operation15(self.registry.home):
            with self._serial_admission15():
                yield

    @contextmanager
    def _serial_admission15(self) -> Iterator[None]:
        path = self.registry.home / "personal-admission.lock"
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _check(self, value: dict[str, Any], capability_version: int) -> dict[str, Any]:
        if type(capability_version) is not int or capability_version not in (1, 2):
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
        value = document("dispatch_document", value)
        if value["capability_version"] != capability_version:
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
        if (
            value["scope"] != self.scope
            or value["key"] != value["attempt_id"]
            or value["grant"]["root_task_id"] != value["task_id"]
            or value["grant"]["caller_id"] != self.scope["caller_id"]
            or value["grant"]["installation_id"] != self.scope["installation_id"]
            or value["grant"]["owner_id"] != self.scope["owner_id"]
            or value["output_namespace"] != "task:" + value["task_id"]
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        if (
            value["context"] != value["grant"]["context"]
            or value["context"]["object_version_ids"] != [value["core_version_id"]]
            or value["context"]["tool_digests"] != [value["tool_digest"]]
            or value["grant"]["effects"] != "read_selected_write_task"
            or value["grant"]["output_namespace"] != value["output_namespace"]
            or (value["capability_version"] == 1 and value["grant"]["input_refs"])
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        return value

    def _row(self, conn: Any, key: str, hashed: str | None = None) -> Any:
        row = conn.execute(
            "SELECT * FROM personal_dispatch_inbox WHERE scope=? AND key=?", (self.scoped, key)
        ).fetchone()
        if row and hashed is not None and row["digest"] != hashed:
            raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
        return row

    def view(self, key: str, hashed: str | None = None) -> dict[str, Any] | None:
        with self.storage._lock:
            row = self._row(self.storage._conn, key, hashed)
            if row is None:
                return None
            return {
                **dict(row),
                **{
                    n: decode(row[n]) if row[n] else None
                    for n in ["document", "receipt", "supervisor_identity", "child_identity", "outcome", "observation"]
                },
            }

    def required(self, key: str, hashed: str) -> dict[str, Any]:
        row = self.view(key, hashed)
        if row is None:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        return row

    def receipt(self, key: str, hashed: str) -> dict[str, Any] | None:
        row = self.view(key, hashed)
        return row["receipt"] if row else None

    def admit(self, value: dict[str, Any], *, capability_version: int = 1) -> dict[str, Any]:
        value = self._check(value, capability_version)
        hashed = digest(value)
        key = value["key"]
        # Managed callers must establish host proof before B, including trusted
        # direct inbox delivery. Keep host -> admission lock order; recheck the
        # immutable receipt under serial_admission after the preflight.
        old = self.receipt(key, hashed)
        if old is not None:
            return old
        if self.before_admit is not None:
            self.before_admit(value)
        with self.serial_admission():
            old = self.receipt(key, hashed)
            if old is not None:
                return old
            if self.authorize is None:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            self.authorize(value)
            try:
                core = self.registry.get_object_version(value["core_version_id"], include_yaml=False)
            except KeyError:
                raise PersonalError(ErrorCode.PIN_MISSING) from None
            if core["yaml_sha256"] != value["core_sha256"]:
                raise PersonalError(ErrorCode.PIN_MISSING)
            if (
                core.get("kind") != "function"
                or core.get("distributions")
                or core.get("runtime_config", {}).get("mode", "venv") != "venv"
            ):
                raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
            self.fault("dispatch_before_B")

            def commit(run: dict[str, Any]) -> None:
                # Deliberately NO with conn here: create_run owns this transaction.
                if self._row(self.storage._conn, key, hashed):
                    raise _Existing()
                receipt = {
                    "version": 1,
                    "scope": self.scope,
                    "key": key,
                    "digest": hashed,
                    "accepted_epoch": value["accepted_epoch"],
                    "run_id": run["id"],
                    "state": "accepted",
                    "commit_id": new_id(),
                }
                self.storage._conn.execute(
                    "INSERT INTO personal_dispatch_inbox(scope,key,digest,document,run_id,receipt,accepted_epoch,state) VALUES(?,?,?,?,?,?,?,'accepted')",
                    (self.scoped, key, hashed, encode(value), run["id"], encode(receipt), value["accepted_epoch"]),
                )
                self.fault("dispatch_B_before_commit")

            try:
                self.registry.runs.create_run(
                    core["name"],
                    object_version_id=value["core_version_id"],
                    kwargs=value["arguments"],
                    timeout_seconds=5,
                    keep=True,
                    report_local_run=False,
                    _precommit_check=commit,
                    _postcommit_confirm=lambda: self.fault("dispatch_B_after_commit"),
                    _personal_dispatch_marker={"scope_digest": digest(self.scope), "key": key, "digest": hashed},
                )
            except _Existing:
                pass
            result = self.receipt(key, hashed)
            if result is None:
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            return result

    def cancel(self, value: dict[str, Any]) -> dict[str, Any]:
        value = self._check(value, value.get("capability_version", 1))
        hashed = digest(value)
        key = value["key"]
        # The absence check and tombstone insert must serialize with commit B,
        # including across already-open RegistryStore connections/processes.
        with self.serial_admission(), self.storage._lock, self.storage._conn:
            row = self._row(self.storage._conn, key, hashed)
            if row is None:
                receipt = {
                    "version": 1,
                    "scope": self.scope,
                    "key": key,
                    "digest": hashed,
                    "accepted_epoch": value["accepted_epoch"],
                    "run_id": None,
                    "state": "cancelled",
                    "commit_id": new_id(),
                }
                self.storage._conn.execute(
                    "INSERT INTO personal_dispatch_inbox(scope,key,digest,document,receipt,accepted_epoch,state,cancel_requested) VALUES(?,?,?,?,?,?,'cancelled',1)",
                    (self.scoped, key, hashed, encode(value), encode(receipt), value["accepted_epoch"]),
                )
                return receipt
            if row["outcome"] is None:
                self.storage._conn.execute(
                    "UPDATE personal_dispatch_inbox SET cancel_requested=1 WHERE scope=? AND key=?", (self.scoped, key)
                )
            return cast(dict[str, Any], decode(row["receipt"]))

    def mutate(self, key: str, hashed: str, writer: str, changes: dict[str, Any]) -> dict[str, Any]:
        allowed = {"state", "child_identity", "start_permitted"}
        if set(changes) - allowed:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        with self.storage._lock, self.storage._conn:
            row = self._row(self.storage._conn, key, hashed)
            if row is None or row["writer_token"] != writer or row["outcome"] is not None:
                raise PersonalError(ErrorCode.REVISION_CONFLICT)
            assignments = ",".join(k + "=?" for k in changes)
            values = [encode(v) if k == "child_identity" else v for k, v in changes.items()]
            self.storage._conn.execute(
                f"UPDATE personal_dispatch_inbox SET {assignments} WHERE scope=? AND key=?", (*values, self.scoped, key)
            )
        return self.view(key, hashed) or {}

    def claim(self, key: str, hashed: str, identity: dict[str, Any], alive: Callable[[dict[str, Any]], bool]) -> str:
        with self.storage._lock, self.storage._conn:
            row = self._row(self.storage._conn, key, hashed)
            if row is None or row["run_id"] is None or row["outcome"] is not None:
                raise PersonalError(ErrorCode.REVISION_CONFLICT)
            old = decode(row["supervisor_identity"]) if row["supervisor_identity"] else None
            if old and alive(old):
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            token = new_id()
            self.storage._conn.execute(
                "UPDATE personal_dispatch_inbox SET writer_token=?,writer_epoch=writer_epoch+1,supervisor_identity=? WHERE scope=? AND key=?",
                (token, encode(identity), self.scoped, key),
            )
            return token

    def claim_control(self, key: str, hashed: str, *, no_start: bool, ended: Callable[[dict[str, Any]], bool]) -> str:
        """Claim bounded receipt settlement while the trusted host gate is held.

        This is not a supervisor identity or execution capability. The caller
        must already hold the positive host no-start / dual-ended proof fence.
        Existing witnesses are retained; no process is adopted or launched.
        """
        with self.storage._lock, self.storage._conn:
            row = self._row(self.storage._conn, key, hashed)
            if row is None or row["run_id"] is None:
                raise PersonalError(ErrorCode.REVISION_CONFLICT)
            if row["outcome"] is not None:
                return str(row["writer_token"] or "")
            supervisor = decode(row["supervisor_identity"]) if row["supervisor_identity"] else None
            child = decode(row["child_identity"]) if row["child_identity"] else None
            if supervisor is not None and not ended(supervisor):
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            if no_start:
                if not row["cancel_requested"] or row["start_permitted"] or child is not None:
                    raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            elif not row["start_permitted"] or child is None or not ended(child):
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            token = new_id()
            self.storage._conn.execute(
                "UPDATE personal_dispatch_inbox SET writer_token=?,writer_epoch=writer_epoch+1 WHERE scope=? AND key=?",
                (token, self.scoped, key),
            )
        self.fault("control_writer_after_commit")
        return token

    def settle_startup_refusal(
        self, key: str, hashed: str, proof: dict[str, Any], diagnostic: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """Non-executing settlement under the caller's correlated Host end fence.

        BEGIN IMMEDIATE serializes the no-GO check, control writer and terminal
        commit against claim/mark_started in every process. No witness is erased.
        """
        with self.storage._lock, self.storage._conn:
            self.storage._conn.execute("BEGIN IMMEDIATE")
            row = self._row(self.storage._conn, key, hashed)
            if row is None:
                raise PersonalError(ErrorCode.MISSING_ENTITY)
            if row["outcome"] is not None:
                return decode(row["outcome"])
            supervisor = decode(row["supervisor_identity"]) if row["supervisor_identity"] else None
            lineage = proof["lineage"]
            if (
                lineage["attempt_id"] != key
                or lineage["dispatch_digest"] != hashed
                or lineage["run_id"] != row["run_id"]
                or row["start_permitted"]
                or row["child_identity"] is not None
                or decode(row["document"])["task_id"] != lineage["task_id"]
                or (
                    supervisor is not None
                    and (
                        proof["preparation"] is None
                        or any(
                            supervisor.get(k) != proof["preparation"].get(k)
                            for k in ("pid", "start", "pgid", "boot", "nonce", "argv")
                        )
                    )
                )
            ):
                return None
            token = new_id()
            self.storage._conn.execute(
                "UPDATE personal_dispatch_inbox SET writer_token=?,writer_epoch=writer_epoch+1 WHERE scope=? AND key=?",
                (token, self.scoped, key),
            )
            outcome = {
                "run_id": row["run_id"],
                "epoch": row["accepted_epoch"],
                "status": "cancelled" if row["cancel_requested"] else "failed",
                "reason": "cancelled_before_start"
                if row["cancel_requested"]
                else diagnostic["primary"]["code"]
                if diagnostic
                else "startup_exited_before_GO",
                "active_ms": 0,
                "returncode": proof["wait"]["details"]["returncode"],
                "startup_reconciliation": {
                    "physical_proof": proof,
                    "diagnostic": diagnostic,
                    "core_GO": False,
                    "preparation_created": True,
                },
            }
            return self.complete(key, hashed, token, outcome)

    def observe_startup_unknown(self, key: str, hashed: str) -> dict[str, Any] | None:
        """Record uncertainty without acquiring a writer or finalizing usage."""
        with self.storage._lock, self.storage._conn:
            self.storage._conn.execute("BEGIN IMMEDIATE")
            row = self._row(self.storage._conn, key, hashed)
            if row is None or row["outcome"] or row["start_permitted"] or row["child_identity"]:
                return None
            outcome = {
                "run_id": row["run_id"],
                "epoch": row["accepted_epoch"],
                "status": "needs_review",
                "reason": "startup_end_or_receipt_unknown",
                "active_ms": None,
                "returncode": None,
            }
            return self.complete(key, hashed, row["writer_token"], outcome)

    def complete(self, key: str, hashed: str, writer: str, outcome: dict[str, Any]) -> dict[str, Any]:
        with self.storage._lock, self.storage._conn:
            row = self._row(self.storage._conn, key, hashed)
            if row is None:
                raise PersonalError(ErrorCode.MISSING_ENTITY)
            if row["outcome"] is not None:
                return cast(dict[str, Any], decode(row["outcome"]))
            if (
                row["writer_token"] != writer
                or outcome.get("run_id") != row["run_id"]
                or outcome.get("epoch") != row["accepted_epoch"]
            ):
                raise PersonalError(ErrorCode.REVISION_CONFLICT)
            if outcome["status"] == "needs_review":
                # Uncertain observation is not a terminal Run outcome. Keep the
                # compact identity and last actual Run state; future matching
                # evidence can reconcile without a new dispatch/compute.
                self.storage._conn.execute(
                    "UPDATE personal_dispatch_inbox SET observation=?,state='needs_review' WHERE scope=? AND key=?",
                    (encode(outcome), self.scoped, key),
                )
                return outcome
            # Legacy local Run semantics have no cancelled transition. The new
            # Task/inbox records cancellation; its Run ends failed with reason.
            status = {
                "succeeded": "succeeded",
                "cancelled": "failed",
                "retryable": "failed",
                "failed": "failed",
                "needs_review": "failed",
            }[outcome["status"]]
            run = self.storage._conn.execute("SELECT status FROM runs WHERE id=?", (row["run_id"],)).fetchone()
            if run is not None:
                if run["status"] not in {"queued", "running"}:
                    raise PersonalError(ErrorCode.REVISION_CONFLICT)
                self.storage._conn.execute(
                    "UPDATE runs SET status=?,finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),result_json=?,returncode=?,error=? WHERE id=?",
                    (
                        status,
                        encode({"result": outcome.get("value"), "artifacts": {}})
                        if outcome["status"] == "succeeded"
                        else None,
                        outcome.get("returncode"),
                        None if status == "succeeded" else outcome.get("reason", outcome["status"]),
                        row["run_id"],
                    ),
                )
            self.storage._conn.execute(
                "UPDATE personal_dispatch_inbox SET outcome=?,state='terminal' WHERE scope=? AND key=?",
                (encode(outcome), self.scoped, key),
            )
            self.fault("dispatch_result_before_commit")
        self.fault("dispatch_result_after_commit")
        return outcome

    def mark_started(self, key: str, hashed: str, writer: str) -> None:
        with self.storage._lock, self.storage._conn:
            row = self._row(self.storage._conn, key, hashed)
            if (
                row is None
                or row["writer_token"] != writer
                or row["cancel_requested"]
                or row["outcome"] is not None
                or row["child_identity"] is None
            ):
                raise PersonalError(ErrorCode.REVOKED)
            if row["start_permitted"]:
                raise PersonalError(ErrorCode.REVISION_CONFLICT)
            run = self.storage._conn.execute("SELECT status FROM runs WHERE id=?", (row["run_id"],)).fetchone()
            if run is None or run["status"] != "queued":
                raise PersonalError(ErrorCode.REVISION_CONFLICT)
            self.storage._conn.execute("UPDATE runs SET status='starting' WHERE id=?", (row["run_id"],))
            self.storage._conn.execute(
                "UPDATE runs SET status='running',started_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=? AND status='starting'",
                (row["run_id"],),
            )
            self.storage._conn.execute(
                "UPDATE personal_dispatch_inbox SET start_permitted=1,state='running' WHERE scope=? AND key=?",
                (self.scoped, key),
            )
            self.fault("dispatch_daemon_start_before_commit")

    def cleanup_orphans(self) -> list[str]:
        removed = []
        with self.serial_admission(), self.storage._lock:
            for path in list(self.registry.runs_dir.iterdir())[:128]:
                marker = path / "personal-dispatch.json"
                if path.is_symlink() or not path.is_dir() or not marker.is_file() or marker.is_symlink():
                    continue
                try:
                    if marker.stat().st_size > 4096 or marker.stat().st_nlink != 1:
                        continue
                    value = decode(marker.read_text())
                    if value.get("scope_digest") != digest(self.scope):
                        continue
                    if self.storage._conn.execute("SELECT 1 FROM runs WHERE id=?", (path.name,)).fetchone():
                        continue
                    children = list(path.iterdir())
                    if {c.name for c in children} - {"personal-dispatch.json", "input.json", "state.json"}:
                        continue
                    if any(
                        c.is_symlink() or not stat.S_ISREG(c.lstat().st_mode) or c.stat().st_nlink != 1
                        for c in children
                    ):
                        continue
                    for child in children:
                        child.unlink()
                    path.rmdir()
                    removed.append(path.name)
                except (OSError, ValueError):
                    continue
        return removed


guard_core_public15(PersonalAdmission, lambda admission: admission.registry.home, skip=("serial_admission",))
