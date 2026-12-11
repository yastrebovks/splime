"""Durable preparation operations, shared bounded transfers, no Task or inference."""

from __future__ import annotations
from .shutdown86 import remaining as remaining_shutdown
from contextlib import contextmanager

from copy import deepcopy
import os
import re
import sqlite3
from threading import Event, RLock, Thread
import time
from typing import Any

from spl.daemon import host_file_io
from .database import decode, encode
from .errors import ErrorCode, PersonalError
from .model_catalog import CatalogProvider, ModelError
from .model_files import ModelFiles, verification_seconds
from .model_transport import CHUNK, HEADER_LIMIT, MAX_ATTEMPTS, MAX_REDIRECTS, HTTPTransport
from .validation import canonical, digest, integer, new_id, utc_now, validate

TERMINAL = {"completed", "failed", "cancelled", "rejected"}
DRIVING = {"accepted", "downloading", "verifying"}


class ModelManager:
    def _projected_storage(self, files: list[dict[str, Any]]) -> int:
        """Charge each live transfer once, including paused/unknown owners.

        Acceptance calls this under the manager lock. A preview is advisory;
        acceptance repeats the check before reserving another transfer.
        """
        with self.store.transaction() as conn:
            rows = conn.execute(
                "SELECT DISTINCT t.sha256,t.bytes FROM model_transfers t LEFT JOIN model_interests i ON i.sha256=t.sha256 LEFT JOIN model_download_operations o ON o.id=i.operation_id WHERE t.state!='verified' AND ((i.active=1 AND o.state NOT IN('completed','failed','cancelled','rejected')) OR t.io_key IS NOT NULL)"
            ).fetchall()
        reserved = {row["sha256"]: row["bytes"] for row in rows}
        for artifact in files:
            if not artifact["cached"]:
                if artifact["sha256"] in reserved and reserved[artifact["sha256"]] != artifact["bytes"]:
                    raise ModelError("artifact_size_conflict")
                reserved[artifact["sha256"]] = artifact["bytes"]
        return self.files.storage_bytes(reservations=reserved)

    def __init__(
        self,
        store: Any,
        host: Any,
        *,
        catalog: CatalogProvider | None = None,
        transport: HTTPTransport | None = None,
        test_budget_bytes: int = 0,
    ):
        self.store, self.host = store, host
        self.closed = False
        self.catalog = catalog if catalog is not None else CatalogProvider(store)
        self.transport = transport if transport is not None else HTTPTransport()
        if (
            type(test_budget_bytes) is not int
            or not 0 <= test_budget_bytes <= 64 << 20
            or (test_budget_bytes and not (self.transport.fixture and self.catalog.fixture))
            or self.transport.fixture != self.catalog.fixture
        ):
            raise ModelError("fixture_configuration_invalid")
        self.files = ModelFiles(store.home / "model-files")
        try:
            self.guard = host_file_io.IOGuard(self.files.root)
            self.lock = RLock()
            self.file_lock = RLock()
            self.stop = Event()
            self.wake = Event()
            self.thread: Thread | None = None
            self.io_worker: Thread | None = None
            self.closed_io: set[str] = set()
            self.manager_error: str | None = None
            with store.transaction() as conn:
                row = conn.execute("SELECT * FROM model_download_policy WHERE id=1").fetchone()
                if row and (row["configuration"], row["network_limit"]) != (
                    self.transport.configuration,
                    test_budget_bytes if self.transport.fixture else row["network_limit"],
                ):
                    raise ModelError("download_configuration_changed")
                if not row:
                    conn.execute(
                        "INSERT INTO model_download_policy VALUES(1,1,?,?,0,0)",
                        (self.transport.configuration, test_budget_bytes),
                    )
            self._recover()
        except BaseException:
            self.files.close()
            if hasattr(self, "guard"):
                self.guard.close()
            raise

    def _recover(self) -> None:
        if not self.guard.locked and not self.guard.acquire():
            return
        try:
            host_file_io.recover(self.host, self.guard)
            with self.host.transaction() as conn:
                physical = {r["key"]: r["state"] for r in conn.execute("SELECT key,state FROM file_io")}
            with self.store.transaction() as conn:
                for row in conn.execute(
                    "SELECT * FROM model_transfers WHERE state NOT IN('verified','failed')"
                ).fetchall():
                    from .restore15 import archived

                    if archived(self.store.home, "transfer", row["sha256"]):
                        continue
                    if row["io_key"] and physical.get(row["io_key"]) != "ended":
                        conn.execute(
                            "UPDATE model_transfers SET state='unknown',reason='io_end_unknown' WHERE sha256=?",
                            (row["sha256"],),
                        )
                    else:
                        conn.execute(
                            "UPDATE model_transfers SET state='paused',reason='restart_requires_explicit_resume',io_key=NULL WHERE sha256=?",
                            (row["sha256"],),
                        )
                for row in conn.execute("SELECT * FROM model_publications").fetchall():
                    from .restore15 import archived

                    if archived(self.store.home, "download", row["operation_id"]):
                        continue
                    if physical.get(row["io_key"]) == "ended":
                        conn.execute("DELETE FROM model_publications WHERE operation_id=?", (row["operation_id"],))
                for row in conn.execute(
                    "SELECT id,state FROM model_download_operations WHERE state IN('accepted','downloading','verifying')"
                ).fetchall():
                    from .restore15 import archived

                    if not archived(self.store.home, "download", row["id"]):
                        self._state(conn, row["id"], "paused", "restart_requires_explicit_resume")
                self._settle(conn)
        finally:
            pass  # Manager guard is held for its entire lifetime, including idle.

    def policy(self) -> dict[str, Any]:
        with self.store.transaction() as conn:
            row = dict(conn.execute("SELECT * FROM model_download_policy WHERE id=1").fetchone())
        return {
            **row,
            "fixture": self.transport.fixture,
            "runtime_ready": False,
            "real_weight_download_budget_bytes": row["network_limit"] if not self.transport.fixture else 0,
            "historical_carry_bytes": self._carry(),
            "lifetime_application_debit": row["network_debited"] + self._carry(),
        }

    def _carry(self) -> int:
        with self.store.transaction() as conn:
            row = conn.execute("SELECT body FROM model_download_envelope WHERE id=1").fetchone()
            history = conn.execute("SELECT body FROM context09_network_history ORDER BY id DESC LIMIT 1").fetchone()
        return max(
            int(decode(row[0])["historical_carry_bytes"]) if row else 0,
            int(decode(history[0])["lifetime"]) if history else 0,
        )

    def approve_plan(self, plan_id: str, hashed: str, envelope: dict[str, Any]) -> dict[str, Any]:
        from .model_consent import approve

        return approve(self, plan_id, hashed, envelope)

    def approve_attempt(self, plan_id: str, hashed: str, sha256: str, authorization: dict[str, Any]) -> dict[str, Any]:
        from .model_consent import approve_attempt

        return approve_attempt(self, plan_id, hashed, sha256, authorization)

    def _bounds83(self, conn, sha, plan_id=None):
        if plan_id is not None:
            rows = conn.execute("SELECT body FROM model_download_plans WHERE id=?", (plan_id,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT p.body FROM model_download_plans p JOIN model_download_operations o ON o.plan_id=p.id JOIN model_interests i ON i.operation_id=o.id WHERE i.sha256=? AND i.active=1 AND o.state IN('accepted','downloading','verifying')",
                (sha,),
            ).fetchall()
        values = [decode(r[0]).get("transfer_bounds83") for r in rows]
        bounds = [b for b in values if b is not None]
        if bounds and (len(bounds) != len(values) or any(b != bounds[0] or b["sha256"] != sha for b in bounds)):
            raise ModelError("exact_transfer_scope_conflict")
        return bounds[0] if bounds else None

    def _attempt_limit(self, conn: Any, sha: str, plan_id: str | None = None) -> int:
        bounded = self._bounds83(conn, sha, plan_id)
        if plan_id is not None:
            active = self._bounds83(conn, sha)
            if active is not None and active != bounded:
                raise ModelError("exact_transfer_scope_conflict")
        if bounded is not None:
            return bounded["max_attempts"]
        row = conn.execute("SELECT plan_id,body FROM model_transfer_attempt_grants WHERE sha256=?", (sha,)).fetchone()
        if row is None:
            return MAX_ATTEMPTS
        if plan_id is not None:
            eligible = row["plan_id"] == plan_id
        else:
            eligible = (
                conn.execute(
                    "SELECT 1 FROM model_interests i JOIN model_download_operations o ON o.id=i.operation_id WHERE i.sha256=? AND i.active=1 AND o.plan_id=? AND o.state IN('accepted','downloading','verifying')",
                    (sha, row["plan_id"]),
                ).fetchone()
                is not None
            )
        return MAX_ATTEMPTS + 1 if eligible else MAX_ATTEMPTS

    def _explicit_retry_allowed(self, conn: Any, transfer: Any, plan_id: str) -> bool:
        limit = self._attempt_limit(conn, transfer["sha256"], plan_id)
        return transfer["attempts"] < limit and (
            (
                self._bounds83(conn, transfer["sha256"], plan_id) is not None
                and transfer["io_key"] is None
                and transfer["reason"] in {"transfer_io", "response_truncated"}
            )
            or transfer["reason"] == "source_expiry_unknown_or_stale"
            or limit == MAX_ATTEMPTS + 1
            and transfer["reason"] in {"transfer_retry_exhausted", "transfer_io", "response_truncated"}
        )

    def source_facts(self, operation_id: str) -> dict[str, Any]:
        self.host.require_boundary("model_downloads.source_facts")
        import hashlib
        from .model_archive import inventory
        from .model_facts import gguf

        with self.lock, self.file_lock:
            with self.store.transaction() as conn:
                receipt = self._view(conn, operation_id)
                row = conn.execute("SELECT body FROM model_download_plans WHERE id=?", (receipt["plan_id"],)).fetchone()
                plan = decode(row[0])
            if receipt["state"] != "completed" or not plan.get("source_artifacts_only"):
                raise ModelError("source_artifacts_unverified")
            key = "model-facts:" + new_id()
            host_file_io.begin(
                self.host,
                self.guard,
                key,
                65536,
                profile={
                    "version": 1,
                    "incremental_bytes": 64 << 20,
                    "cpu_millicores": 100,
                    "processes": 1,
                    "scope": "model-facts-v1",
                },
            )
            try:
                result = {
                    "schema_version": 1,
                    "operation_id": operation_id,
                    "runtime_self_test": "NOT_RUN",
                    "files": [],
                }
                for artifact in plan["files"]:
                    if not self.files.verified(artifact, seconds=60):
                        raise ModelError("artifact_hash_mismatch")
                    from .model_archive import owned_file

                    with owned_file(self.files, "bytes", artifact["sha256"], os.O_RDONLY) as reader:
                        fact = (
                            gguf(reader) if artifact["format"] == "gguf" else {"members": inventory(reader, self.files)}
                        )
                    result["files"].append({"artifact": artifact, "facts": fact})
                return result
            finally:
                if not self._finish_closed_io(key):
                    raise ModelError("file_io_unknown")

    def candidate_plan(self, profile_id: str, revision: int) -> dict[str, Any]:
        entry = next(
            (e for e in self.catalog.current()["entries"] if (e["id"], e["revision"]) == (profile_id, revision)), None
        )
        if not entry or entry["kind"] != "information_only" or not entry["candidate"]:
            raise ModelError("candidate_unavailable")
        c = entry["candidate"]
        dist = c["runtime_distribution"]
        if not dist or not dist["sha256"] or not dist["bytes"]:
            raise ModelError("candidate_unavailable")
        archive = {
            "name": "runtime-distribution.tar.gz",
            "roles": ["config"],
            "sha256": dist["sha256"],
            "bytes": dist["bytes"],
            "format": "raw",
            "upstream_revision": dist["source_revision"],
            "sources": [dist["url"]],
        }
        return self._make_plan(entry, {}, None, artifacts=[*c["files"], archive], bootstrap=True)

    def exact_source_plan83(self, profile_id, revision, bounds):
        """Trusted local operator only: exact candidate bytes, no runtime download.

        Approval still uses the existing immutable consent/lifetime ledger. No
        HTTP route or ambient source grant is created by this preview.
        """
        self.host.require_boundary("model_downloads.exact_source_plan83")
        entry = next(
            (e for e in self.catalog.current()["entries"] if (e["id"], e["revision"]) == (profile_id, revision)), None
        )
        if (
            not entry
            or entry["kind"] != "information_only"
            or not entry["candidate"]
            or len(entry["candidate"]["files"]) != 1
        ):
            raise ModelError("candidate_unavailable")
        return self._make_plan(
            entry, {}, None, artifacts=entry["candidate"]["files"], bootstrap=True, transfer_bounds83=bounds
        )

    def plan(
        self, model_id: str, revision: int, settings: dict[str, Any], return_context: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.host.require_boundary("model_downloads.plan")
        entry = self.catalog.resolve(model_id, revision, settings)
        if return_context is not None:
            self._return_context(return_context)
        parents: dict[str, dict[str, Any]] = {}
        for artifact in entry["technical"]["files"]:
            if not artifact.get("archive_member"):
                continue
            parent = artifact["archive_member"]["archive"]
            sha = parent["sha256"]
            if sha in parents and any(parents[sha][k] != parent[k] for k in parent):
                raise ModelError("archive_parent_conflict")
            parents[sha] = {**parent, "name": "archive-" + sha[:16] + ".tar.gz", "roles": ["config"], "format": "raw"}
        # Parent bytes have their own normal allowance/interest and are verified
        # before derived files. A fresh home must not rely on bootstrap leftovers.
        artifacts = [*parents.values(), *entry["technical"]["files"]]
        return self._make_plan(entry, settings, return_context, artifacts=artifacts)

    @contextmanager
    def verification_io(self, *, existing_key: str | None = None):
        """Bounded reader CPU/RSS in the existing Host I/O ledger, never a new allocator."""
        self.host.require_boundary("model09.verify")
        with self.file_lock:
            if not self.guard.locked and not self.guard.acquire():
                raise ModelError("model_files_busy")
            if existing_key is not None:
                row = host_file_io.lookup(self.host, self.guard, existing_key)
                if not row or row["state"] != "running" or self.files.unknown_handles:
                    raise ModelError("io_end_unknown")
                yield existing_key
                return
            key = "model09-verify:" + new_id()
            host_file_io.begin(self.host, self.guard, key, 65536)
            primary = None
            try:
                yield key
            except BaseException as exc:
                primary = exc
                raise
            finally:
                try:
                    ended = host_file_io.finish(
                        self.host,
                        self.guard,
                        key,
                        handles_closed=not self.files.unknown_handles
                        and not getattr(primary, "physical_io_end_unknown", False),
                    )
                    if not ended:
                        raise ModelError("io_end_unknown")
                except BaseException as cleanup:
                    if primary is not None:
                        error = BaseExceptionGroup("Verification and I/O cleanup errors", [primary, cleanup])
                        error.physical_io_end_unknown = True
                        raise error
                    cleanup.physical_io_end_unknown = True
                    raise

    def _make_plan(
        self,
        entry: dict[str, Any],
        settings: dict[str, Any],
        return_context: Any,
        *,
        artifacts: list[dict[str, Any]],
        bootstrap: bool = False,
        transfer_bounds83: dict | None = None,
    ) -> dict[str, Any]:
        with self.verification_io():
            return self._make_plan_verified(
                entry,
                settings,
                return_context,
                artifacts=artifacts,
                bootstrap=bootstrap,
                transfer_bounds83=transfer_bounds83,
            )

    def _make_plan_verified(
        self,
        entry: dict[str, Any],
        settings: dict[str, Any],
        return_context: Any,
        *,
        artifacts: list[dict[str, Any]],
        bootstrap: bool = False,
        transfer_bounds83: dict | None = None,
    ) -> dict[str, Any]:
        self.host.require_boundary("model_downloads._make_plan")
        policy = self.host.policy()
        download_policy = self.policy()
        known = []
        for artifact in artifacts:
            for url in artifact["sources"]:
                self.transport.validate_url(url)
            known.append({**artifact, "cached": self.files.verified(artifact)})
        missing = {f["sha256"]: f["bytes"] for f in known if not f["cached"]}
        allowances = {
            f["sha256"]: 0
            if f["cached"]
            else 0
            if f.get("archive_member")
            else f["bytes"] * MAX_ATTEMPTS + 2 * HEADER_LIMIT * (MAX_REDIRECTS + 1) * MAX_ATTEMPTS
            for f in known
        }
        if transfer_bounds83 is not None:
            bound = transfer_bounds83
            if (
                set(bound) != {"sha256", "max_attempts", "application_cap", "authorization_digest"}
                or type(bound["max_attempts"]) is not int
                or bound["max_attempts"] not in (1, 2)
                or type(bound["application_cap"]) is not int
                or not 0 < bound["application_cap"] <= 771751936
                or not re.fullmatch("[a-f0-9]{64}", bound["authorization_digest"])
            ):
                raise ModelError("exact_transfer_bound_invalid")
            if (
                not any(f["sha256"] == bound["sha256"] for f in known)
                or set(missing) - {bound["sha256"]}
                or (
                    missing
                    and missing[bound["sha256"]] + 2 * HEADER_LIMIT * (MAX_REDIRECTS + 1) > bound["application_cap"]
                )
            ):
                raise ModelError("exact_transfer_bound_invalid")
            if missing:
                allowances[bound["sha256"]] = bound["application_cap"]
        network = sum(allowances.values())
        peak = sum(missing.values()) + 65536
        from .launch_options import preferences

        quota = preferences(policy["limits"])["model_storage_quota_bytes"]
        quota_exceeded = self._projected_storage(known) > quota
        body = {
            "schema_version": 1,
            "action": "download",
            "id": new_id(),
            "installation_id": self.store.installation_id,
            "project_id": self.store.project_id,
            "owner_id": self.store.owner_id,
            "catalog_revision": self.catalog.current()["catalog_revision"],
            "catalog_digest": self.catalog.current()["digest"],
            "profile_id": entry["id"],
            "profile_revision": entry["revision"],
            "source_artifacts_only": bootstrap,
            "settings": deepcopy(settings),
            "entry": entry,
            "policy_revision": policy["revision"],
            "download_policy_revision": download_policy["revision"],
            "files": known,
            "file_network_allowances": allowances,
            "missing_body_bytes": sum(missing.values()),
            "network_budget_bytes": network,
            "peak_extra_disk_bytes": peak,
            "disk_reserve_bytes": policy["limits"]["disk_reserve_bytes"],
            "return_context": return_context,
            "fixture": self.transport.fixture,
            "authorizes_execution": False,
            "network_budget_method": "application bytes read + bounded request/response header credit, retries included; excludes unread socket/kernel bytes and TLS/TCP/DNS framing; not a wire-traffic hard cap",
            "blocked_reason": "model_storage_quota"
            if quota_exceeded
            else "download_budget_disabled"
            if network > download_policy["network_limit"] - download_policy["network_debited"]
            else None,
        }
        if transfer_bounds83 is not None:
            body["transfer_bounds83"] = deepcopy(transfer_bounds83)
        from .model_assessment import assessment

        body["assessment"] = assessment(self.host, entry)
        body["digest"] = digest(body)
        with self.store.transaction() as conn:
            conn.execute("INSERT INTO model_download_plans VALUES(?,?,?)", (body["id"], body["digest"], encode(body)))
        return body

    def _return_context(self, value: Any) -> None:
        if not isinstance(value, dict) or set(value) != {"draft_id", "draft_revision", "editor_generation"}:
            raise ModelError("return_context_invalid")
        validate("personal_id", value["draft_id"])
        integer(value["draft_revision"], minimum=1)
        integer(value["editor_generation"])
        if self.store.draft(value["draft_id"])["revision"] != value["draft_revision"]:
            raise ModelError("return_context_stale")

    def _plan(self, conn: sqlite3.Connection, plan_id: str, hashed: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM model_download_plans WHERE id=?", (plan_id,)).fetchone()
        if row is None or row["digest"] != hashed:
            raise ModelError("plan_missing")
        result = decode(row["body"])
        if result.get("action") != "download":
            raise ModelError("plan_type_invalid")
        return result  # type: ignore[no-any-return]

    def accept(self, operation_id: str, plan_id: str, hashed: str, *, close_unaccepted: bool = False) -> dict[str, Any]:
        self.host.require_boundary("model_downloads.accept")
        validate("personal_id", operation_id)
        validate("personal_id", plan_id)
        request_digest = digest({"plan_id": plan_id, "digest": hashed})
        with self.lock:
            with self.store.transaction() as conn:
                old = conn.execute("SELECT * FROM model_download_operations WHERE id=?", (operation_id,)).fetchone()
                if old:
                    if old["digest"] != request_digest:
                        raise ModelError("idempotency_conflict")
                    return self._view(conn, operation_id)
                plan = self._plan(conn, plan_id, hashed)
                if not close_unaccepted:
                    from .restore15 import archived

                    # Content is reusable; the copied transport owner is not.
                    # Until a distinct transfer-attempt rebind is supported,
                    # refuse before acceptance or rewriting its debit/IO row.
                    if any(
                        not f["cached"] and archived(self.store.home, "transfer", f["sha256"]) for f in plan["files"]
                    ):
                        raise ModelError("restored_transfer_requires_explicit_rebind_unsupported")
            if not close_unaccepted:
                if not self.guard.locked and not self.guard.acquire():
                    raise ModelError("model_files_busy")
                policy = self.host.policy()
                if (
                    plan["policy_revision"] != policy["revision"]
                    or self.catalog.current()["digest"] != plan["catalog_digest"]
                ):
                    raise ModelError("plan_changed")
                if plan["return_context"]:
                    self._return_context(plan["return_context"])
                if any(self.files.verified(f) != f["cached"] for f in plan["files"]):
                    raise ModelError("plan_changed")
                from .launch_options import preferences

                if self._projected_storage(plan["files"]) > preferences(policy["limits"])["model_storage_quota_bytes"]:
                    raise ModelError("model_storage_quota")
                self.files.free(plan["peak_extra_disk_bytes"], plan["disk_reserve_bytes"])
            with self.store.transaction() as conn:
                budget = conn.execute("SELECT * FROM model_download_policy WHERE id=1").fetchone()
                consent = conn.execute("SELECT * FROM model_download_consents WHERE plan_id=?", (plan_id,)).fetchone()
                if (
                    not close_unaccepted
                    and not self.transport.fixture
                    and plan["network_budget_bytes"]
                    and (not consent or consent["digest"] != hashed or consent["policy_revision"] != budget["revision"])
                ):
                    raise ModelError("download_consent_required")
                approved_revision = consent["policy_revision"] if consent else plan["download_policy_revision"]
                if not close_unaccepted and (
                    budget["revision"] != approved_revision
                    or plan["network_budget_bytes"] > budget["network_limit"] - budget["network_debited"]
                ):
                    raise ModelError(
                        "download_budget_disabled" if budget["network_limit"] == 0 else "network_budget_exhausted"
                    )
                if (
                    not close_unaccepted
                    and conn.execute(
                        "SELECT count(*) FROM model_download_operations WHERE state NOT IN('completed','failed','cancelled','rejected')"
                    ).fetchone()[0]
                    >= 32
                ):
                    raise ModelError("download_queue_full")
                state, reason = (
                    ("rejected", "owner_closed_unaccepted") if close_unaccepted else ("accepted", "accepted_exact_plan")
                )
                conn.execute(
                    "INSERT INTO model_download_operations VALUES(?,?,?,?,?,?,?)",
                    (operation_id, request_digest, plan_id, state, 1, reason, utc_now()),
                )
                conn.execute(
                    "INSERT INTO model_download_events VALUES(?,?,?)",
                    (operation_id, 1, encode({"state": state, "reason": reason})),
                )
                if not close_unaccepted:
                    for artifact in plan["files"]:
                        source_digest = digest(
                            {k: artifact[k] for k in ("sha256", "bytes", "upstream_revision", "sources")}
                        )
                        transfer = conn.execute(
                            "SELECT * FROM model_transfers WHERE sha256=?", (artifact["sha256"],)
                        ).fetchone()
                        if transfer and (
                            transfer["bytes"] != artifact["bytes"]
                            or (
                                transfer["source_digest"] != source_digest
                                and (not artifact["cached"] or transfer["state"] != "verified" or transfer["io_key"])
                            )
                        ):
                            raise ModelError("shared_source_changed")
                        if (
                            transfer
                            and transfer["state"] == "failed"
                            and not artifact["cached"]
                            and not (self._explicit_retry_allowed(conn, transfer, plan_id))
                        ):
                            raise ModelError(
                                "transfer_retry_exhausted"
                                if transfer["attempts"] >= MAX_ATTEMPTS
                                else "transfer_requires_new_source"
                            )
                        if artifact["cached"]:
                            # A zero-byte plan grants publication, never a new
                            # interest in an old transport's remaining budget.
                            continue
                        allowance = plan["file_network_allowances"][artifact["sha256"]]
                        if transfer and allowance and allowance < transfer["network_limit"]:
                            raise ModelError("shared_budget_changed")
                        if not transfer:
                            conn.execute(
                                "INSERT INTO model_transfers VALUES(?,?,?,?,?,0,NULL,?,0,0,0,?,NULL)",
                                (
                                    artifact["sha256"],
                                    artifact["bytes"],
                                    source_digest,
                                    encode({k: v for k, v in artifact.items() if k != "cached"}),
                                    "verified" if artifact["cached"] else "waiting",
                                    allowance,
                                    "cache_verified" if artifact["cached"] else "waiting",
                                ),
                            )
                        elif transfer["io_key"] is None and (
                            transfer["state"] == "paused"
                            or transfer["state"] == "verified"
                            and not artifact["cached"]
                            or transfer["state"] == "failed"
                            and self._explicit_retry_allowed(conn, transfer, plan_id)
                        ):
                            if transfer["state"] == "verified":
                                conn.execute(
                                    "UPDATE model_transfers SET offset=0,validator=NULL WHERE sha256=?",
                                    (artifact["sha256"],),
                                )
                            if transfer["network_limit"] == 0 and allowance:
                                conn.execute(
                                    "UPDATE model_transfers SET network_limit=? WHERE sha256=?",
                                    (allowance, artifact["sha256"]),
                                )
                            conn.execute(
                                "UPDATE model_transfers SET state='waiting',reason='new_explicit_interest' WHERE sha256=?",
                                (artifact["sha256"],),
                            )
                        conn.execute("INSERT INTO model_interests VALUES(?,?,1)", (operation_id, artifact["sha256"]))
                self.store._hit("model_accept_before_commit")
                result = self._view(conn, operation_id)
            self.store._hit("model_accept_after_commit")
            if not close_unaccepted:
                self._start()
            return result

    @staticmethod
    def _state(conn: sqlite3.Connection, op: str, state: str, reason: str) -> None:
        row = conn.execute("SELECT * FROM model_download_operations WHERE id=?", (op,)).fetchone()
        if row["state"] in TERMINAL or (row["state"], row["reason"]) == (state, reason):
            return
        revision = row["revision"] + 1
        conn.execute(
            "UPDATE model_download_operations SET state=?,reason=?,revision=? WHERE id=?", (state, reason, revision, op)
        )
        conn.execute(
            "INSERT INTO model_download_events VALUES(?,?,?)",
            (op, revision, encode({"state": state, "reason": reason})),
        )

    def _view(self, conn: sqlite3.Connection, operation_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM model_download_operations WHERE id=?", (operation_id,)).fetchone()
        if row is None:
            raise ModelError("receipt_pending")
        plan = decode(conn.execute("SELECT body FROM model_download_plans WHERE id=?", (row["plan_id"],)).fetchone()[0])
        artifacts = {f["sha256"]: f for f in plan["files"]}
        transfers = [
            dict(t)
            for sha in artifacts
            if (t := conn.execute("SELECT * FROM model_transfers WHERE sha256=?", (sha,)).fetchone()) is not None
        ]
        technical = plan["entry"]["technical"]
        ident = technical["identity"] if technical else {"id": plan["profile_id"], "revision": plan["profile_revision"]}
        installed = conn.execute(
            "SELECT state FROM model_installations WHERE model_id=? AND model_revision=?",
            (ident["id"], ident["revision"]),
        ).fetchone()
        # Polling an immutable operation receipt is metadata-only. In particular
        # never acquire file_lock/admission while holding the Personal SQL writer:
        # the coordinator owns file_lock -> SQL. Current readiness is a separate
        # explicit verification outside this transaction.
        current_files = "unknown" if installed and installed[0] == "verified" else "absent"
        return {
            "schema_version": 1,
            "operation_id": operation_id,
            "installation_id": self.store.installation_id,
            "project_id": self.store.project_id,
            "state": row["state"],
            "revision": row["revision"],
            "reason": row["reason"],
            "plan_id": row["plan_id"],
            "plan_digest": plan["digest"],
            "profile_id": plan["profile_id"],
            "settings": plan["settings"],
            "bundle_sha256": technical["bundle_sha256"] if technical else None,
            "source_artifacts_only": plan.get("source_artifacts_only", False),
            "file_io_diagnostics": self.files.io_errors[-32:],
            "return_context": plan["return_context"],
            "files_verified": current_files == "verified",
            "files_verified_at_completion": row["state"] == "completed" and not plan.get("source_artifacts_only"),
            "source_artifacts_verified_at_completion": row["state"] == "completed"
            and plan.get("source_artifacts_only", False),
            "current_file_state": current_files,
            "runtime_state": "unavailable",
            "runtime_self_test": "NOT_RUN",
            "downloaded_bytes": sum(f["bytes"] for f in artifacts.values() if f["cached"])
            + sum(t["offset"] for t in transfers if not artifacts[t["sha256"]]["cached"]),
            "total_body_bytes": sum(f["bytes"] for f in artifacts.values()),
            "network_debited_bytes": sum(t["network_debited"] for t in transfers),
            "network_observed_body_bytes": sum(t["network_observed"] for t in transfers),
            "network_budget_bytes": plan["network_budget_bytes"],
            "transfer_reasons": sorted({t["reason"] for t in transfers}),
            "physical_io_active": any(t["io_key"] for t in transfers)
            or bool(conn.execute("SELECT 1 FROM model_publications WHERE operation_id=?", (operation_id,)).fetchone()),
            "network_scope": "shared artifact lifetime application-read ledger; historical debit retained across intents",
            "fixture": self.transport.fixture,
            "authorizes_execution": False,
        }

    def operation(self, operation_id: str) -> dict[str, Any]:
        validate("personal_id", operation_id)
        with self.store.transaction() as conn:
            return self._view(conn, operation_id)

    def operations(self) -> list[dict[str, Any]]:
        with self.store.transaction() as conn:
            return [
                self._view(conn, r[0])
                for r in conn.execute("SELECT id FROM model_download_operations ORDER BY rowid DESC LIMIT 100")
            ]

    def command(self, operation_id: str, command_id: str, action: str, expected_revision: int) -> dict[str, Any]:
        validate("personal_id", command_id)
        validate("personal_id", operation_id)
        integer(expected_revision, minimum=1)
        if action not in {"pause", "resume", "cancel"}:
            raise ModelError("download_action_invalid")
        hashed = digest({"action": action, "expected_revision": expected_revision})
        # Policy reads precede, never nest beneath, the catalog writer.
        policy = self.host.policy()
        with self.lock:
            with self.store.transaction() as conn:
                old = conn.execute(
                    "SELECT * FROM model_download_commands WHERE operation_id=? AND id=?", (operation_id, command_id)
                ).fetchone()
                if old:
                    if old["digest"] != hashed:
                        raise ModelError("idempotency_conflict")
                    return decode(old["result"])  # type: ignore[no-any-return]
            from .restore15 import require_new

            require_new(self.store.home, "download", operation_id)
            if action == "resume" and not self.guard.locked and not self.guard.acquire():
                raise ModelError("model_files_busy")
            if self.guard.locked:
                self._recover_ended_io()
            with self.store.transaction() as conn:
                row = conn.execute("SELECT * FROM model_download_operations WHERE id=?", (operation_id,)).fetchone()
                if not row:
                    raise ModelError("receipt_pending")
                if row["revision"] != expected_revision:
                    raise ModelError("revision_conflict")
                if row["state"] not in TERMINAL:
                    if action == "resume":
                        plan = decode(
                            conn.execute(
                                "SELECT body FROM model_download_plans WHERE id=?", (row["plan_id"],)
                            ).fetchone()[0]
                        )
                        if plan["policy_revision"] != policy["revision"]:
                            raise ModelError("plan_changed")
                        if conn.execute(
                            "SELECT 1 FROM model_transfers t JOIN model_interests i ON i.sha256=t.sha256 WHERE i.operation_id=? AND t.state IN('unknown','failed') LIMIT 1",
                            (operation_id,),
                        ).fetchone():
                            raise ModelError("transfer_requires_review")
                        self._state(conn, operation_id, "accepted", "explicit_resume")
                        conn.execute("UPDATE model_interests SET active=1 WHERE operation_id=?", (operation_id,))
                        conn.execute(
                            "UPDATE model_transfers SET state='waiting',reason='explicit_resume' WHERE state='paused' AND sha256 IN(SELECT sha256 FROM model_interests WHERE operation_id=?)",
                            (operation_id,),
                        )
                    else:
                        conn.execute("UPDATE model_interests SET active=0 WHERE operation_id=?", (operation_id,))
                        self._state(
                            conn, operation_id, "cancelling" if action == "cancel" else "pausing", action + "_requested"
                        )
                        self._settle(conn)
                result = self._view(conn, operation_id)
                conn.execute(
                    "INSERT INTO model_download_commands VALUES(?,?,?,?)",
                    (operation_id, command_id, hashed, encode(result)),
                )
        if action == "resume":
            self._start()
        return result

    def _recover_ended_io(self) -> None:
        self._finish_pending_io()
        host_file_io.recover(self.host, self.guard)
        with self.host.transaction() as conn:
            ended = {r["key"] for r in conn.execute("SELECT key FROM file_io WHERE state='ended'")}
        with self.store.transaction() as conn:
            for row in conn.execute("SELECT sha256,io_key FROM model_transfers WHERE io_key IS NOT NULL").fetchall():
                from .restore15 import archived

                if archived(self.store.home, "transfer", row["sha256"]):
                    continue
                if row["io_key"] in ended:
                    conn.execute(
                        "UPDATE model_transfers SET state='paused',reason='explicit_reobserved_end',io_key=NULL WHERE sha256=?",
                        (row["sha256"],),
                    )
            for row in conn.execute("SELECT operation_id,io_key FROM model_publications").fetchall():
                if archived(self.store.home, "download", row["operation_id"]):
                    continue
                if row["io_key"] in ended:
                    conn.execute("DELETE FROM model_publications WHERE operation_id=?", (row["operation_id"],))

    def _active(self, conn: sqlite3.Connection, sha: str) -> bool:
        from .restore15 import archived

        if archived(self.store.home, "transfer", sha):
            return False
        return bool(
            conn.execute(
                "SELECT 1 FROM model_interests i JOIN model_download_operations o ON o.id=i.operation_id WHERE i.sha256=? AND i.active=1 AND o.state IN('accepted','downloading','verifying') LIMIT 1",
                (sha,),
            ).fetchone()
        )

    def _settle(self, conn: sqlite3.Connection) -> None:
        for op in conn.execute(
            "SELECT * FROM model_download_operations WHERE state NOT IN('completed','failed','cancelled','rejected')"
        ).fetchall():
            from .restore15 import archived

            if archived(self.store.home, "download", op["id"]):
                continue
            transfers = [
                dict(r)
                for r in conn.execute(
                    "SELECT t.* FROM model_transfers t JOIN model_interests i ON i.sha256=t.sha256 WHERE i.operation_id=?",
                    (op["id"],),
                )
            ]
            if op["state"] in {"cancelling", "pausing"}:
                # Other interests can own the same ongoing transfer. Only the
                # final interest waits for confirmed physical close/join.
                busy = bool(
                    conn.execute("SELECT 1 FROM model_publications WHERE operation_id=?", (op["id"],)).fetchone()
                ) or any(t["io_key"] and not self._active(conn, t["sha256"]) for t in transfers)
                if not busy:
                    self._state(
                        conn, op["id"], "cancelled" if op["state"] == "cancelling" else "paused", "io_interest_released"
                    )
            elif any(t["state"] == "failed" for t in transfers):
                self._state(conn, op["id"], "failed", next(t["reason"] for t in transfers if t["state"] == "failed"))
                conn.execute("UPDATE model_interests SET active=0 WHERE operation_id=?", (op["id"],))

    def _debit(self, sha: str, count: int, *, header: bool = False) -> str:
        debit_id = new_id()
        with self.store.transaction() as conn:
            t = conn.execute("SELECT * FROM model_transfers WHERE sha256=?", (sha,)).fetchone()
            p = conn.execute("SELECT * FROM model_download_policy WHERE id=1").fetchone()
            if t["network_debited"] + count > t["network_limit"] or p["network_debited"] + count > p["network_limit"]:
                raise ModelError("network_budget_exhausted")
            conn.execute(
                "INSERT INTO model_network_debits VALUES(?,?,?,?)", (debit_id, sha, count, count if header else None)
            )
            conn.execute("UPDATE model_transfers SET network_debited=network_debited+? WHERE sha256=?", (count, sha))
            conn.execute("UPDATE model_download_policy SET network_debited=network_debited+? WHERE id=1", (count,))
            self.store._hit("model_network_debit_before_commit")
        self.store._hit("model_network_debit_after_commit")
        return debit_id

    def _observed(self, sha: str, debit_id: str, count: int, offset: int) -> None:
        with self.store.transaction() as conn:
            row = conn.execute("SELECT * FROM model_network_debits WHERE id=?", (debit_id,)).fetchone()
            if row["observed"] is not None or not 0 <= count <= row["allowance"]:
                raise ModelError("network_ledger_invalid")
            refund = 0  # Unknown/partial reads retain the entire precharged allowance.
            conn.execute("UPDATE model_network_debits SET observed=? WHERE id=?", (count, debit_id))
            conn.execute(
                "UPDATE model_transfers SET network_debited=network_debited-?,network_observed=network_observed+?,offset=? WHERE sha256=?",
                (refund, count, offset, sha),
            )
            conn.execute(
                "UPDATE model_download_policy SET network_debited=network_debited-?,network_observed=network_observed+? WHERE id=1",
                (refund, count),
            )

    def _transfer(self, sha: str) -> None:
        from .restore15 import require_new

        require_new(self.store.home, "transfer", sha)
        self.host.require_boundary("model_downloads._transfer")
        deadline = time.monotonic() + 600
        with self.store.transaction() as conn:
            row = dict(conn.execute("SELECT * FROM model_transfers WHERE sha256=?", (sha,)).fetchone())
        artifact = decode(row["file"])

        def observe(value: dict[str, Any]) -> None:
            with self.store.transaction() as conn:
                conn.execute("INSERT INTO model_http_events(sha256,body) VALUES(?,?)", (sha, encode(value)))

        self.transport.observer = observe
        if self.files.verified(artifact):
            return
        if artifact.get("archive_member"):
            from .model_archive import extract_member

            extract_member(self.files, artifact, self.store._hit)
            with self.store.transaction() as conn:
                conn.execute("UPDATE model_transfers SET offset=bytes WHERE sha256=?", (sha,))
            return
        fd = self.files.open("staging", sha, os.O_RDWR | os.O_CREAT)
        try:
            actual = os.fstat(fd).st_size
            if actual < row["offset"] or actual > artifact["bytes"]:
                raise ModelError("staging_identity_changed")
            os.ftruncate(fd, row["offset"])
            os.lseek(fd, row["offset"], os.SEEK_SET)
            while row["offset"] < artifact["bytes"]:
                with self.store.transaction() as conn:
                    if self.stop.is_set() or not self._active(conn, sha):
                        raise ModelError("transfer_paused")
                    row = dict(conn.execute("SELECT * FROM model_transfers WHERE sha256=?", (sha,)).fetchone())
                    if row["attempts"] >= self._attempt_limit(conn, sha):
                        raise ModelError("transfer_retry_exhausted")
                    conn.execute("UPDATE model_transfers SET attempts=attempts+1 WHERE sha256=?", (sha,))
                response = None
                try:
                    response = self.transport.open(
                        artifact["sources"][0],
                        row["offset"],
                        row["validator"],
                        lambda n: self._debit(sha, n, header=True),
                        deadline=deadline,
                    )
                    h = response.headers
                    remaining = artifact["bytes"] - row["offset"]
                    etag = h.get("etag", "")
                    if not re.fullmatch(r'"[\x21\x23-\x7e]{1,254}"', etag) or (
                        row["validator"] and etag != row["validator"]
                    ):
                        raise ModelError("source_identity_changed")
                    if h.get("content-encoding", "identity") != "identity" or "transfer-encoding" in h:
                        raise ModelError("response_encoding_denied")
                    if h.get("content-length") != str(remaining):
                        raise ModelError("response_length_invalid")
                    if row["offset"]:
                        if (
                            response.status != 206
                            or h.get("content-range")
                            != f"bytes {row['offset']}-{artifact['bytes'] - 1}/{artifact['bytes']}"
                        ):
                            raise ModelError("response_range_invalid")
                    elif response.status != 200 or "content-range" in h:
                        raise ModelError("response_range_invalid")
                    with self.store.transaction() as conn:
                        conn.execute("UPDATE model_transfers SET validator=? WHERE sha256=?", (etag, sha))
                    while row["offset"] < artifact["bytes"]:
                        self._revalidate_active()
                        with self.store.transaction() as conn:
                            if self.stop.is_set() or not self._active(conn, sha):
                                raise ModelError("transfer_paused")
                        if time.monotonic() >= deadline:
                            raise ModelError("transfer_timeout")
                        amount = min(CHUNK, artifact["bytes"] - row["offset"])
                        self.files.free(amount, self.host.policy()["limits"]["disk_reserve_bytes"])
                        token = self._debit(sha, amount)
                        try:
                            chunk = response.read(amount)
                        except (OSError, TimeoutError):
                            raise ModelError("transfer_io") from None
                        if chunk:
                            try:
                                written = os.write(fd, chunk)
                            except OSError as exc:
                                raise ModelError("disk_full" if exc.errno == 28 else "file_io") from None
                            if written != len(chunk):
                                raise ModelError("file_io")
                            os.fsync(fd)
                            row["offset"] += len(chunk)
                        self._observed(sha, token, len(chunk), row["offset"])
                        self.store._hit("model_after_chunk_commit")
                        if not chunk:
                            raise ModelError("response_truncated")
                except ModelError as exc:
                    with self.store.transaction() as conn:
                        bounded83 = self._bounds83(conn, sha)
                    if bounded83 is not None or exc.code not in {"response_truncated", "transfer_io"}:
                        raise  # An addressed retry needs explicit continuation after proven I/O end.
                    with self.store.transaction() as conn:
                        exhausted = conn.execute(
                            "SELECT attempts FROM model_transfers WHERE sha256=?", (sha,)
                        ).fetchone()[0] >= self._attempt_limit(conn, sha)
                    if exhausted:
                        raise  # Retain the actual final failure, not an incidental next-loop cap.
                finally:
                    if response is not None:
                        response.close()
            os.fsync(fd)
        except BaseException as exc:
            self.files.error(exc, "transfer")
            raise
        finally:
            # A timed-out OS resolver cannot connect afterwards. Its exact
            # thread must nevertheless end before releasing the I/O lease.
            try:
                self.transport.wait_owned()
            finally:
                self.files.close_fd(fd)
        self.files.promote(artifact)

    def _start(self) -> None:
        self.host.require_boundary("model_downloads._start")
        with self.lock:
            self.wake.set()
            if self.thread is None or not self.thread.is_alive():
                self.stop.clear()
                self.thread = Thread(target=self._work, name="splime-model-file-coordinator", daemon=True)
                self.thread.start()

    def _finish_closed_io(self, key: str) -> bool:
        """Only the owner may record no-start or positively closed/joined I/O.

        Retain that knowledge and the guard if Host commit/observation fails.
        This is not a timeout-based recovery of an unknown worker.
        """
        with self.lock:
            if self.files.unknown_handles:
                return False
            self.closed_io.add(key)
            try:
                ended = host_file_io.finish(self.host, self.guard, key, handles_closed=True)
            except Exception:
                return False
            if ended:
                self.closed_io.discard(key)
            return ended

    def _finish_pending_io(self) -> None:
        for key in tuple(self.closed_io):
            self._finish_closed_io(key)

    def _work(self) -> None:
        if not self.guard.locked and not self.guard.acquire():
            return
        try:
            while not self.stop.is_set():
                with self.file_lock:
                    self._drain()
                self.wake.wait(0.5)
                self.wake.clear()
        except Exception:
            self.manager_error = "download_coordinator_error"
            with self.store.transaction() as conn:
                for row in conn.execute(
                    "SELECT id FROM model_download_operations WHERE state IN('accepted','downloading','verifying')"
                ).fetchall():
                    from .restore15 import archived

                    if archived(self.store.home, "download", row["id"]):
                        continue
                    self._state(conn, row["id"], "paused", self.manager_error)

    def _drain(self) -> None:
        self.host.require_boundary("model_downloads._drain")
        while not self.stop.is_set():
            self._revalidate_active()
            with self.store.transaction() as conn:
                rows = [
                    dict(r) for r in conn.execute("SELECT * FROM model_transfers WHERE state='waiting' ORDER BY rowid")
                ]
                row = next((r for r in rows if self._active(conn, r["sha256"])), None)
                if row is not None:
                    member = decode(row["file"]).get("archive_member")
                    if member:
                        parent_sha = member["archive"]["sha256"]
                        parent = next(
                            (r for r in rows if r["sha256"] == parent_sha and self._active(conn, parent_sha)), None
                        )
                        if parent is not None:
                            row = parent
            if row is None:
                self._publish_ready()
                return
            sha = row["sha256"]
            io_key = "model-files:" + new_id()
            # Commands cannot acknowledge a physical end while the Host lease
            # exists but its Personal binding is not yet visible.
            with self.lock:
                with self.store.transaction() as conn:
                    if not self._active(conn, sha):
                        continue
                try:
                    host_file_io.begin(self.host, self.guard, io_key, row["bytes"] - row["offset"] + 65536)
                except PersonalError:
                    with self.store.transaction() as conn:
                        conn.execute(
                            "UPDATE model_transfers SET reason='waiting_host_resources' WHERE sha256=?", (sha,)
                        )
                    return  # Explicit Resume retries admission; never a hidden busy loop.
                try:
                    with self.store.transaction() as conn:
                        conn.execute(
                            "UPDATE model_transfers SET state='downloading',reason='downloading',io_key=? WHERE sha256=?",
                            (io_key, sha),
                        )
                        for active in conn.execute(
                            "SELECT o.id FROM model_interests i JOIN model_download_operations o ON o.id=i.operation_id WHERE i.sha256=? AND i.active=1 AND o.state='accepted'",
                            (sha,),
                        ).fetchall():
                            self._state(conn, active["id"], "downloading", "downloading")
                except BaseException:
                    self._finish_closed_io(io_key)  # No worker or handles exist yet.
                    raise
            outcome: list[str] = []
            permit, abort = Event(), Event()

            def io() -> None:
                permit.wait()
                if abort.is_set():
                    return  # A rejected start can never open transfer handles.
                try:
                    self._transfer(sha)
                except ModelError as exc:
                    outcome.append(exc.code)
                except Exception:
                    outcome.append("file_io")

            worker = None
            try:
                worker = Thread(target=io, name="splime-model-file-io", daemon=True)
                self.io_worker = worker
                worker.start()
            except BaseException:
                abort.set()
                permit.set()
                if worker is not None and worker.ident is not None:
                    worker.join()
                self.io_worker = None
                self._finish_closed_io(io_key)
                raise
            permit.set()
            worker.join(605)
            if worker.is_alive():
                # Keep guard and lease until this exact I/O thread ends.
                worker.join()
                outcome.append("transfer_timeout")
            self.io_worker = None
            ended = self._finish_closed_io(io_key)
            with self.store.transaction() as conn:
                if not ended:
                    conn.execute(
                        "UPDATE model_transfers SET state='unknown',reason='io_end_unknown' WHERE sha256=?", (sha,)
                    )
                    return
                reason = outcome[0] if outcome else "file_hash_verified"
                state = "paused" if reason == "transfer_paused" else "failed" if outcome else "verified"
                conn.execute(
                    "UPDATE model_transfers SET state=?,reason=?,io_key=NULL,offset=CASE WHEN ?='verified' THEN bytes ELSE offset END WHERE sha256=?",
                    (state, reason, state, sha),
                )
                if state == "verified":
                    conn.execute(
                        "INSERT INTO model_cache VALUES(?,?,'verified') ON CONFLICT(sha256) DO UPDATE SET state='verified'",
                        (sha, row["bytes"]),
                    )
                self._settle(conn)
            self._publish_ready()

    def _revalidate_active(self) -> None:
        revision = self.host.policy()["revision"]
        with self.store.transaction() as conn:
            for row in conn.execute(
                "SELECT o.id,p.body FROM model_download_operations o JOIN model_download_plans p ON p.id=o.plan_id WHERE o.state IN('accepted','downloading','verifying')"
            ).fetchall():
                from .restore15 import archived

                if archived(self.store.home, "download", row["id"]):
                    continue
                if decode(row["body"])["policy_revision"] != revision:
                    conn.execute("UPDATE model_interests SET active=0 WHERE operation_id=?", (row["id"],))
                    self._state(conn, row["id"], "pausing", "plan_changed")
            self._settle(conn)

    def _publish_ready(self) -> None:
        self.host.require_boundary("model_downloads._publish_ready")
        with self.store.transaction() as conn:
            candidates = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM model_download_operations WHERE state IN('accepted','downloading','verifying')"
                )
            ]
        for op in candidates:
            from .restore15 import archived

            if archived(self.store.home, "download", op["id"]):
                continue
            with self.lock:
                with self.store.transaction() as conn:
                    current = conn.execute(
                        "SELECT state FROM model_download_operations WHERE id=?", (op["id"],)
                    ).fetchone()[0]
                    if current not in DRIVING:
                        continue
                    pending = conn.execute(
                        "SELECT 1 FROM model_transfers t JOIN model_interests i ON i.sha256=t.sha256 WHERE i.operation_id=? AND t.state!='verified' LIMIT 1",
                        (op["id"],),
                    ).fetchone()
                    if pending:
                        continue
                    plan = decode(
                        conn.execute("SELECT body FROM model_download_plans WHERE id=?", (op["plan_id"],)).fetchone()[0]
                    )
                    self._state(conn, op["id"], "verifying", "verifying_bundle")
                technical = plan["entry"]["technical"]
                if plan.get("source_artifacts_only"):
                    # Each original already passed SHA and atomic cache promotion.
                    # Facts are not an installed model or permission to execute.
                    with self.store.transaction() as conn:
                        self._state(conn, op["id"], "completed", "source_artifacts_verified_profile_not_ready")
                    continue
                # Final verification/publication is data I/O too, with one same owner.
                key = "model-publish:" + new_id()
                try:
                    host_file_io.begin(self.host, self.guard, key, 65536)
                except PersonalError:
                    continue
                try:
                    with self.store.transaction() as conn:
                        conn.execute("INSERT INTO model_publications VALUES(?,?)", (op["id"], key))
                except BaseException:
                    self._finish_closed_io(key)  # Publication has not opened any handles.
                    raise
            failure = None
            try:
                self.files.publish_bundle(technical, self.store._hit)
            except ModelError as exc:
                failure = exc.code
            except Exception:
                failure = "file_io"
            ended = self._finish_closed_io(key)
            with self.store.transaction() as conn:
                current = conn.execute(
                    "SELECT state FROM model_download_operations WHERE id=?", (op["id"],)
                ).fetchone()[0]
                if not ended:
                    self._state(conn, op["id"], "paused", "io_end_unknown")
                    continue
                conn.execute("DELETE FROM model_publications WHERE operation_id=?", (op["id"],))
                if failure:
                    self._state(conn, op["id"], "failed", failure)
                    continue
                if current not in DRIVING:
                    self._settle(conn)
                    continue
                ident = technical["identity"]
                conn.execute(
                    "INSERT INTO model_installations VALUES(?,?,?,?,?,?,'verified',?) ON CONFLICT(model_id,model_revision) DO UPDATE SET state='verified'",
                    (
                        new_id(),
                        technical["bundle_sha256"],
                        ident["id"],
                        ident["revision"],
                        encode(plan["entry"]),
                        encode(technical),
                        utc_now(),
                    ),
                )
                self.store._hit("model_before_install_commit")
                self._state(conn, op["id"], "completed", "files_verified_runtime_unavailable")
            self.store._hit("model_after_install_commit")

    def installations(self) -> list[dict[str, Any]]:
        current = {(e["id"], e["revision"]) for e in self.catalog.current()["entries"]}
        with self.store.transaction() as conn:
            rows = [
                dict(r) for r in conn.execute("SELECT * FROM model_installations ORDER BY created_at DESC LIMIT 256")
            ]
        return [
            {
                **r,
                "state": self.current_file_state(decode(r["technical"]), r["state"]),
                "stored_state": r["state"],
                "metadata": decode(r["metadata"]),
                "technical": decode(r["technical"]),
                "removed_from_catalog": (decode(r["metadata"])["id"], decode(r["metadata"])["revision"]) not in current,
                "runtime_state": "unavailable",
                "runtime_self_test": "NOT_RUN",
            }
            for r in rows
        ]

    def current_file_state(self, technical: dict[str, Any], stored_state: str, *, io_key: str | None = None) -> str:
        try:
            with self.verification_io(existing_key=io_key):
                return self._current_file_state(technical, stored_state)
        except (PersonalError, ModelError):
            return "unknown"

    def _current_file_state(self, technical: dict[str, Any], stored_state: str) -> str:
        from spl.daemon.resource_boundary import ResourceLaunchRefusal

        try:
            self.host.require_boundary("model_file_verification")
        except ResourceLaunchRefusal:
            return "unknown"  # Historical stored state is not current proof; no weight read/hash.
        if stored_state == "deleted":
            return "absent"
        # One shared bounded deadline includes every artifact and bundle
        # manifest. A constant2s otherwise rejects a correctly retained large
        # model before the existing launch/current-file gate can verify it.
        deadline = time.monotonic() + verification_seconds(
            sum(f["bytes"] for f in technical["files"]) + (8 << 20), minimum=2
        )
        try:
            for artifact in technical["files"]:
                if time.monotonic() >= deadline:
                    return "unknown"
                if not self.files.verified(artifact, seconds=max(0.001, deadline - time.monotonic())):
                    return "corrupt"
            if time.monotonic() >= deadline:
                return "unknown"
            manifest = canonical(
                sorted(
                    [{k: f[k] for k in ("name", "roles", "sha256", "bytes", "format")} for f in technical["files"]],
                    key=lambda f: f["name"],
                )
            )
            if not self.files.verified(
                {"sha256": technical["bundle_sha256"], "bytes": len(manifest)},
                area="bundles",
                seconds=max(0.001, deadline - time.monotonic()),
            ):
                return "corrupt"
            if time.monotonic() > deadline:
                return "unknown"
        except ModelError as exc:
            return "unknown" if exc.code in {"file_verification_timeout", "file_io_unknown"} else "corrupt"
        except OSError:
            return "unknown"
        return "verified"

    def catalog_view(self) -> dict[str, Any]:
        from .model_assessment import assessment

        snapshot = self.catalog.current()
        return {
            "schema_version": 1,
            "catalog_revision": snapshot["catalog_revision"],
            "catalog_digest": snapshot["digest"],
            "published_at": snapshot["published_at"],
            "publisher": snapshot["publisher"],
            "source": "bundled (offline)",
            "update_error": self.catalog.update_error,
            "entries": [{**e, "assessment": assessment(self.host, e)} for e in self.catalog.usable_entries()],
            "installations": self.installations(),
            "operations": self.operations(),
            "download_policy": self.policy(),
            "fixture": self.transport.fixture,
            "runtime_ready": False,
            "runtime_self_test": "NOT_RUN",
            "manager_error": self.manager_error,
        }

    def delete_preview(self, installation_id: str) -> dict[str, Any]:
        from .model_cleanup import preview

        return preview(self, installation_id)

    def delete_files(self, command_id: str, plan_id: str, plan_digest: str) -> dict[str, Any]:
        self.host.require_boundary("model_downloads.delete_files")
        from .model_cleanup import delete

        return delete(self, command_id, plan_id, plan_digest)

    def retain(self, bundle: str, kind: str, reference: str, expires_at: str | None = None) -> None:
        from .model_cleanup import retain

        retain(self, bundle, kind, reference, expires_at)

    def close(self) -> None:
        if self.closed:
            return
        self.stop.set()
        self.wake.set()
        if self.thread is not None:
            self.thread.join(remaining_shutdown(10))
            if self.thread.is_alive():
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        if self.io_worker is not None:
            self.io_worker.join(remaining_shutdown(10))
            if self.io_worker.is_alive():
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        self._finish_pending_io()
        if self.closed_io or self.files.unknown_handles:
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        self._recover()  # Paused state is durable, resources end only after join.
        self.files.close()
        self.guard.close()
        self.closed = True
