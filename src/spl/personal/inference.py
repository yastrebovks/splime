"""Personal07 runtime service: existing catalog, file manager, supervisor and Host."""

from __future__ import annotations
from .shutdown86 import remaining as remaining_shutdown

from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
import platform
import os
import hashlib
from pathlib import Path
import secrets
import socket
import subprocess
from threading import Event, RLock, Thread, current_thread
import time
from typing import Any, cast

from spl._process import run_process_tree
from .database import decode, encode
from .dispatch_process import child_environment, identity, terminate_owned, process_argv
from .inference_adapter import BUILD, FAMILY, COMMIT, PROTOCOL, CAPABILITIES, output_schema
from .inference_backend import CONTRACT, IMPLEMENTATION_FILES, GenerationTransport, provider_for
from .model_catalog import ModelError
from .launch_options import resolve as resolve_launch_options
from .errors import PersonalError
from .model_assessment import hardware_v2
from .validation import digest, integer, new_id, utc_now, validate
from .runtime_materialization import RuntimeMaterialization, DIRECTORY_ALLOWANCE, fact
from .inference_ownership11 import OwnedResidents, addressed

TERMINAL = {"completed", "failed", "cancelled", "unavailable", "paused"}


@dataclass(frozen=True)
class _RequestTransportBinding11:
    operation_id: str
    request_digest: str
    generation: int
    resident_id: str
    lease: str
    worker: Thread
    transport: GenerationTransport | None


@dataclass(frozen=True)
class _RequestTransportEnd11:
    binding: _RequestTransportBinding11
    positive: bool


BOUNDS = {
    "load_seconds": 60,
    "self_test_seconds": 30,
    "operation_seconds": 120,
    "max_input_bytes": 4096,
    "self_test_tokens": 64,
    "max_output_tokens": 512,
    "attempts": 1,
}


def context_summary(parts: list[dict[str, Any]]) -> dict[str, str]:
    """Executed provenance only; cache labels describe mode, never a hit.

    cold_single_request is the retained wire label for a namespace-enabled
    singleton, not an observation of a miss/hit. Different namespaces or an
    enabled/Off mixture are explicit mixed; per-part facts remain authoritative.
    """
    templates = {p["template"] for p in parts}
    namespaces = {p["cache_namespace"] for p in parts}
    return dict(
        template=next(iter(templates)) if len(templates) == 1 else "mixed",
        cache="off"
        if namespaces == {None}
        else "cold_single_request"
        if len(parts) == 1
        else "bounded_same_runtime_sequence"
        if None not in namespaces and len(namespaces) == 1
        else "mixed",
    )


class InferenceService(OwnedResidents):
    def __init__(self, models: Any, *, test_driver: Any = None):
        self.models, self.store, self.host = models, models.store, models.host
        if test_driver is not None and not models.catalog.fixture:
            raise ModelError("fixture_configuration_invalid")
        self.driver = test_driver
        self.synthetic = models.catalog.fixture
        self.scope = "personal07:" + self.store.installation_id
        self.lock = RLock()
        self.workers: dict[str, Thread] = {}
        self.cancels: dict[str, Event] = {}
        self._init_owners11()
        self.child: subprocess.Popen[str] | None = None
        self.witness: dict[str, Any] | None = None
        self.server_thread: Thread | None = None
        self.server_error: BaseException | None = None
        self.adapter: GenerationTransport | None = None
        self.request_adapters: dict[str, GenerationTransport] = {}
        self._request_transport_bindings11: dict[str, _RequestTransportBinding11] = {}
        self._request_transport_ends11: dict[str, _RequestTransportEnd11] = {}
        self.resident: str | None = None
        self.closing = False
        self.materialization = RuntimeMaterialization(models, self.scope)
        self._recover()

    def _get(self, op: str, *, connection=None) -> dict[str, Any]:
        validate("personal_id", op)
        if connection is None:
            with self.store.transaction() as conn:
                return self._get(op, connection=conn)
        r = connection.execute("SELECT * FROM runtime07_operations WHERE id=?", (op,)).fetchone()
        if r is None:
            raise ModelError("runtime_operation_missing")
        return {**dict(r), "body": decode(r["body"]), "result": decode(r["result"]) if r["result"] else None}

    def operation(self, op: str) -> dict[str, Any]:
        r = self._get(op)
        return {
            "schema_version": 1,
            "installation_id": self.store.installation_id,
            "project_id": self.store.project_id,
            "operation_id": op,
            "request_digest": r["digest"],
            "kind": r["body"]["kind"],
            "plan_id": r["body"].get("plan_id"),
            "plan_digest": r["body"].get("digest"),
            "state": r["state"],
            "revision": r["revision"],
            "reason": r["reason"],
            "generation": r["generation"],
            "result": r["result"],
            "return_context": r["body"].get("return_context"),
            "evidence_kind": "CONTROLLED_PROCESS" if self.synthetic else "EXACT_MODEL",
            "authorizes_task": False,
        }

    def operations(self) -> list[dict[str, Any]]:
        with self.store.transaction() as conn:
            ids = [r[0] for r in conn.execute("SELECT id FROM runtime07_operations ORDER BY rowid DESC LIMIT 100")]
        return [self.operation(i) for i in ids]

    def events(self, op: str, after: int = 0) -> list[dict[str, Any]]:
        self._get(op)
        integer(after, minimum=0, maximum=1000)
        with self.store.transaction() as conn:
            return [
                {"seq": r[0], **decode(r[1])}
                for r in conn.execute(
                    "SELECT seq,body FROM runtime07_events WHERE id=? AND seq>? ORDER BY seq LIMIT 100", (op, after)
                )
            ]

    def _append_event(self, conn: Any, op: str, value: dict[str, Any]) -> None:
        seq = conn.execute("SELECT COALESCE(max(seq),0)+1 FROM runtime07_events WHERE id=?", (op,)).fetchone()[0]
        if seq > 1000 or "chunk" in value and seq > 984:
            # Reserve bounded history space for failure/cancel/recovery outcomes.
            raise ModelError("runtime_event_limit")
        conn.execute("INSERT INTO runtime07_events VALUES(?,?,?)", (op, seq, encode(value)))

    def _event(self, op: str, value: dict[str, Any]) -> None:
        with self.store.transaction() as conn:
            state = conn.execute("SELECT state FROM runtime07_operations WHERE id=?", (op,)).fetchone()
            if state and state[0] in TERMINAL | {"unknown"}:
                return
            self._append_event(conn, op, value)

    def event_boundary(self, op: str) -> tuple[str, int]:
        self._get(op)
        with self.store.transaction() as conn:
            state = conn.execute("SELECT state FROM runtime07_operations WHERE id=?", (op,)).fetchone()[0]
            end = conn.execute("SELECT COALESCE(max(seq),0) FROM runtime07_events WHERE id=?", (op,)).fetchone()[0]
        return state, end

    def _state(self, op: str, state: str, reason: str, result: Any = None) -> None:
        from .restore15 import require_new

        require_new(self.store.home, "runtime", op)
        with self.store.transaction() as conn:
            prior = conn.execute("SELECT state,result FROM runtime07_operations WHERE id=?", (op,)).fetchone()
            if prior and prior[0] in TERMINAL:
                return
            if result is None and prior and prior[1]:
                result = decode(prior[1])
            prior_result = decode(prior[1]) if prior and prior[1] else {}
            if prior_result.get("request_owner11") is not None:
                result = {**(result or {}), "request_owner11": prior_result["request_owner11"]}
            timing = dict(prior_result.get("timing11", {}))
            now = time.time()
            phase = {"waiting_resources": "queue", "loading": "load", "generating": "inference"}.get(state)
            if phase:
                timing.setdefault(phase + "_started_at", now)
            for name in ("queue", "load", "inference"):
                if name + "_started_at" in timing and (
                    state in TERMINAL | {"unknown", "ready"} or phase and phase != name
                ):
                    timing.setdefault(name + "_ended_at", now)
            if timing:
                result = {**(result or {}), "timing11": timing}
            materialization = getattr(self, "materialization", None)
            if materialization is not None and op in materialization.records:
                result = {**(result or {}), "materialization": materialization.records[op]}
            conn.execute(
                "UPDATE runtime07_operations SET state=?,reason=?,revision=revision+1,result=? WHERE id=?",
                (state, reason, encode(result) if result is not None else None, op),
            )
            # State, result and its event have a single durable commit boundary.
            self._append_event(conn, op, {"state": state, "reason": reason})
            accounting = getattr(self, "context_accounting", None)
            if accounting is not None and state in TERMINAL | {"unknown"}:
                accounting.settle(conn, op, state, reason, result)

    def _worker_current(self, op: str) -> None:
        saved = self._get(op)
        if "_resource_profile09" in saved["body"]:
            from spl.daemon.resource_modes import matches

            matches(self.host, saved["body"]["_resource_profile09"])
        r = self._get(op)
        with self.store.transaction() as conn:
            slot = conn.execute(
                "SELECT operation_id,generation FROM runtime11_slots WHERE operation_id=?", (op,)
            ).fetchone()
        if self.closing or self.cancels.get(op, Event()).is_set():
            raise ModelError("inference_cancelled")
        if r["state"] in TERMINAL | {"unknown"} or slot is None or slot[0] != op or slot[1] != r["generation"]:
            raise ModelError("runtime_generation_changed")

    def _transport_unknown11(self, op: str | None = None) -> bool:
        # This outcome is published before the fallible durable receipt. An
        # explicit independent-cleanup failure cannot be erased by Host END,
        # cancellation, reconciliation, or a later missing receipt field.
        with self.lock:
            if op is not None:
                closure = self._request_transport_ends11.get(op)
                return closure is not None and not closure.positive
            return any(not closure.positive for closure in self._request_transport_ends11.values())

    def _recover(self) -> None:
        # Existing Host reconciliation establishes end, never TTL or stale UI.
        physical = {r["key"]: r for r in self.host.reconcile() if r["scope"] == self.scope}
        with self.store.transaction() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM runtime07_operations WHERE state NOT IN('completed','failed','cancelled','unavailable','paused')"
                )
            ]
        for r in rows:
            from .restore15 import archived

            if archived(self.store.home, "runtime", r["id"]):
                continue
            saved = decode(r["result"]) if r["result"] else {}
            # A released model-process lease proves the server tree ended, not
            # that an independent HTTP waiter/cleanup owner ended.  Preserve
            # this durable uncertainty across reopen/reconcile and cancellation.
            if saved.get("transport_end", {}).get("state") == "unknown" or self._transport_unknown11(r["id"]):
                continue
            if decode(r["body"])["kind"] == "unload":
                # An unload has no process lease of its own.  Its missing lease
                # cannot prove the addressed resident ended.  Reconcile only
                # the durable original target, never the current other slot.
                target = saved.get("resident_operation")
                try:
                    loaded = self._get(target) if isinstance(target, str) else None
                except ModelError:
                    loaded = None
                lease = physical.get(loaded["lease"]) if loaded else None
                valid = bool(
                    loaded
                    and loaded["body"]["kind"] in {"load", "preparation"}
                    and loaded["generation"] == decode(r["body"])["expected_generation"]
                    and lease
                    and lease["scope"] == self.scope
                    and lease["uncertainty"] is None
                    and lease["state"] in {"released", "cancelled", "expired"}
                    and (lease["state"] == "released" or lease["no_start_proven"])
                    and (loaded["result"] or {}).get("transport_end", {}).get("state") != "unknown"
                )
                if valid:
                    if (loaded["result"] or {}).get("materialization") and target not in self.materialization.records:
                        self.materialization.records[target] = loaded["result"]["materialization"]
                    if self.materialization.io_ended(target) and self._stop(target):
                        self._state(target, "completed", "unloaded_positive_end")
                        self._state(r["id"], "completed", "unloaded_positive_end", saved)
                continue
            if saved.get("materialization") and r["id"] not in self.materialization.records:
                self.materialization.records[r["id"]] = saved["materialization"]
            worker = self.workers.get(r["id"])
            if worker is not None and worker.is_alive():
                continue
            owner = self._owners11.get(r["id"])
            if (
                owner
                and owner.resident == r["id"]
                and owner.server_thread
                and owner.server_thread.is_alive()
                and r["state"] != "unknown"
            ):
                from .dispatch_process import alive

                if owner.witness and alive(owner.witness):
                    continue
            lease = physical.get(r["lease"])
            io_ended = self.materialization.io_ended(r["id"])
            ended = (
                lease is None
                or lease["state"] in {"released", "cancelled", "expired"}
                or bool(lease["no_start_proven"] and io_ended)
            )
            if decode(r["body"])["kind"] == "preparation":
                try:
                    files = self.models.operation(r["id"])
                except ModelError:
                    files = None
                if files and files.get("physical_io_active"):
                    ended = False
            ended = ended and io_ended
            if saved.get("host_end", {}).get("state") == "unknown" and lease is None:
                continue
            if ended:
                ended = self._stop(r["id"])
            self._state(
                r["id"],
                "paused" if ended else "unknown",
                "restart_requires_explicit_action" if ended else "process_end_unknown",
                {**saved, "host_end": dict(state="ended", proof="canonical_host_reconciliation_and_owned_cleanup")}
                if ended and saved.get("host_end")
                else None,
            )
            if ended:
                self._clear_slot(r["id"])
        with self.store.transaction() as conn:
            live = conn.execute("SELECT 1 FROM runtime07_slot WHERE operation_id IS NOT NULL").fetchone()
            if not live:
                conn.execute("UPDATE runtime07_slot SET generation=generation+1,operation_id=NULL")

    def reconcile(self) -> dict[str, Any]:
        with self.lock:
            for owner in list(self._owners11.values()):
                if owner.resident and self._get(owner.resident)["state"] == "unknown":
                    if not self._stop(owner.resident):
                        return self.view()
            self._recover()
            return self.view()

    def view(self) -> dict[str, Any]:
        with self.store.transaction() as conn:
            slot = dict(conn.execute("SELECT * FROM runtime07_slot").fetchone())
            residents = [dict(r) for r in conn.execute("SELECT * FROM runtime11_slots ORDER BY generation")]
            evidence = [decode(r[0]) for r in conn.execute("SELECT body FROM runtime07_evidence LIMIT 256")]
            transport_unknown = conn.execute(
                "SELECT 1 FROM runtime07_operations WHERE state='unknown' AND json_extract(result,'$.transport_end.state')='unknown' LIMIT 1"
            ).fetchone()
        return {
            "schema_version": 1,
            "capabilities": CAPABILITIES,
            "bounds": BOUNDS,
            "slot": slot,
            "resident_generations": [
                {
                    **r,
                    "state": self._get(r["operation_id"])["state"],
                    "profile_id": self._get(r["operation_id"])["body"].get("profile_id"),
                    "profile_revision": self._get(r["operation_id"])["body"].get("profile_revision"),
                    "scope": ("selected_exact_pair" if self._selected_parallel11() else "owner_exact_pair_trial")
                    if r["trial_digest"]
                    else "serial",
                    "public_parallel_enabled": self._selected_parallel11(),
                }
                for r in residents
            ],
            "operations": self.operations(),
            "qualifications": evidence,
            "runtime_state": "unknown"
            if transport_unknown
            or self._transport_unknown11()
            or any(self._get(r["operation_id"])["state"] == "unknown" for r in residents)
            else "ready"
            if any(self._get(r["operation_id"])["state"] == "ready" for r in residents)
            else self._get(slot["operation_id"])["state"]
            if slot["operation_id"]
            else "unloaded",
            "live_inference_qualification": "NOT_RUN" if self.synthetic else "EXACT_TUPLE_REQUIRED",
        }

    def _selected_parallel11(self):
        from spl.daemon.parallel_profiles11 import selected

        with self.host.transaction() as c:
            return selected(self.host, c) is not None

    def applicable_qualifications(self) -> list[dict[str, Any]]:
        """Current exact tuples only; fixture/old hardware/missing bytes confer no readiness."""
        from spl.daemon.resource_boundary import ResourceLaunchRefusal

        try:
            self.host.require_boundary("inference_qualification_readback")
        except ResourceLaunchRefusal:
            return []
        if self.synthetic:
            return []
        applicable = []
        for entry in self.models.catalog.current()["entries"]:
            if entry["technical"] is None:
                continue
            exact = self._tuple(entry)
            with self.store.transaction() as conn:
                row = conn.execute(
                    "SELECT body FROM runtime07_evidence WHERE tuple_digest=?", (exact["digest"],)
                ).fetchone()
            if row is None:
                continue
            evidence = decode(row[0])
            if (
                evidence.get("tuple") != exact
                or evidence.get("self_test") != "EXACT_MODEL_PASS"
                or evidence.get("physical_end") != "owned_tree_ended"
            ):
                continue
            try:
                self._check(entry)
            except ModelError:
                continue
            applicable.append(evidence)
        return applicable

    def _entry(self, profile_id: str, revision: int, settings: dict[str, Any]) -> dict[str, Any]:
        entry = cast(dict[str, Any], self.models.catalog.resolve(profile_id, revision, settings))
        from .launch_options import resolve

        entry["launch_options"] = resolve(self.host.policy()["limits"], entry)
        return entry

    def backend_capabilities(self, profile_id: str, revision: int) -> dict[str, Any]:
        """Read-only declared-profile snapshot; no derived identity registration.

        Plan/load alone resolve settings variants through the existing catalog.
        Inspection is never ready/admission or Task authorization.
        """
        entry = self.models.catalog.entry(profile_id, revision)
        return provider_for(entry).inspect(entry)

    def _check(self, entry: dict[str, Any], *, files: bool = True, io_key: str | None = None) -> None:
        t = entry["technical"]
        runtime = t["runtime"]
        if runtime["family"] != FAMILY or runtime["build"] != BUILD or runtime["source_revision"] != COMMIT:
            raise ModelError("runtime_build_unsupported")
        if t["settings"]["parallel_requests"] != 1:
            raise ModelError("runtime_parallelism_unsupported")
        if self.driver is None:
            machine = platform.machine().lower()
            host_arch = {"aarch64": "arm64", "amd64": "x86_64"}.get(machine, machine)
            if (runtime["platform"]["os"], runtime["platform"]["arch"]) != (platform.system(), host_arch):
                raise ModelError("runtime_platform_unsupported")
            members = [f for f in t["files"] if f["sha256"] in runtime["dependency_sha256"]]
            if len(members) != len(runtime["dependency_sha256"]) or any(
                "dependency" not in f["roles"] for f in members
            ):
                raise ModelError("runtime_materialization_unavailable")
        if not t["resource_estimate"]:
            raise ModelError("runtime_resource_estimate_missing")
        provider_for(entry).prepare(entry)
        if files:
            with self.store.transaction() as conn:
                rows = conn.execute(
                    "SELECT state FROM model_installations WHERE bundle=?", (t["bundle_sha256"],)
                ).fetchall()
            if not any(self.models.current_file_state(t, r[0], io_key=io_key) == "verified" for r in rows):
                raise ModelError("verified_bundle_unavailable")

    def _tuple(self, entry: dict[str, Any]) -> dict[str, Any]:
        value = {
            "technical_digest": digest(entry["technical"]),
            "launch_options": entry.get("launch_options")
            or resolve_launch_options(self.host.policy()["limits"], entry),
            "resource_profile_digest": digest(self.host.execution_profile()),
            "adapter_implementation": digest(
                {n: hashlib.sha256(Path(__file__).with_name(n).read_bytes()).hexdigest() for n in IMPLEMENTATION_FILES}
            ),
            "hardware": hardware_v2()["fingerprint"],
            "adapter": FAMILY + ":" + BUILD + ":" + PROTOCOL + ":" + CONTRACT,
            "validation": "closed-json-v1",
            "evidence_kind": "CONTROLLED_PROCESS" if self.synthetic else "EXACT_MODEL",
        }
        return {**value, "digest": digest(value)}

    def plan(self, profile_id: str, revision: int, settings: dict[str, Any], return_context: Any) -> dict[str, Any]:
        self.host.require_boundary("inference.plan")
        # Same06 file plan, sources and allowance
        # No network/resource authority from preview.
        if return_context is not None:
            self.models._return_context(return_context)
        download = self.models.plan(profile_id, revision, settings, return_context)
        entry = download["entry"]
        reason = download.get("blocked_reason")
        try:
            self._check(entry, files=False)
        except ModelError as exc:
            reason = exc.code
        life = self.host.lifecycle()
        if not life["execution_enabled"] or life["queue_paused"]:
            reason = "execution_disabled" if not life["execution_enabled"] else "queue_paused"
        exact = self._tuple(entry)
        with self.store.transaction() as conn:
            prior = conn.execute(
                "SELECT body FROM runtime07_evidence WHERE tuple_digest=?", (exact["digest"],)
            ).fetchone()
        value = {
            "schema_version": 1,
            "plan_id": new_id(),
            "installation_id": self.store.installation_id,
            "profile_id": profile_id,
            "profile_revision": revision,
            "settings": settings,
            "return_context": return_context,
            "download": download,
            "tuple": exact,
            "bounds": BOUNDS,
            "policy_revision": self.host.policy()["revision"],
            "blocked_reason": reason,
            "self_test_required": prior is None,
            "qualified_evidence": decode(prior[0]) if prior else None,
            "runtime_storage": {
                "copy_bytes": self._copy_bytes(entry),
                "directory_allowance_bytes": DIRECTORY_ALLOWANCE,
                "peak_extra_disk_bytes": self._copy_bytes(entry) + DIRECTORY_ALLOWANCE if prior is None else 0,
                "retention": "until_positive_process_and_io_end_then_bounded_cleanup",
            },
            "peak_extra_disk_bytes": max(
                download["peak_extra_disk_bytes"],
                download["missing_body_bytes"]
                + (self._copy_bytes(entry) + DIRECTORY_ALLOWANCE if prior is None else 0),
            ),
            "disk_reserve_bytes": self.host.policy()["limits"]["disk_reserve_bytes"],
        }
        value["digest"] = digest(value)
        with self.store.transaction() as conn:
            conn.execute(
                "INSERT INTO runtime07_plans VALUES(?,?,?)", (value["plan_id"], value["digest"], encode(value))
            )
        return value

    def _ended_unknown_requests11(self) -> dict[str, tuple]:
        """Observe positive END without rewriting a lost historical receipt.

        Host reads precede the Personal writer. A missing worker, unknown
        transport, or merely absent process is never an END proof.
        """
        with self.store.transaction() as conn:
            ids = [
                r[0]
                for r in conn.execute(
                    "SELECT id FROM runtime07_operations WHERE state='unknown' AND json_extract(body,'$.kind')='inference'"
                )
            ]
        ended = {}
        for entity in ids:
            worker = self.workers.get(entity)
            if worker is None or worker.ident is None or worker.is_alive():
                continue
            try:
                row = self._get(entity)
                result = row["result"] or {}
                binding = self._request_transport_bindings11.get(entity)
                closure = self._request_transport_ends11.get(entity)
                if binding is None or closure is None or closure.binding is not binding or not closure.positive:
                    continue
                if binding.worker is not worker or binding.transport is None:
                    continue
                if (binding.operation_id, binding.request_digest, binding.generation, binding.lease) != (
                    row["id"],
                    row["digest"],
                    row["generation"],
                    row["lease"],
                ):
                    continue
                if (
                    result.get("transport_end", {}).get("state") == "unknown"
                    or result.get("host_end", {}).get("state") == "unknown"
                ):
                    continue
                lease = self.host.lookup(row["lease"]) if row["lease"] else None
                if (
                    not lease
                    or lease["state"] != "released"
                    or lease["uncertainty"] is not None
                    or lease["scope"] != self.scope
                    or not lease["process"]
                ):
                    continue
                consumer = decode(lease["consumer"])
                if (
                    consumer.get("kind") != "inference07"
                    or consumer.get("operation_id") != entity
                    or consumer.get("generation") != row["body"]["generation"]
                ):
                    continue
                if binding.resident_id != consumer.get("resident"):
                    continue
                parent = self._get(consumer["resident"])
                owner = self.host.lookup(parent["lease"]) if parent["lease"] else None
                if parent["state"] not in TERMINAL or parent["generation"] != row["body"]["generation"]:
                    continue
                if (
                    not owner
                    or owner["state"] != "released"
                    or owner["uncertainty"] is not None
                    or owner["scope"] != self.scope
                    or not owner["process"]
                ):
                    continue
                owner_consumer = decode(owner["consumer"])
                if owner_consumer.get("kind") != "model07" or owner_consumer.get("operation_id") != parent["id"]:
                    continue
                if not self.materialization.io_ended(entity) or not self.materialization.io_ended(parent["id"]):
                    continue
                ended[entity] = (
                    row["id"],
                    row["revision"],
                    row["digest"],
                    row["lease"],
                    row["generation"],
                    binding,
                    closure,
                )
            except (PersonalError, ModelError, KeyError, TypeError):
                continue
        return ended

    def _accept(self, op: str, body: dict[str, Any], *, slot: bool = False) -> bool:
        validate("personal_id", op)
        profile = self.host.execution_profile()
        original_digest = digest(body)
        body = {**body, "_resource_profile09": profile}
        hashed = digest(body)
        # Idempotent readback needs no current launch capability or profile.
        # A changed command still conflicts before any new effect.
        with self.store.transaction() as conn:
            from .context_registration96 import require_registration

            require_registration(conn, op)
            old = conn.execute("SELECT digest,body FROM runtime07_operations WHERE id=?", (op,)).fetchone()
            if old:
                if (
                    old[0] != hashed
                    and digest(
                        {k: v for k, v in decode(old[1]).items() if k not in ("_resource_profile09", "_launch_options")}
                    )
                    != original_digest
                ):
                    raise ModelError("idempotency_conflict")
                return False
        entry = None
        trial = None
        identity = None
        if slot:
            if body["kind"] == "preparation":
                with self.store.transaction() as c:
                    plan = decode(
                        c.execute("SELECT body FROM runtime07_plans WHERE id=?", (body["plan_id"],)).fetchone()[0]
                    )
                entry = plan["download"]["entry"]
            else:
                entry = self._entry(body["profile_id"], body["profile_revision"], body["settings"])
            from .launch_options import resolve

            body["_launch_options"] = entry.get("launch_options") or resolve(self.host.policy()["limits"], entry)
            entry["launch_options"] = body["_launch_options"]
            hashed = digest(body)
            exact = self._tuple(entry)
            identity = digest(exact)
            from spl.daemon.qualification11 import member

            trial = member(self.host, entry, exact, op, self.store)
        ended_unknowns = self._ended_unknown_requests11() if slot and not trial else {}
        with self.store.transaction() as conn:
            from .context_registration96 import require_registration

            require_registration(conn, op)
            old = conn.execute("SELECT digest,body FROM runtime07_operations WHERE id=?", (op,)).fetchone()
            if old:
                if (
                    old[0] != hashed
                    and digest(
                        {k: v for k, v in decode(old[1]).items() if k not in ("_resource_profile09", "_launch_options")}
                    )
                    != original_digest
                ):
                    raise ModelError("idempotency_conflict")
                return False
            if self.closing:
                raise ModelError("runtime_closing")
            if conn.execute(
                "SELECT 1 FROM runtime07_operations WHERE state='unknown' AND json_extract(result,'$.host_end.state')='unknown' LIMIT 1"
            ).fetchone():
                raise ModelError("runtime_resource_end_unknown")
            if slot and (
                self._transport_unknown11()
                or conn.execute(
                    "SELECT 1 FROM runtime07_operations WHERE state='unknown' AND json_extract(result,'$.transport_end.state')='unknown' LIMIT 1"
                ).fetchone()
            ):
                raise ModelError("runtime_transport_end_unknown")
            if slot and not trial:
                for pending in conn.execute(
                    "SELECT id,revision,digest,lease,generation,state FROM runtime07_operations WHERE state IN('accepted','waiting_resources','generating','cancelling','unknown') AND json_extract(body,'$.kind')='inference'"
                ):
                    receipt = (
                        pending["id"],
                        pending["revision"],
                        pending["digest"],
                        pending["lease"],
                        pending["generation"],
                    )
                    proof = ended_unknowns.get(pending["id"])
                    worker = self.workers.get(pending["id"])
                    if (
                        pending["state"] != "unknown"
                        or proof is None
                        or receipt != proof[:5]
                        or self._request_transport_bindings11.get(pending["id"]) is not proof[5]
                        or self._request_transport_ends11.get(pending["id"]) is not proof[6]
                        or not proof[6].positive
                        or proof[6].binding is not proof[5]
                        or worker is None
                        or proof[5].worker is not worker
                        or worker.ident is None
                        or worker.is_alive()
                    ):
                        raise ModelError("runtime_busy")
            s = dict(conn.execute("SELECT * FROM runtime07_slot").fetchone())
            if slot:
                live = conn.execute("SELECT * FROM runtime11_slots").fetchall()
                if any(r["identity_digest"] == identity for r in live) or len(live) >= (2 if trial else 1):
                    raise ModelError("runtime_busy")
                if trial and any(r["trial_digest"] != digest(trial) for r in live):
                    raise ModelError("runtime_busy")
            generation = (
                s["generation"] + 1
                if slot
                else body.get("generation", body.get("expected_generation", s["generation"]))
            )
            conn.execute(
                "INSERT INTO runtime07_operations VALUES(?,?,?,'accepted',1,'explicit_intent',?,NULL,NULL,?)",
                (op, hashed, encode(body), generation, utc_now()),
            )
            from .context_registration96 import record_bound

            record_bound(conn, op, family="runtime07", request_digest=hashed)
            if body["kind"] == "inference":
                conn.execute(
                    "UPDATE runtime07_operations SET result=? WHERE id=?",
                    (encode(dict(request_owner11=dict(version=1, phase="not_started"))), op),
                )
            if slot:
                conn.execute("UPDATE runtime07_slot SET generation=?,operation_id=?", (generation, op))
                conn.execute(
                    "INSERT INTO runtime11_slots VALUES(?,?,?,?)",
                    (identity, op, generation, digest(trial) if trial else None),
                )
        return True

    def _launch(self, op: str, function: Any) -> None:
        self.host.require_boundary("inference._launch")
        self.cancels[op] = Event()

        def work() -> None:
            try:
                with self._owner_context11(op):
                    function()
            except BaseException as exc:
                self._fail(op, exc)
            finally:
                self.request_adapters.pop(op, None)

        context = copy_context()
        t = Thread(target=lambda: context.run(work), name="personal07-" + op, daemon=True)
        self.workers[op] = t
        t.start()

    @staticmethod
    def _group11(entry: dict[str, Any]) -> dict[str, Any]:
        return dict(
            profile_id=entry["id"], profile_revision=entry["revision"], technical_digest=digest(entry["technical"])
        )

    def _check_trial11(self, loaded, op):
        with self.store.transaction() as c:
            slot = c.execute(
                "SELECT trial_digest FROM runtime11_slots WHERE operation_id=?", (loaded["id"],)
            ).fetchone()
        if slot is None:
            raise ModelError("runtime_generation_changed")
        if slot[0] is not None:
            from spl.daemon.qualification11 import member

            value = member(self.host, loaded["result"]["entry"], self._tuple(loaded["result"]["entry"]), op, self.store)
            if value is None or digest(value) != slot[0]:
                raise ModelError("exact_trial_owner_unavailable")
        return slot[0] is not None

    def resident_facts11(self, op):
        """Addressed readback for the existing Task/Console consumers."""
        with self._owner_context11(op):
            view = self.owner_view11(op)
            r = self._get(op)
            view.update(operation_id=op, generation=r["generation"], state=r["state"])
            return view

    def request_ended11(self, result, *, connection=None, host_connection=None):
        if result.get("state") != "completed" or result.get("result", {}).get("physical_end") != "owned_request_ended":
            return False
        # One order and one writer per database. Callers already holding the
        # Personal writer must supply the existing Host and Personal fences.
        if host_connection is None:
            if connection is not None:
                raise RuntimeError("Host fence required before Personal writer")
            with self.host.transaction() as hc:
                with self.store.transaction() as c:
                    return self.request_ended11(result, connection=c, host_connection=hc)
        if connection is None:
            with self.store.transaction() as c:
                return self.request_ended11(result, connection=c, host_connection=host_connection)
        try:
            row = self._get(result["operation_id"], connection=connection)
            proof = result["result"]["request_end11"]
            if (
                row["state"] != "completed"
                or row["result"].get("request_end11") != proof
                or proof["kind"] != "owned_runtime_request_end11"
                or proof["proof"]["request_operation_id"] != row["id"]
                or proof["proof"]["generation"] != row["body"]["generation"]
            ):
                return False
            owner = host_connection.execute("SELECT * FROM allocations WHERE key=?", (row["lease"],)).fetchone()
            saved = host_connection.execute(
                "SELECT body FROM physical_reconciliations WHERE allocation=?", (row["lease"],)
            ).fetchone()
            return bool(
                owner
                and owner["state"] == "released"
                and owner["uncertainty"] is None
                and saved
                and decode(saved[0]) == proof
                and proof["request_digest"] == owner["digest"]
            )
        except (ModelError, KeyError, TypeError):
            return False

    def _await_lease11(self, op: str, key: str, demand: dict, consumer: dict, entry: dict) -> dict:
        """Bounded waiting outside service lock, with the same intent/deadline."""
        from spl.daemon.host_resources import HostAdmissionRefusal

        scheduling = dict(model=self._group11(entry))
        last = None
        while True:
            if self.cancels[op].is_set():
                self.host.cancel_wait(key)
                raise ModelError("inference_cancelled")
            lease = self.host.request(self.scope, key, demand, consumer=consumer, scheduling=scheduling)
            if lease["state"] == "reserved":
                return lease
            refusal = lease.get("admission_refusal")
            if refusal is None:
                with self.host.transaction() as c:
                    refusal = self.host._refusal(c, key, "request", lease["reason"], {}, self.host._lifecycle(c))
            if lease["state"] != "queued":
                raise HostAdmissionRefusal(refusal)
            if lease["reason"] != last:
                self._state(op, "waiting_resources", lease["reason"], dict(admission_refusal=refusal))
                last = lease["reason"]
            self.cancels[op].wait(0.05)

    def _refuse_admission(self, key: str, lease: dict[str, Any]) -> None:
        from spl.daemon.host_resources import HostAdmissionRefusal

        raise HostAdmissionRefusal(lease["admission_refusal"])

    @addressed
    def _fail(self, op: str, exc: BaseException) -> None:
        with self.lock:
            adapter = getattr(self, "request_adapters", {}).get(op, self.adapter)
            protocol_stop = getattr(adapter, "last_stop", None)
            code = (
                exc.code
                if isinstance(exc, ModelError)
                else getattr(getattr(exc, "code", None), "value", "runtime_failed")
            )
            r = self._get(op)
            if r["state"] in TERMINAL:
                return
            failure_result = dict(r["result"] or {})
            failure_result.setdefault("primary_failure", fact(exc, "inference_operation"))
            secondary = list(failure_result.get("secondary_failures", []))

            def failure(phase, error):
                secondary.append(fact(error, phase))
                failure_result["secondary_failures"] = secondary[-32:]
                failure_result["host_end"] = dict(
                    state="unknown",
                    reason="authority_or_cleanup_unproven",
                    requires="supported_host_reconciliation_with_positive_end_proof",
                )

            transport_unknown = getattr(exc, "physical_io_end_unknown", False) or self._transport_unknown11(op)
            if transport_unknown:
                failure_result["transport_end"] = dict(
                    state="unknown",
                    reason="independent_transport_cleanup_unproven",
                    server_end_is_not_transport_end=True,
                )
            if getattr(exc, "transport_cleanup", None):
                failure_result["transport_cleanup"] = exc.transport_cleanup
            if adapter is not None and hasattr(adapter, "last_diagnostic"):
                from .context_policy import redact

                raw = getattr(adapter, "last_raw", "")
                failure_result["step_diagnostic"] = dict(getattr(adapter, "last_diagnostic", {}))
                failure_result["failed_step"] = dict(
                    input_tokens=getattr(adapter, "last_input_tokens", None),
                    stats=getattr(adapter, "last_stats", {}),
                    raw_response=redact(raw)[:32768],
                    raw_response_digest=digest(raw),
                    completion_stop=protocol_stop,
                    cache_erase=getattr(adapter, "last_cache_erase", None),
                )
            if protocol_stop is not None:
                failure_result["protocol_stop"] = protocol_stop
            if getattr(exc, "resource_refusal", None) is not None:
                failure_result["resource_refusal"] = exc.resource_refusal
            if getattr(exc, "admission_refusal", None) is not None:
                failure_result["admission_refusal"] = exc.admission_refusal
                if getattr(exc, "admission_cleanup", None):
                    failure_result["admission_cleanup"] = exc.admission_cleanup
            if op in self.materialization.records and self.materialization.records[op].get("primary") is None:
                self.materialization.records[op]["primary"] = fact(exc, "lifecycle")
            known = True
            owned_request = None
            try:
                owned_request = self.host.lookup(r["lease"]) if r["lease"] else None
            except BaseException as error:
                failure("failure_host_lookup", error)
                known = False
            request_started = bool(
                owned_request
                and (owned_request["process"] or owned_request["prep"] or not owned_request["no_start_proven"])
            )

            def stop_owned(target):
                try:
                    return self._stop(target)
                except BaseException as error:
                    failure("failure_cleanup:" + target, error)
                    return False

            if r["body"]["kind"] == "preparation":
                try:
                    files = self.models.operation(op)
                    if files.get("physical_io_active"):
                        known = False
                except ModelError as error:
                    if error.code != "receipt_pending":
                        failure("failure_preparation_readback", error)
                        known = False
                except BaseException as error:
                    failure("failure_preparation_readback", error)
                    known = False
            if (
                r["body"]["kind"] == "inference"
                and request_started
                and self.resident
                and self._get(self.resident)["generation"] == r["body"]["generation"]
            ):
                target = self.resident
                known = stop_owned(target) and known
                self._state(
                    target,
                    "completed" if known else "unknown",
                    "request_failed_unloaded" if known else "process_end_unknown",
                )
            # A durable no-start marker precedes every new request binding.
            # Missing arbitrary historical Host rows are never an end witness.
            no_start = (r.get("result") or {}).get("request_owner11", {}).get("phase") == "not_started"
            if self.resident == op or r["lease"] and not (no_start and owned_request is None):
                known = stop_owned(op) and known
            if failure_result.get("host_end", {}).get("state") == "unknown":
                known = False
            known = known and not transport_unknown
            cancelled = self.cancels.get(op, Event()).is_set()
            unknown_reason = (
                "runtime_transport_cleanup_unknown" if transport_unknown else "runtime_resource_end_unknown"
            )
            if not known and not transport_unknown and failure_result.get("host_end", {}).get("state") != "unknown":
                try:
                    unknown_reason = self._end_reason(op)
                except BaseException as error:
                    failure("failure_end_readback", error)
            self._state(
                op,
                "unknown"
                if not known
                else "cancelled"
                if cancelled
                else "unavailable"
                if getattr(exc, "admission_refusal", None) is not None
                or getattr(exc, "resource_refusal", None) is not None
                else "unavailable"
                if code
                in {
                    "profile_information_only",
                    "verified_bundle_unavailable",
                    "runtime_materialization_unavailable",
                    "runtime_platform_unsupported",
                    "resource_wait",
                    "execution_disabled",
                    "queue_paused",
                    "runtime_build_unsupported",
                    "runtime_resource_estimate_missing",
                    "runtime_generation_changed",
                }
                else "failed",
                unknown_reason
                if not known
                else str(
                    (getattr(exc, "admission_refusal", None) or getattr(exc, "resource_refusal", None) or {}).get(
                        "reason", code
                    )
                ),
                failure_result or None,
            )
            if known:
                self._clear_slot(op)

    def _end_reason(self, op: str) -> str:
        if not self.materialization.io_ended(op):
            return "runtime_file_io_unknown"
        if self.materialization.records.get(op, {}).get("staging") == "cleanup_pending":
            return "runtime_staging_cleanup_pending"
        return "process_end_unknown"

    def _clear_slot(self, op: str) -> None:
        with self.store.transaction() as conn:
            conn.execute("UPDATE runtime07_slot SET operation_id=NULL WHERE operation_id=?", (op,))
            conn.execute("DELETE FROM runtime11_slots WHERE operation_id=?", (op,))
            conn.execute("DELETE FROM model_byte_refs WHERE kind='runtime' AND reference=?", (op,))

    def load(
        self, op: str, profile_id: str, revision: int, settings: dict[str, Any], *, recheck: bool = False
    ) -> dict[str, Any]:
        self.host.require_boundary("inference.load")
        if type(recheck) is not bool:
            raise ModelError("invalid_schema")
        body = {"kind": "load", "profile_id": profile_id, "profile_revision": revision, "settings": settings}
        if recheck:
            body["recheck"] = True
        with self.lock:
            if self._accept(op, body, slot=True):
                self._launch(op, lambda: self._load_accepted(op))
        return self.operation(op)

    def _load_accepted(self, op: str) -> None:
        body = self._get(op)["body"]
        entry = cast(
            dict[str, Any], self.models.catalog.resolve(body["profile_id"], body["profile_revision"], body["settings"])
        )
        entry["launch_options"] = body["_launch_options"]
        self._load(op, entry)

    def _copy_bytes(self, entry: dict[str, Any]) -> int:
        if self.driver:
            return 0
        return sum(
            f["bytes"]
            for f in entry["technical"]["files"]
            if "runtime_binary" in f["roles"] or "dependency" in f["roles"]
        )

    def _load(self, op: str, entry: dict[str, Any], *, deadline: float | None = None) -> None:
        whole_deadline = deadline if deadline is not None else time.monotonic() + BOUNDS["operation_seconds"]
        with self.lock:
            self._worker_current(op)
            self._check(entry, files=False)
            from .launch_options import resolve

            entry["launch_options"] = (
                self._get(op)["body"].get("_launch_options")
                or entry.get("launch_options")
                or resolve(self.host.policy()["limits"], entry)
            )
            t = entry["technical"]
            settings = t["settings"]
            estimate = t["resource_estimate"]
            self.models.retain(t["bundle_sha256"], "runtime", op)
            # One existing Host ledger, including I/O and retained staging disk.
            self.materialization.reserve(
                op,
                self._copy_bytes(entry) + DIRECTORY_ALLOWANCE,
                ["llama-server"] + [f["name"] for f in t["files"] if "dependency" in f["roles"]],
            )
            self._check(entry, io_key=self.materialization.key(op))
            demand = {
                "schema_version": 1,
                "resource_class": "model_residency",
                "resident_bytes": estimate["resident_bytes"],
                "scratch_bytes": estimate["scratch_bytes"]
                + estimate["kv_bytes_per_context_token"] * settings["context_tokens"],
                "loading_bytes": estimate["loading_bytes"],
                "tool_bytes": 0,
                "vram_bytes": 0,
                "disk_bytes": 0,
                "cpu_millicores": entry["launch_options"]["cpu_threads"] * 1000,
                "processes": 1,
                "required_enforcement": "admission_monitoring",
            }
            key = self.scope + ":" + op
            with self.store.transaction() as conn:
                conn.execute("UPDATE runtime07_operations SET lease=? WHERE id=?", (key, op))
        lease = self._await_lease11(
            op, key, demand, {"kind": "model07", "tuple": self._tuple(entry)["digest"], "operation_id": op}, entry
        )
        with self.lock:
            self._worker_current(op)
            if self.cancels[op].is_set():
                self.host.cancel_wait(key)
                raise ModelError("inference_cancelled")
            self.resident = op
            self._state(op, "loading", "verified_bundle_host_admitted")
            self.adapter = self._start_server(op, entry, key)
            with self.store.transaction() as c:
                trial_slot = c.execute(
                    "SELECT trial_digest FROM runtime11_slots WHERE operation_id=?", (op,)
                ).fetchone()
            if trial_slot and trial_slot[0] is not None:
                self.materialization.retain_closed_runtime(op)
            adapter = self.adapter
            self.request_adapters[op] = adapter
        deadline = min(whole_deadline, time.monotonic() + BOUNDS["load_seconds"])
        while True:
            if self.cancels[op].is_set():
                raise ModelError("inference_cancelled")
            if time.monotonic() > deadline or self.server_thread is None or not self.server_thread.is_alive():
                raise ModelError("runtime_load_failed")
            try:
                if self._owns_listener(adapter.port) and adapter.json("/health").get("status") == "ok":
                    break
            except (OSError, ModelError):
                pass
            time.sleep(0.05)
        exact = self._tuple(entry)
        with self.store.transaction() as conn:
            prior = conn.execute(
                "SELECT body FROM runtime07_evidence WHERE tuple_digest=?", (exact["digest"],)
            ).fetchone()
        if prior and not self._get(op)["body"].get("recheck", False):
            evidence = decode(prior[0])
            if self.cancels[op].is_set():
                raise ModelError("inference_cancelled")
            with self.lock:
                self._worker_current(op)
                self._state(
                    op,
                    "ready",
                    "previous_exact_test_applies",
                    {"tuple": exact, "self_test": evidence["self_test"], "entry": entry, "probe": evidence["probe"]},
                )
        else:
            with self.lock:
                self._worker_current(op)
                self._state(op, "self_testing", "health_is_not_ready")
            nonce = secrets.token_hex(8)
            schema = {
                "type": "object",
                "properties": {"nonce": {"type": "string", "enum": [nonce]}},
                "required": ["nonce"],
                "additionalProperties": False,
            }
            prompt = "Return only one JSON object matching the supplied schema."
            chat_proof = None
            if hasattr(adapter, "begin_step"):
                adapter.begin_step(
                    seconds=max(0.001, min(BOUNDS["self_test_seconds"], whole_deadline - time.monotonic())),
                    cancelled=self.cancels[op].is_set,
                )
            if not self.synthetic:
                messages = [
                    dict(role="system", content="You are a local assistant. Return only the requested JSON."),
                    dict(role="user", content=prompt),
                ]
                prompt = adapter.apply_template(messages)
                if any(m["content"] not in prompt for m in messages):
                    raise ModelError("runtime_system_role_unsupported")
                chat_proof = dict(
                    kind="exact_runtime_apply_template",
                    serialized_digest=digest(prompt),
                    system_role="literal_system_and_user_content_preserved",
                )
                embedded = t.get("embedded_metadata")
                if embedded:
                    chat_proof.update(
                        gguf_template_digest=embedded["template_digest"], tokenizer_digest=embedded["tokenizer_digest"]
                    )
                else:
                    # The catalogue also supports exact whole-artifact role
                    # identities. Do not relabel them as encoded GGUF values.
                    chat_proof.update(
                        gguf_template_digest=None,
                        tokenizer_digest=None,
                        identity_kind="artifact_sha256",
                        template_artifact_sha256=t["identity"]["template_digest"],
                        tokenizer_artifact_sha256=t["identity"]["tokenizer_digest"],
                    )
            tokens = adapter.tokenize(prompt)
            if len(tokens) + 64 > settings["context_tokens"]:
                raise ModelError("runtime_context_limit")
            from spl.daemon.qualification11 import completion

            completion(self.host, op, self_test=True, max_tokens=64, store=self.store)
            answer = adapter.generate(
                prompt,
                schema,
                64,
                0,
                lambda _: None,
                self.cancels[op].is_set,
                seconds=max(0.001, min(BOUNDS["self_test_seconds"], whole_deadline - time.monotonic())),
            )
            if answer != {"nonce": nonce} or self.cancels[op].is_set():
                raise ModelError("runtime_self_test_failed")
            with self.lock:
                self._worker_current(op)
                self._state(
                    op,
                    "ready",
                    "bounded_response_validated",
                    {
                        "tuple": self._tuple(entry),
                        "self_test": "CONTROLLED_PROCESS_PASS" if self.synthetic else "EXACT_MODEL_PASS",
                        "entry": entry,
                        "probe": {
                            "nonce_source": "schema_only_not_in_prompt",
                            "chat_template": chat_proof,
                            "input_tokens": len(tokens),
                            "max_output_tokens": 64,
                            "attempts": 1,
                            "completion_stop": getattr(adapter, "last_stop", None),
                            "runtime_stats": getattr(adapter, "last_stats", {}),
                            "raw_response_digest": digest(getattr(adapter, "last_raw", "")),
                        },
                    },
                )
        if self._get(op)["body"]["kind"] == "load":
            observer_context = copy_context()
            Thread(target=lambda: observer_context.run(self._watch, op), name="runtime07-observer", daemon=True).start()

    def _owns_listener(self, port: int) -> bool:
        if self.child is None or self.witness is None:
            return False
        from .dispatch_process import alive, linux_loopback_listener

        if not alive(self.witness):
            return False
        if platform.system() == "Linux":
            return linux_loopback_listener(self.child.pid, port) and alive(self.witness)
        try:
            proof = subprocess.run(
                [
                    "/usr/sbin/lsof",
                    "-nP",
                    "-a",
                    "-p",
                    str(self.child.pid),
                    "-iTCP:" + str(port),
                    "-sTCP:LISTEN",
                    "-Fpn",
                ],
                capture_output=True,
                timeout=2,
                env={**os.environ, "LC_ALL": "C"},
            )
            lines = proof.stdout.decode().splitlines()
            return (
                proof.returncode == 0
                and ("p" + str(self.child.pid)) in lines
                and ("n127.0.0.1:" + str(port)) in lines
                and alive(self.witness)
            )
        except (OSError, UnicodeError, subprocess.TimeoutExpired):
            return False

    @addressed
    def _watch(self, op: str) -> None:
        try:
            until = time.monotonic() + 300
            while self.resident == op and not self.closing:
                time.sleep(0.25)
                if self.resident != op:
                    return
                life = self.host.lifecycle()
                dead = self.server_thread is None or not self.server_thread.is_alive()
                if dead or not life["execution_enabled"] or time.monotonic() > until:
                    with self.lock:
                        if self.resident != op:
                            return
                        for request_id in list(self.cancels):
                            r = self._get(request_id)
                            if (
                                r["body"]["kind"] == "inference"
                                and r["body"]["generation"] == self._get(op)["generation"]
                                and r["state"] in {"accepted", "waiting_resources", "generating"}
                            ):
                                self.cancel(request_id)
                        if self.resident == op:
                            self.cancel(op)
                    return
        except BaseException as exc:
            self._fail(op, exc)

    def _start_server(self, op: str, entry: dict[str, Any], key: str) -> GenerationTransport:
        self.host.require_boundary("inference._start_server")
        provider = provider_for(entry)
        provider.prepare(entry)
        self.child = None
        self.witness = None
        self.server_thread = None
        self._worker_current(op)
        directory = self.store.home / "runtime07" / op
        directory.mkdir(parents=True, mode=0o700, exist_ok=False)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if self.driver:
            command = self.driver.command(port, op, directory)
        else:
            t = entry["technical"]
            settings = t["settings"]
            runtime = next(f for f in t["files"] if "runtime_binary" in f["roles"])
            weights = [f for f in t["files"] if "weights" in f["roles"]]
            if len(weights) != 1:
                raise ModelError("runtime_shards_unsupported")
            executable = directory / "llama-server"
            for artifact in t["files"]:
                if artifact["sha256"] in t["runtime"]["dependency_sha256"]:
                    self.materialization.copy(op, artifact, directory / artifact["name"])
            self.materialization.copy(op, runtime, executable)
            executable.chmod(0o700)
            command = [
                str(executable),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--alias",
                op,
                "--model",
                str(self.models.files.root / "bytes" / weights[0]["sha256"]),
                "--ctx-size",
                str(settings["context_tokens"]),
                "--batch-size",
                str(settings["batch_tokens"]),
                "--parallel",
                "1",
                "--cache-ram",
                "0",
                "--no-cache-idle-slots",
                "--slot-save-path",
                str(directory / "tmp"),  # Private, accounted per-load dir; erase only, no save/restore.
            ]
            from .launch_options import command_arguments

            command += command_arguments(entry["launch_options"])
        with self.store.transaction() as c:
            private_slot11 = c.execute(
                "SELECT trial_digest FROM runtime11_slots WHERE operation_id=?", (op,)
            ).fetchone()
        if self.driver is None and private_slot11 is not None and private_slot11[0] is not None:
            command.append("--slots")
        spawned = Event()
        self.child = None
        self.witness = None
        self.server_error = None

        @contextmanager
        def start() -> Any:
            with self.host.start_fence(key) as bind:

                def on_spawn(child: subprocess.Popen[str]) -> None:
                    self.child = child
                    until = time.monotonic() + 1
                    while True:
                        try:
                            witness = identity(child.pid, op)
                            break
                        except Exception:
                            if time.monotonic() >= until or child.poll() is not None:
                                raise
                            time.sleep(0.01)
                    self.witness = witness
                    bind(witness)
                    spawned.set()

                yield on_spawn

        def serve() -> None:
            try:
                run_process_tree(
                    command,
                    cwd=directory,
                    env=child_environment(directory / "tmp"),
                    stdout_target=subprocess.DEVNULL,
                    stderr_target=subprocess.DEVNULL,
                    start_context=start,
                )
            except BaseException as exc:
                self.server_error = exc
            finally:
                spawned.set()

        serve_context = copy_context()
        self.server_thread = Thread(target=lambda: serve_context.run(serve), name="supervised07", daemon=True)
        self.server_thread.start()
        if not spawned.wait(5) or self.witness is None or self.server_error is not None:
            raise ModelError("runtime_start_unknown")
        return provider.transport(port)

    @addressed
    def _stop(self, op: str) -> bool:
        from .restore15 import archived

        if archived(self.store.home, "runtime", op):
            return False
        r = self._get(op)
        if self.resident == op:
            try:
                if self.witness is None and self.server_thread is not None:
                    if r["lease"]:
                        self.host.release(r["lease"])
                    return False
                if self.witness is not None and not terminate_owned(self.witness):
                    if r["lease"]:
                        self.host.release(r["lease"])
                    return False
                if self.server_thread:
                    self.server_thread.join(remaining_shutdown(3))
                    if self.server_thread.is_alive():
                        if r["lease"]:
                            self.host.release(r["lease"])
                        return False
            except Exception:
                if r["lease"]:
                    self.host.release(r["lease"])
                return False
        if op in self.materialization.records:
            self.materialization.records[op]["process_end"] = (
                "owned_tree_ended"
                if self.witness is not None and self.resident == op
                else "not_started_or_previously_ended"
            )
        if not self.materialization.cleanup(op):
            return False
        if r["lease"]:
            lease = self.host.lookup(r["lease"])
            if not (lease and lease["state"] in {"released", "cancelled", "expired"}) and not self.host.release(
                r["lease"]
            ):
                return False
        if self.resident == op:
            self.resident = None
            self.adapter = None
        self._clear_slot(op)
        return True

    def unload(self, op: str, expected_generation: int) -> dict[str, Any]:
        integer(expected_generation, minimum=1)
        body = {"kind": "unload", "expected_generation": expected_generation}
        with self.lock:
            with self.store.transaction() as conn:
                row = conn.execute(
                    "SELECT operation_id,generation FROM runtime11_slots WHERE generation=?", (expected_generation,)
                ).fetchone()
                slot = dict(row) if row else dict(conn.execute("SELECT * FROM runtime07_slot").fetchone())
                active = conn.execute(
                    "SELECT 1 FROM runtime07_operations WHERE state IN('accepted','waiting_resources','generating','cancelling','unknown') AND json_extract(body,'$.kind')='inference' AND json_extract(body,'$.generation')=?",
                    (expected_generation,),
                ).fetchone()
            # Resolve replays before current generation/state guards.
            try:
                old = self._get(op)
            except ModelError:
                old = None
            if old:
                self._accept(op, body)
                return self.operation(op)
            if slot["generation"] != expected_generation:
                raise ModelError("runtime_generation_changed")
            if active or slot["operation_id"] and self._get(slot["operation_id"])["state"] != "ready":
                raise ModelError("runtime_busy")
            if self._accept(op, body):
                if slot["operation_id"]:
                    # Bind before the first physical effect; interrupted cleanup
                    # can then finish this same command without another unload.
                    self._state(op, "cancelling", "unload_requested", {"resident_operation": slot["operation_id"]})
                    if not self._stop(slot["operation_id"]):
                        self._state(slot["operation_id"], "unknown", self._end_reason(slot["operation_id"]))
                        self._state(
                            op,
                            "unknown",
                            self._end_reason(slot["operation_id"]),
                            {"resident_operation": slot["operation_id"]},
                        )
                        return self.operation(op)
                    self._state(slot["operation_id"], "completed", "unloaded_positive_end")
                self._state(op, "completed", "unloaded_positive_end")
        return self.operation(op)

    def infer(
        self,
        op: str,
        generation: int,
        prompt: str,
        schema: Any,
        max_tokens: int,
        *,
        thinking: bool = False,
        native_tools: bool = False,
        context09: dict[str, Any] | None = None,
        requests09: list[dict[str, Any]] | None = None,
        context_arm: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.host.require_boundary("inference.infer")
        integer(generation, minimum=1)
        integer(max_tokens, minimum=1, maximum=512)
        if not isinstance(prompt, str) or not 0 < len(prompt.encode()) <= 4096:
            raise ModelError("runtime_input_limit")
        output_schema(schema)
        if thinking is not False or native_tools is not False:
            raise ModelError("runtime_capability_unsupported")
        body = {
            "kind": "inference",
            "generation": generation,
            "prompt": prompt,
            "schema": schema,
            "max_tokens": max_tokens,
        }
        if requests09 is not None:
            if (
                not isinstance(requests09, list)
                or not 1 <= len(requests09) <= 4
                or sum(r.get("max_tokens", 9999) for r in requests09) > 512
            ):
                raise ModelError("runtime_sequence_bound")
            body["requests09"] = requests09
        if context_arm is not None:
            from . import context_arm as arm_protocol

            arm_protocol.authorize(self.host, self.store, op, context_arm)
            p = arm_protocol.context_plan(self.store, context_arm)
            if requests09 != [arm_protocol.runtime_row(p, context_arm)] or context09 is not None:
                raise ModelError("context_arm_scope_mismatch")
            if (prompt, schema, max_tokens) != ("ContextPlan09", context_arm["schema"], context_arm["max_tokens"]):
                raise ModelError("context_arm_scope_mismatch")
            body["context_arm"] = context_arm
        if context09 is not None:
            from .context_policy import closed

            closed(context09, {"messages", "plan_digest", "cache_namespace", "resource_profile", "policy_ref"})
            from spl.daemon.resource_modes import matches

            matches(self.host, context09["resource_profile"])
            body["context09"] = context09
        with self.lock:
            try:
                old = self._get(op)
            except ModelError:
                old = None
            if old:
                self._accept(op, body)
                return self.operation(op)
            resident = self.resident_for11(generation)
            if resident is None:
                with self.store.transaction() as conn:
                    current_generation = conn.execute("SELECT generation FROM runtime07_slot").fetchone()[0]
                if generation != current_generation:
                    raise ModelError("runtime_generation_changed")
                raise ModelError("runtime_not_ready")
            loaded = self._get(resident)
            owner = self._owners11.get(resident)
            if (
                loaded["generation"] != generation
                or loaded["state"] != "ready"
                or owner is None
                or owner.adapter is None
            ):
                raise ModelError("runtime_generation_changed")
            required = ("tokenize", "structured_output", "streaming", "cancellation")
            contexts = [r.get("context09") for r in requests09] if requests09 is not None else [context09]
            if any(contexts):
                required += ("chat_template",)
            if any(c and c.get("cache_namespace") for c in contexts):
                required += ("prefix_cache",)
            provider_for(loaded["result"]["entry"]).prepare(loaded["result"]["entry"], required)
            self._check_trial11(loaded, op)
            from spl.daemon.parallel_profiles11 import selected

            with self.host.transaction() as hc:
                ordinary = selected(self.host, hc)
            if ordinary is not None and max_tokens > ordinary["limits"]["max_output_tokens"]:
                raise ModelError("parallel_output_cap")
            with self.store.transaction() as conn:
                if (
                    conn.execute(
                        "SELECT count(*) FROM runtime07_operations WHERE state IN('accepted','waiting_resources','generating','cancelling') AND json_extract(body,'$.kind')='inference'"
                    ).fetchone()[0]
                    >= 16
                ):
                    raise ModelError("runtime_queue_full")
            if self._accept(op, body):
                self._launch(op, lambda: self._infer(op, loaded))
        return self.operation(op)

    def infer_arm(self, op: str, generation: int, request: dict[str, Any]) -> dict[str, Any]:
        """One explicit bounded-context-arm-v1 request, one original funded Task."""
        from . import context_arm

        context_arm.request(request)
        job = dict(kind=context_arm.KIND, request=request)
        accounting = getattr(self, "context_accounting", None)
        if accounting is None:
            raise ModelError("context_accounting_unavailable")
        try:
            old = self._get(op)
        except ModelError:
            old = None
        accepted = context_arm.standalone_budget(self.store, op, request)
        linked = accepted is not None
        try:
            context_arm.authorize(self.host, self.store, op, request)
            p = context_arm.context_plan(self.store, request)
            if old is None:
                resident = self.resident_for11(generation)
                if resident is None:
                    raise ModelError("runtime_not_ready")
                loaded = self._get(resident)
                if loaded["generation"] != generation or loaded["state"] != "ready":
                    raise ModelError("runtime_generation_changed")
                context = loaded["result"]["entry"]["technical"]["settings"]["context_tokens"]
                if linked and (accepted["tokens"] != context or accepted["active_ms"] != 120000):
                    raise ModelError("context_arm_budget_changed")
                if not linked:
                    accounting.begin(op, job, tokens=context, active_ms=120000, plan=p)
                    linked = True
            return self.infer(
                op,
                generation,
                "ContextPlan09",
                request["schema"],
                request["max_tokens"],
                requests09=[context_arm.runtime_row(p, request)],
                context_arm=request,
            )
        except BaseException as exc:
            # Only this exact accepted standalone budget can be retired here.
            # A changed request, accepted runtime row or unknown owner never
            # becomes a safe retry or a zero-cost synthetic completion.
            if old is None and linked:
                with self.store.transaction() as c:
                    exists = c.execute("SELECT 1 FROM runtime07_operations WHERE id=?", (op,)).fetchone()
                    if not exists:
                        accounting.settle(
                            c,
                            op,
                            "failed",
                            str(getattr(exc, "code", type(exc).__name__)),
                            dict(primary=fact(exc, "arm_acceptance"), physical_end="no_request_started"),
                        )
            raise

    def infer_sequence(self, op: str, generation: int, requests: list[dict[str, Any]]) -> dict[str, Any]:
        if not isinstance(requests, list) or not 1 <= len(requests) <= 4:
            raise ModelError("runtime_sequence_bound")
        rows = []
        for r in requests:
            if not isinstance(r, dict) or set(r) != {"plan_digest", "schema", "max_tokens"}:
                raise ModelError("runtime_sequence_invalid")
            output_schema(r["schema"])
            integer(r["max_tokens"], minimum=1, maximum=128)
            with self.store.transaction() as c:
                row = c.execute("SELECT body FROM context09_plans WHERE digest=?", (r["plan_digest"],)).fetchone()
            if not row:
                raise ModelError("context_plan_changed")
            p = decode(row[0])
            if (
                p.get("profile") not in ("core09-v1", "core09-v2")
                or p.get("execution_state") == "planned"
                or p["project_id"] != self.store.project_id
                or p["owner_id"] != self.store.owner_id
            ):
                raise ModelError("context_plan_changed")
            cp = dict(
                messages=p["messages"],
                plan_digest=p["digest"],
                cache_namespace=p["cache_namespace"] if p["methods"]["cache"] == "on" else None,
                resource_profile=p["resource_profile"],
                policy_ref=p["policy_ref"],
            )
            rows.append(dict(prompt="ContextPlan09", schema=r["schema"], max_tokens=r["max_tokens"], context09=cp))
        # A sequence is one bounded action on the same whole-Task ledger, not
        # uncharged helper work or a second request allocator.
        try:
            old = self._get(op)
        except ModelError:
            old = None
        if old is None:
            resident = self.resident_for11(generation)
            if (
                resident is None
                or self._get(resident)["generation"] != generation
                or self._get(resident)["state"] != "ready"
            ):
                raise ModelError("runtime_not_ready")
            accounting = getattr(self, "context_accounting", None)
            if accounting is None:
                raise ModelError("context_accounting_unavailable")
            request = dict(kind="bounded_model_sequence", requests=requests)
            if not accounting.linked(op, request):
                context_limit = self._get(resident)["result"]["entry"]["technical"]["settings"]["context_tokens"]
                accounting.begin(op, request, tokens=context_limit * len(rows), active_ms=120000, plan=p)
        try:
            return self.infer(
                op, generation, "ContextPlan09", rows[0]["schema"], rows[0]["max_tokens"], requests09=rows
            )
        except BaseException as exc:
            if old is None:
                with self.store.transaction() as c:
                    accounting.settle(
                        c,
                        op,
                        "failed",
                        str(getattr(exc, "code", type(exc).__name__)),
                        dict(primary=fact(exc, "sequence_acceptance"), physical_end="no_request_started"),
                    )
            raise

    def _resource_measurement(self, loaded: dict[str, Any]) -> dict[str, Any]:
        # Native monitoring has no qualified exact peak meter. Never relabel a
        # ps/sample maximum as the peak. Canonical wiring also accepts a future
        # qualified supervisor fact; controlled tests supply it only in test homes.
        return dict(
            schema_version=1,
            state="unknown",
            metric="peak_resident_bytes",
            value=None,
            source="qualified_native_peak_meter_unavailable",
            authority_id=self.host.authority_id,
            load_operation_id=loaded["id"],
            generation=loaded["generation"],
            process_digest=digest(self.witness),
            retained_runtime_copy_bytes=self.materialization.records.get(loaded["id"], {}).get("retained_bytes"),
        )

    def _request_binding11(self, op):
        with self.store.transaction() as conn:
            row = conn.execute("SELECT result FROM runtime07_operations WHERE id=?", (op,)).fetchone()
            result = decode(row[0]) if row[0] else {}
            result["request_owner11"] = dict(version=1, phase="binding")
            conn.execute("UPDATE runtime07_operations SET result=? WHERE id=?", (encode(result), op))

    def _infer(self, op: str, loaded: dict[str, Any]) -> None:
        row = self._get(op)
        binding = _RequestTransportBinding11(
            op,
            row["digest"],
            row["generation"],
            loaded["id"],
            self.scope + ":request:" + op,
            current_thread(),
            self.adapter,
        )
        with self.lock:
            if op in self._request_transport_bindings11:
                raise ModelError("runtime_generation_changed")
            self._request_transport_bindings11[op] = binding
        positive = False
        unknown = False
        try:
            self._infer_request11(op, loaded)
            positive = True
        except BaseException as exc:
            # GenerationTransport methods finish every independent close before
            # returning/raising; ambiguous cleanup explicitly marks the error.
            unknown = bool(getattr(exc, "physical_io_end_unknown", False))
            positive = not unknown
            raise
        finally:
            # Publish before _launch can attempt a fallible receipt commit in
            # _fail. Worker exit or absence of a durable unknown flag alone is
            # insufficient. This exact transport/binding outcome is sticky.
            with self.lock:
                positive = (
                    positive and binding.transport is not None and self.request_adapters.get(op) is binding.transport
                )
                prior = self._request_transport_ends11.get(op)
                # Missing binding proof is conservative, but does not claim an
                # independent cleanup failure when no transport was entered.
                if (positive or unknown) and (prior is None or prior.positive):
                    self._request_transport_ends11[op] = _RequestTransportEnd11(binding, positive)

    def _infer_request11(self, op: str, loaded: dict[str, Any]) -> None:
        r = self._get(op)
        b = r["body"]
        adapter = self.adapter
        if adapter is None:
            raise ModelError("runtime_not_ready")
        self.request_adapters[op] = adapter
        settings = loaded["result"]["entry"]["technical"]["settings"]
        # A separate request admission uses the SAME Host authority. Conservative
        # extra process/CPU slots are charged; no double physical RSS accounting.
        demand = {
            "schema_version": 1,
            "resource_class": "request_scratch",
            "resident_bytes": 0,
            "scratch_bytes": 16 << 20,
            "loading_bytes": 0,
            "tool_bytes": 0,
            "vram_bytes": 0,
            "disk_bytes": 0,
            "cpu_millicores": 1,
            "processes": 1,
            "required_enforcement": "admission_monitoring",
        }
        with self.lock:
            if self.cancels[op].is_set():
                raise ModelError("inference_cancelled")
            key = self.scope + ":request:" + op
            with self.store.transaction() as conn:
                conn.execute("UPDATE runtime07_operations SET lease=? WHERE id=?", (key, op))
        lease = self._await_lease11(
            op,
            key,
            demand,
            {"kind": "inference07", "resident": loaded["id"], "operation_id": op, "generation": loaded["generation"]},
            loaded["result"]["entry"],
        )
        with self.lock:
            if self.cancels[op].is_set():
                self.host.cancel_wait(key)
                raise ModelError("inference_cancelled")
            if self.resident != loaded["id"] or self._get(loaded["id"])["state"] != "ready":
                self.host.cancel_wait(key)
                raise ModelError("runtime_generation_changed")
            if self.witness is None:
                raise ModelError("runtime_not_ready")
            if hasattr(adapter, "last_stop"):
                adapter.last_stop = None
            self._request_binding11(op)
            self.host.attach_ready(key, self.witness)
        sequence = b.get("requests09") or [b]
        parts = []
        total_input_tokens = 0

        def current_context09(request):
            cp = request.get("context09")
            if cp is None:
                return
            # The actual sequence step can have different sources from its
            # accounting parent. Use the canonical current permission/pin
            # fence, including folder identity, restore and retention checks.
            from .context_guard import check

            with self.store.transaction() as conn:
                check(
                    self.store,
                    self.host,
                    conn,
                    dict(
                        context_plan_digest=cp["plan_digest"],
                        policy_ref=cp["policy_ref"],
                        resource_profile=cp["resource_profile"],
                        model_pin=None,
                    ),
                )
                row = conn.execute("SELECT body FROM context09_plans WHERE digest=?", (cp["plan_digest"],)).fetchone()
                plan = decode(row[0])
            if plan.get("execution_state") == "planned":
                raise ModelError("context_plan_not_materialized")
            if plan["messages"] != cp["messages"] or (
                cp["cache_namespace"] is not None
                and (plan["methods"]["cache"] != "on" or plan["cache_namespace"] != cp["cache_namespace"])
            ):
                raise ModelError("context_plan_changed")
            if plan.get("model_tuple") is not None and plan["model_tuple"] != self._tuple(loaded["result"]["entry"]):
                raise ModelError("runtime_generation_changed")

        def cancelled09():
            # Pause/stop drain the admitted current step. The next step still
            # needs its admission fence; cancellation/revoke remain immediate.
            from spl.daemon.resource_modes import matches

            if b.get("_resource_profile09") is not None:
                matches(self.host, b["_resource_profile09"])
            accounting = getattr(self, "context_accounting", None)
            return self.cancels[op].is_set() or (accounting is not None and accounting.check(op))

        self._state(op, "generating", "request_lease_active")
        whole_deadline = time.monotonic() + BOUNDS["operation_seconds"]
        for index, request in enumerate(sequence):
            started = time.monotonic()
            arm = b.get("context_arm")
            step_deadline = None
            if arm is not None:
                from . import context_arm

                context_arm.authorize(self.host, self.store, op, arm)
                step_deadline = min(
                    whole_deadline, started + arm["step_seconds"], started + arm["payload_deadline"] - time.time()
                )
                if time.monotonic() >= step_deadline:
                    raise ModelError("context_arm_deadline_expired")
            if hasattr(adapter, "begin_step"):
                if arm is None:
                    adapter.begin_step(
                        index, seconds=max(0.001, min(30, whole_deadline - started)), cancelled=cancelled09
                    )
                else:
                    adapter.begin_step(
                        index, seconds=step_deadline - time.monotonic(), deadline=step_deadline, cancelled=cancelled09
                    )
            if self.cancels[op].is_set():
                raise ModelError("inference_cancelled")
            accounting = getattr(self, "context_accounting", None)
            if accounting is not None and accounting.check(op):
                raise ModelError("inference_cancelled")
            self.host.require_boundary("inference.context09_step")
            from spl.daemon.qualification11 import current, canonical_member11

            current_trial = current(self.host)

            def before_start11():
                if current_trial is not None:
                    canonical_required = (
                        request.get("context09") is not None
                        if current_trial.get("scope") == "SELECTED_EXACT_PAIR11"
                        else op not in current_trial["operations"]
                    )
                    if canonical_required and not canonical_member11(
                        self.store, loaded["result"]["entry"], op, current_trial
                    ):
                        raise ModelError("exact_trial_operation_unavailable")
                if accounting is not None and accounting.check(op):
                    raise ModelError("inference_cancelled")
                current_context09(request)

            with self.host.start_fence(key, continuation=index > 0, before_start=before_start11) as bind_start:
                bind_start(self.witness)
            prompt = request["prompt"]
            cp = request.get("context09")
            if cp is not None:
                prompt = adapter.apply_template(cp["messages"])
            input_tokens = len(adapter.tokenize(prompt))
            if input_tokens + request["max_tokens"] > settings["context_tokens"]:
                raise ModelError("runtime_context_limit")
            observed = []

            def emit11(chunk):
                now = time.monotonic()
                observed.append(now)
                self._event(
                    op,
                    {
                        "chunk": chunk,
                        "unvalidated": True,
                        "sequence_index": index,
                        "observed_mono": now,
                        "resident_operation_id": loaded["id"],
                        "generation": loaded["generation"],
                    },
                )

            from spl.daemon.qualification11 import completion

            current_context09(request)  # Recheck after template/tokenization work, before cache/POST.
            if arm is not None:
                context_arm.authorize(self.host, self.store, op, arm)
                if time.monotonic() >= step_deadline:
                    raise ModelError("context_arm_deadline_expired")
                if cancelled09():
                    raise ModelError("inference_cancelled")
            completion(self.host, op, ordinal=index, max_tokens=request["max_tokens"], store=self.store)
            generate_options = {"cache_namespace": cp["cache_namespace"]} if cp and cp["cache_namespace"] else {}
            if arm is not None:
                remaining = step_deadline - time.monotonic()
                if remaining <= 0:
                    raise ModelError("context_arm_deadline_expired")
                generate_options["seconds"] = remaining
            value = adapter.generate(
                prompt,
                request["schema"],
                request["max_tokens"],
                settings["temperature"],
                emit11,
                cancelled09,
                **generate_options,
            )
            total_input_tokens += input_tokens
            parts.append(
                dict(
                    value=value,
                    token_observation11=dict(
                        first_mono=observed[0] if observed else None,
                        last_mono=observed[-1] if observed else None,
                        chunks=len(observed),
                        resident=loaded["id"],
                        generation=loaded["generation"],
                        witness_digest=digest(self.witness),
                    ),
                    input_tokens=input_tokens,
                    serialized_prompt_digest=digest(prompt),
                    raw_response=getattr(adapter, "last_raw", ""),
                    stats=getattr(adapter, "last_stats", {}),
                    completion_stop=getattr(adapter, "last_stop", None),
                    template="exact_runtime_apply_template" if cp else "legacy_raw",
                    cache_namespace=cp["cache_namespace"] if cp else None,
                    cache_erase=getattr(adapter, "last_cache_erase", None),
                    resource_measurement=self._resource_measurement(loaded),
                    diagnostic=getattr(adapter, "last_diagnostic", {}),
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                )
            )
            self._state(
                op,
                "generating",
                "bounded_step_completed",
                dict(
                    context09=dict(
                        input_tokens=total_input_tokens,
                        sequence=parts,
                        physical_end="pending",
                        next_sequence_index=index + 1,
                    )
                ),
            )
        with self.lock:
            if (
                self.cancels[op].is_set()
                or self.resident != loaded["id"]
                or self._get(loaded["id"])["state"] != "ready"
            ):
                raise ModelError("runtime_generation_changed")
            retained = self._check_trial11(loaded, op)
            request_end = None
            if retained:
                # generate() returned only after final schema validation and
                # every independent transport handle closed. EOF alone is not
                # enough: observe this exact server's one slot idle afterwards.
                if not self._owns_listener(adapter.port):
                    raise ModelError("runtime_request_end_unknown")
                slots = adapter.json("/slots")
                if (
                    not isinstance(slots, list)
                    or len(slots) != 1
                    or type(slots[0].get("id")) is not int
                    or slots[0]["id"] != 0
                    or slots[0].get("is_processing") is not False
                    or not self._owns_listener(adapter.port)
                ):
                    raise ModelError("runtime_request_end_unknown")
                from spl.daemon.host_inference11 import complete

                proof = dict(
                    kind="exact_idle_slot_after_validated_completion11",
                    load_operation_id=loaded["id"],
                    generation=loaded["generation"],
                    request_operation_id=op,
                    transport_closed=True,
                    completion_validated=True,
                    slot=slots[0],
                    witness_digest=digest(self.witness),
                )
                request_end = complete(self.host, key, loaded["lease"], self.witness, proof)
            else:
                if not self._stop(loaded["id"]):
                    self._state(loaded["id"], "unknown", "process_end_unknown")
                    raise ModelError("runtime_stop_unknown")
                self._state(loaded["id"], "completed", "request_unloaded_positive_end")
                if not self.host.release(key):
                    raise ModelError("runtime_stop_unknown")
            self._state(
                op,
                "completed",
                "independent_schema_validated_request_ended_resident_retained"
                if retained
                else "independent_schema_validated_and_tree_ended",
                {
                    "value": value,
                    "validation": "closed-json-v1",
                    "physical_end": "owned_request_ended" if retained else "owned_tree_ended",
                    "request_end11": request_end,
                    "completion_stop": getattr(adapter, "last_stop", None),
                    "context09": {
                        "input_tokens": total_input_tokens,
                        "sequence": parts,
                        "serialized_prompt_digest": digest(prompt),
                        "raw_response_digest": digest(getattr(adapter, "last_raw", "")),
                        "stats": getattr(adapter, "last_stats", {}),
                        **context_summary(parts),
                        "resource_profile": self.host.execution_profile(),
                    },
                },
            )

    def _cancel_witnessed_orphan(self, r: dict[str, Any]) -> bool:
        """Trusted recovery: persisted Host scope + exact OS witness, never PID alone."""
        try:
            lease = self.host.lookup(r["lease"])
            if not self.materialization.io_ended(r["id"]):
                return False
            if not lease or lease["scope"] != self.scope:
                return False
            if lease["state"] in {"released", "cancelled", "expired"}:
                return self.materialization.cleanup(r["id"])
            if lease["no_start_proven"] and not lease["process"] and not lease["prep"] and lease["uncertainty"] is None:
                return self._stop(r["id"])
            if lease["uncertainty"] is not None or not lease["process"]:
                return False
            witness = decode(lease["process"])
            expected = r["id"]
            parent = None
            if r["body"]["kind"] == "inference":
                consumer = decode(lease["consumer"])
                parent = consumer.get("resident")
                original = self._get(parent)
                if (
                    original["body"]["kind"] not in {"load", "preparation"}
                    or original["generation"] != r["body"]["generation"]
                ):
                    return False
                expected = parent
            if process_argv(witness) is None or witness["nonce"] != expected:
                return False
            if not terminate_owned(witness):
                return False
            # A new authority epoch cannot release an old lease directly;
            # existing Host reconciliation verifies positive physical end.
            self.host.reconcile()
            ended = self.host.lookup(r["lease"])
            if not ended or ended["state"] != "released":
                return False
            if not self.materialization.cleanup(parent or r["id"]):
                return False
            if parent:
                self._state(parent, "completed", "recovered_owned_tree_ended")
                self._clear_slot(parent)
            return True
        except Exception:
            return False

    @addressed
    def cancel(self, op: str) -> dict[str, Any]:
        from .restore15 import require_new

        require_new(self.store.home, "runtime", op)
        with self.lock:
            r = self._get(op)
            if r["state"] in TERMINAL:
                return self.operation(op)
            event = self.cancels.get(op)
            if event:
                event.set()
            if (r["result"] or {}).get("host_end", {}).get("state") == "unknown":
                # User intent cannot stand in for an unavailable Host/end proof.
                # The supported reconcile path retains the original diagnostics.
                return self.operation(op)
            if (r["result"] or {}).get("transport_end", {}).get("state") == "unknown" or self._transport_unknown11(op):
                return self.operation(op)
            if r["body"]["kind"] == "inference":
                try:
                    lease = self.host.lookup(r["lease"]) if r["lease"] else None
                    marker = (r["result"] or {}).get("request_owner11", {}).get("phase") == "not_started"
                    host_no_start = bool(
                        lease
                        and lease["scope"] == self.scope
                        and lease["no_start_proven"]
                        and not lease["process"]
                        and not lease["prep"]
                        and lease["uncertainty"] is None
                    )
                    if (marker and lease is None) or host_no_start:
                        if r["lease"]:
                            self.host.cancel_wait(r["lease"])
                        worker = self.workers.get(op)
                        self._state(
                            op,
                            "cancelling" if worker and worker.is_alive() else "cancelled",
                            "queued_request_cancel_pending"
                            if worker and worker.is_alive()
                            else "cancel_no_request_started",
                        )
                        return self.operation(op)
                    if lease is None or lease["scope"] != self.scope:
                        self._state(
                            op,
                            "unknown",
                            "runtime_request_ownership_unknown",
                            {
                                **(r["result"] or {}),
                                "host_end": dict(
                                    state="unknown",
                                    reason="request_ownership_missing",
                                    requires="canonical_request_ownership_and_positive_end_proof",
                                ),
                            },
                        )
                        return self.operation(op)
                    resident = decode(lease["consumer"]).get("resident")
                    if self.resident and resident != self.resident:
                        # Historical generation equality alone cannot authorize
                        # stopping the present server owned by another request.
                        self._state(
                            op,
                            "unknown",
                            "runtime_request_ownership_unknown",
                            {
                                **(r["result"] or {}),
                                "host_end": dict(state="unknown", reason="request_resident_owner_mismatch"),
                            },
                        )
                        return self.operation(op)
                except BaseException as error:
                    self._fail(op, error)
                    return self.operation(op)
            if r["body"]["kind"] == "preparation" and self.resident != op:
                try:
                    files = self.models.operation(op)
                except ModelError as exc:
                    if exc.code != "operation_missing":
                        # The06 lookup code is receipt_pending for absent IDs.
                        files = None
                    else:
                        files = None
                if files and files["state"] not in {"completed", "failed", "cancelled", "rejected"}:
                    stopped = self.models.command(op, new_id(), "cancel", files["revision"])
                    if stopped["state"] != "cancelled":
                        self._state(op, "cancelling", "file_io_end_pending")
                        return self.operation(op)
            target = self.resident
            if target and target != op:
                generation = self._get(target)["generation"]
                expected = (
                    r["body"].get("generation")
                    if r["body"]["kind"] == "inference"
                    else r["body"].get("expected_generation")
                )
                if expected != generation:
                    target = None
            if target:
                known = self._stop(target)
            elif r["lease"]:
                known = self._cancel_witnessed_orphan(r)
            else:
                known = r["body"]["kind"] != "unload" or r["state"] != "unknown"
            if known and r["lease"]:
                lease = self.host.lookup(r["lease"])
                known = bool(lease and lease["state"] in {"released", "cancelled", "expired"}) or self.host.release(
                    r["lease"]
                )
            worker = self.workers.get(op)
            awaiting_transport = bool(
                known and r["body"]["kind"] == "inference" and worker is not None and worker.is_alive()
            )
            self._state(
                op,
                "cancelling" if awaiting_transport else "cancelled" if known else "unknown",
                "cancel_server_ended_waiting_transport"
                if awaiting_transport
                else "cancel_positive_end"
                if known
                else self._end_reason(target or op),
            )
            if target and target != op:
                self._state(
                    target,
                    "completed" if known else "unknown",
                    "cancel_unloaded" if known else self._end_reason(target),
                )
            if known:
                self._clear_slot(op)
        return self.operation(op)

    def prepare(self, op: str, plan_id: str, hashed: str, *, close_unaccepted: bool = False) -> dict[str, Any]:
        self.host.require_boundary("inference.prepare")
        validate("personal_id", plan_id)
        body = {"kind": "preparation", "plan_id": plan_id, "digest": hashed}
        with self.lock:
            try:
                old = self._get(op)
            except ModelError:
                old = None
            if old:
                self._accept(op, {**body, "return_context": old["body"].get("return_context")})
                return self.operation(op)
            with self.store.transaction() as conn:
                row = conn.execute("SELECT body,digest FROM runtime07_plans WHERE id=?", (plan_id,)).fetchone()
            if row is None or row[1] != hashed:
                raise ModelError("plan_changed")
            plan = decode(row[0])
            if close_unaccepted:
                if self._accept(op, {**body, "return_context": plan["return_context"]}):
                    self._state(op, "unavailable", "registration_refused")
                return self.operation(op)
            # Older immutable v1 previews omitted runtime staging. They remain
            # readable/closeable, but cannot authorize a newly enlarged footprint.
            if "runtime_storage" not in plan or "peak_extra_disk_bytes" not in plan:
                raise ModelError("plan_changed")
            if plan["blocked_reason"]:
                raise ModelError(plan["blocked_reason"])
            if plan["return_context"] is not None:
                self.models._return_context(plan["return_context"])
            if plan["policy_revision"] != self.host.policy()["revision"] or plan["tuple"] != self._tuple(
                plan["download"]["entry"]
            ):
                raise ModelError("plan_changed")
            if self._accept(op, {**body, "return_context": plan["return_context"]}, slot=True):
                self._launch(op, lambda: self._prepare(op, plan))
        return self.operation(op)

    def _prepare(self, op: str, plan: dict[str, Any]) -> None:
        deadline = time.monotonic() + 120
        d = plan["download"]
        download_id = op  # distinct table
        # Same stable correlation, no repeated file intent.
        with self.lock:
            if self.cancels[op].is_set():
                raise ModelError("preparation_cancelled")
            receipt = self.models.accept(download_id, d["id"], d["digest"])
        while receipt["state"] != "completed":
            if self.cancels[op].is_set() or time.monotonic() > deadline:
                stopped = self.models.command(download_id, new_id(), "cancel", receipt["revision"])
                if stopped["state"] != "cancelled":
                    self._state(op, "unknown", "file_io_end_pending")
                    return
                raise ModelError("preparation_cancelled")
            if receipt["state"] in {"failed", "cancelled", "rejected", "paused"}:
                raise ModelError("preparation_files_" + receipt["state"])
            if self._get(op)["state"] != "preparing_files":
                self._state(op, "preparing_files", "existing_download_operation")
            time.sleep(0.1)
            receipt = self.models.operation(download_id)
        if self.cancels[op].is_set() or time.monotonic() > deadline:
            raise ModelError("preparation_cancelled")
        entry = d["entry"]
        self._check(entry)
        if plan["self_test_required"]:
            self._load(op, entry, deadline=deadline)
        with self.lock:
            self._worker_current(op)
            if plan["self_test_required"]:
                evidence = self._get(op)["result"]
                if not self._stop(op):
                    raise ModelError("runtime_stop_unknown")
                qualified = {
                    "tuple": plan["tuple"],
                    "self_test": evidence["self_test"],
                    "qualified_at": utc_now(),
                    "operation_id": op,
                    "physical_end": "owned_tree_ended",
                    "probe": evidence["probe"],
                    "current_state": "unloaded",
                }
                with self.store.transaction() as conn:
                    conn.execute(
                        "INSERT OR IGNORE INTO runtime07_evidence VALUES(?,?)",
                        (plan["tuple"]["digest"], encode(qualified)),
                    )
            else:
                qualified = plan["qualified_evidence"]
                self._clear_slot(op)
            self._state(op, "completed", "qualified_unloaded", qualified)

    def close(self) -> None:
        from .shutdown86 import scope, remaining, lock

        with scope(time.monotonic() + 10):
            return self._close86()

    def _close86(self):
        from .shutdown86 import remaining, lock

        self.closing = True
        for event in list(self.cancels.values()):
            event.set()
        errors = []
        with lock(self.lock):
            self.closing = True
            for event in self.cancels.values():
                event.set()
            for owner in list(self._owners11.values()):
                if owner.resident:
                    op = owner.resident
                    try:
                        if not self._stop(op):
                            raise ModelError("process_end_unknown")
                        self._state(op, "completed", "closed_owned_tree_ended")
                    except BaseException as exc:
                        errors.append(fact(exc, "resident_close"))
                        try:
                            self._state(op, "unknown", "process_end_unknown")
                        except BaseException as secondary:
                            errors.append(fact(secondary, "resident_close_observation:" + op))
        until = time.monotonic() + remaining(5)
        for op, worker in list(self.workers.items()):
            try:
                worker.join(max(0, until - time.monotonic()))
                if worker.is_alive():
                    raise ModelError("process_end_unknown")
            except BaseException as exc:
                errors.append(fact(exc, "worker_close:" + op))
        try:
            # Commands acquire runtime ownership before the Personal writer.
            # Keep that order after joining workers, under the shutdown budget.
            with lock(self.lock):
                transport_unknown = self._transport_unknown11()
                with self.store.transaction() as conn:
                    if (
                        transport_unknown
                        or conn.execute(
                            "SELECT 1 FROM runtime07_operations WHERE state='unknown' AND json_extract(result,'$.transport_end.state')='unknown' LIMIT 1"
                        ).fetchone()
                    ):
                        errors.append(dict(code="runtime_transport_end_unknown"))
        except BaseException as secondary:
            errors.append(fact(secondary, "close_transport_readback"))
        if errors:
            error = ModelError(errors[0]["code"])
            error.cleanup_errors = errors
            raise error
