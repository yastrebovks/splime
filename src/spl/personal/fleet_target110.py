"""Target-owned headless lifecycle over the existing Personal/dispatch owners.

Only an explicitly approved trusted-owner text function is supported. Untrusted
code/Solutions need their existing isolated profile, never a native fallback.
"""

from __future__ import annotations
import base64
from datetime import datetime, timezone
from hashlib import sha256
import io
import math
import platform
import sys
from pathlib import Path

from spl.fleet import FleetError, fingerprint, instant, wire
from spl.fleet.delivery110 import blob_bytes, observe, validate_delivery
from .database import decode
from .validation import digest, new_id
from .restore15 import pending, archived


# Only item-local admission/artifact failures may advance to another delivery.
# Authority, credential, identity/CAS, controller, storage and unknown transport
# failures deliberately do not appear here.
ITEM_REFUSALS = frozenset(
    (
        "fleet_deadline_expired",
        "fleet_profile_unsupported",
        "fleet_platform_unsupported",
        "fleet_environment_pin_mismatch",
        "fleet_code_pin_mismatch",
        "fleet_input_pin_mismatch",
        "fleet_blob_expired",
        "fleet_blob_unavailable",
        "fleet_blob_corrupt",
        "fleet_blob_scope_denied",
        "fleet_resource_envelope_insufficient",
        "fleet_envelope_unsupported",
        "fleet_input_too_large",
        "fleet_output_too_large",
        "pin_missing",
        "revoked",
        "runtime_unavailable",
        "input_too_large",
    )
)
ITEM_WAITS = frozenset(("resource_wait", "receipt_pending", "queue_full"))


def capabilities():
    # Bound reads of an already installed interpreter; never execute/probe it.
    h = sha256()
    size = 0
    with Path(sys.executable).open("rb") as f:
        while chunk := f.read(65536):
            size += len(chunk)
            if size > 16 * 1024 * 1024:
                raise FleetError("fleet_runtime_pin_unavailable", 409)
            h.update(chunk)
    return dict(
        os=platform.system().lower(),
        arch=platform.machine().lower(),
        runtime=f"python{sys.version_info.major}.{sys.version_info.minor}",
        python_sha256=h.hexdigest(),
    )


def start_guard(store, conn, row, *, physical=False):
    """Persistent final fence, including in a separately reopened worker."""
    if decode(row["snapshot"])["context"]["route"] == "cancel_only":
        raise FleetError("fleet_cancellation_not_executable", 403)
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='fleet110_targets'").fetchone():
        return
    target = conn.execute("SELECT * FROM fleet110_targets WHERE task_id=?", (row["id"],)).fetchone()
    if target is None:
        return  # Independent local-only work keeps its contract.
    control = conn.execute("SELECT * FROM fleet110_control WHERE id=1").fetchone()
    b = decode(target["body"])
    key = target["operation_key"]
    if pending(store.home) or archived(store.home, "fleet", key):
        raise FleetError("fleet_restored_binding_archived", 403)
    if not control["remote_enabled"] or control["drained"] or target["drained"] or b["cancel"] != "none":
        raise FleetError("fleet_remote_execution_disabled", 409)
    if conn.execute("SELECT 1 FROM fleet114_occurrences WHERE task_id=?", (row["id"],)).fetchone():
        from .fleet_offline114 import start_guard as offline_guard

        offline_guard(store, conn, row, physical=physical)
        return
    if instant(b["submission"]["spec"]["deadline"]) <= datetime.now(timezone.utc):
        raise FleetError("fleet_deadline_expired", 409)
    if physical and (
        not target["start_intent"]
        or not b["go_authorized"]
        or instant(b["go_expires_at"]) <= datetime.now(timezone.utc)
    ):
        raise FleetError("fleet_current_online_go_required", 409)


class FleetTarget:
    def __init__(self, store, engine, transport, *, account_id, target, profile_digest, control=None):
        if engine.store is not store or profile_digest != engine.profile_digest:
            raise FleetError("fleet_profile_unsupported", 409)
        self.store, self.engine, self.transport = store, engine, transport
        self.account_id, self.target, self.profile_digest = account_id, dict(target), profile_digest
        self.control = control
        self.offline = None  # Explicit runtime composition only; old peers stay online.
        if target["installation_id"] != store.installation_id:
            raise FleetError("fleet_installation_mismatch", 403)
        self.authority = transport.authority
        self.reconcile_cursor = 0
        self.online_reconcile_cursor = 0
        self.progress_scope = fingerprint(dict(authority=self.authority, account=account_id, target=self.target))
        with store.transaction() as c:
            progress = c.execute(
                "SELECT cursor FROM fleet111_progress WHERE scope=?", (self.progress_scope,)
            ).fetchone()
        self.cursor = progress[0] if progress else 0
        # Replace only this facade's physical call seam, retaining every
        # DispatchEngine/PersonalAdmission/Host start/cancel/END transition.
        self._spawn = engine._spawn
        engine._spawn = self._guarded_spawn

    def enable(self):
        """Explicit local owner action, never derived from config/pairing/poll."""
        if pending(self.store.home):
            raise FleetError("fleet_restored_binding_archived", 403)
        with self.store.transaction() as c:
            c.execute("UPDATE fleet110_control SET remote_enabled=1,drained=0 WHERE id=1")

    def drain(self):
        with self.store.transaction() as c:
            c.execute("UPDATE fleet110_control SET remote_enabled=0,drained=1 WHERE id=1")
            c.execute("UPDATE fleet110_targets SET drained=1")
        # Drain prevents remote GO. It does not kill or cancel unrelated work.

    def _identity(self, b):
        return fingerprint(
            dict(authority=self.authority, account=self.account_id, key=b["submission"]["request"]["operation_key"])
        )

    def _row(self, identity):
        with self.store.transaction() as c:
            return c.execute("SELECT * FROM fleet110_targets WHERE identity=?", (identity,)).fetchone()

    def _bind(self, b):
        b = validate_delivery(b)
        r = b["submission"]["request"]
        if r["account_id"] != self.account_id or r["target"] != self.target:
            raise FleetError("fleet_target_mismatch", 403)
        if pending(self.store.home) or archived(self.store.home, "fleet", r["operation_key"]):
            raise FleetError("fleet_restored_binding_archived", 403)
        return b

    def _record(self, identity, b):
        b = self._bind(b)
        with self.store.transaction() as c:
            old = c.execute("SELECT body FROM fleet110_targets WHERE identity=?", (identity,)).fetchone()
            if old is None:
                raise FleetError("fleet_target_receipt_required", 409)
            old = decode(old[0])
            observe(old, b)
            task = c.execute("SELECT task_id FROM fleet110_targets WHERE identity=?", (identity,)).fetchone()[0]
            if b["target_task_id"] is not None and b["target_task_id"] != task:
                raise FleetError("fleet_binding_changed", 409)
            if old == b:
                return b
            c.execute("UPDATE fleet110_targets SET body=? WHERE identity=?", (wire(b).decode(), identity))
            seq = c.execute(
                "SELECT COALESCE(MAX(seq),0)+1 FROM fleet110_target_events WHERE identity=?", (identity,)
            ).fetchone()[0]
            c.execute("INSERT INTO fleet110_target_events VALUES(?,?,?)", (identity, seq, wire(b).decode()))
        return b

    def _preflight(self, b, *, blob_reader=None):
        b = self._bind(b)
        s = b["submission"]["spec"]
        r = b["submission"]["request"]
        if s["profile_digest"] != self.profile_digest:
            raise FleetError("fleet_profile_unsupported", 409)
        if s["environment"] != capabilities():
            raise FleetError("fleet_platform_unsupported", 409)
        if instant(s["deadline"]) <= datetime.now(timezone.utc):
            raise FleetError("fleet_deadline_expired", 409)
        p = self.store.profile(self.profile_digest)
        core = self.engine.registry.get_object_version(p["core_version_id"])
        if (
            core.get("distributions")
            or core.get("runtime_config", {}).get("mode", "venv") != "venv"
            or Path(core["env_python"]).resolve() != Path(sys.executable).resolve()
        ):
            raise FleetError("fleet_environment_pin_mismatch", 409)
        actual = core.get("yaml", core.get("yaml_text"))
        if (
            not isinstance(actual, str)
            or sha256(actual.encode()).hexdigest() != r["workload"]["code_sha256"]
            or p["core_sha256"] != r["workload"]["code_sha256"]
        ):
            raise FleetError("fleet_code_pin_mismatch", 409)
        read_blob = blob_reader or self.transport.blob
        code = read_blob(s["code"], "code")
        if blob_bytes(code["body"], s["code"]) != actual.encode():
            raise FleetError("fleet_code_pin_mismatch", 409)
        for ref in s["inputs"]:
            raw = blob_bytes(read_blob(ref, "input")["body"], ref)
            if raw != s["text"].encode():
                raise FleetError("fleet_input_pin_mismatch", 409)
        # Existing executor's finite demand includes preparation/helper memory.
        from spl.daemon.host_resources import tool_demand, memory
        from .fleet_resources110 import CONTROL_DEMAND

        d = tool_demand()
        resource = s["resources"]
        if any(
            resource[k] < v
            for k, v in dict(
                memory_bytes=memory(d) + memory(CONTROL_DEMAND),
                cpu_millicores=d["cpu_millicores"] + CONTROL_DEMAND["cpu_millicores"],
                processes=d["processes"] + CONTROL_DEMAND["processes"],
                disk_bytes=d["disk_bytes"] + CONTROL_DEMAND["disk_bytes"] + 2 * 16384,
            ).items()
        ):
            raise FleetError("fleet_resource_envelope_insufficient", 409)
        if r["authorization"]["ceilings"]["canonical_ms"] < p["reserved_active_ms"]:
            raise FleetError("fleet_envelope_unsupported", 409)
        with self.store.transaction() as c:
            control = c.execute("SELECT * FROM fleet110_control").fetchone()
            if not control["remote_enabled"] or control["drained"]:
                raise FleetError("fleet_remote_execution_disabled", 409)
        return p

    def accept(self, value):
        b = self._bind(value)
        identity = self._identity(b)
        r = b["submission"]["request"]
        s = b["submission"]["spec"]
        old = self._row(identity)
        if old:
            if old["digest"] != b["digest"]:
                raise FleetError("fleet_idempotency_conflict", 409)
            self._record(identity, b)
            self._settle_intent(identity)
            return old["task_id"]
        if self.control is None:
            raise FleetError("fleet_control_admission_required", 409)
        if b["cancel"] in ("requested", "delivered"):
            return self._accept_cancellation(b)
        self.control.require_new_storage()
        p = self._preflight(b)
        return self._admit_delivery(b, p)

    def _admit_delivery(self, b, p, *, guard=None, receipt=None):
        """Same canonical Task owner for online and authenticated finite slots."""
        identity = self._identity(b)
        r = b["submission"]["request"]
        s = b["submission"]["spec"]
        with self.store.transaction() as c:
            intent = c.execute("SELECT * FROM fleet110_target_intents WHERE identity=?", (identity,)).fetchone()
        if intent:
            if intent["digest"] != b["digest"]:
                raise FleetError("fleet_idempotency_conflict", 409)
            snap = decode(intent["snapshot"])
            personal_key = intent["personal_key"]
        else:
            personal_key, draft_id = new_id(), new_id()
            payload = dict(kind="freeform", text=s["text"], input_refs=[])
            ctx = dict(
                revision=1,
                route="deterministic_core",
                object_version_ids=[p["core_version_id"]],
                solution_ref=None,
                model_pin=None,
                tool_digests=[p["tool_digest"]],
                validator_digests=[],
            )
            # A data-only queued cancellation creates no dispatch/GO. Revoked
            # execution approval must not prevent its no-start/refund receipt;
            # immutable cancel + Server and persistent start fences still deny GO.
            if self.engine.host.execution_profile()["mode"] == "native_admission_monitoring" and b["cancel"] not in (
                "requested",
                "delivered",
            ):
                from .fleet_context110 import native_plan

                ctx.update(native_plan(self.store, self.engine.host, self.profile_digest, s["text"]))
            ceilings = r["authorization"]["ceilings"]
            wall = max(60, min(86400, math.ceil((instant(s["deadline"]) - datetime.now(timezone.utc)).total_seconds())))
            snap = dict(
                draft_id=draft_id,
                draft_revision=1,
                payload=payload,
                context=ctx,
                budget_limits=dict(
                    max_actions=ceilings["actions"],
                    max_tokens=0,
                    max_active_ms=ceilings["canonical_ms"],
                    wall_seconds=wall,
                ),
                scope=dict(
                    input_refs=[],
                    tool_digests=ctx["tool_digests"],
                    effects="read_selected_write_task",
                    output_policy="new_task_owned",
                ),
                authorization_template_ref=None,
            )
            snap["summary_digest"] = digest(snap)
            draft = dict(
                id=draft_id,
                installation_id=self.store.installation_id,
                project_id=self.store.project_id,
                owner_id=self.store.owner_id,
                revision=1,
                payload=payload,
                lineage=None,
                launch_summary_digest=snap["summary_digest"],
            )

            def save_intent(c, _):
                c.execute(
                    "INSERT INTO fleet110_target_intents VALUES(?,?,?,?,?,?)",
                    (identity, r["operation_key"], self.authority, b["digest"], personal_key, wire(snap).decode()),
                )

            self.store.save_draft(draft, expected_revision=0, _before_commit=save_intent)
        hashed = digest(snap)
        self.store.record_intent(
            self.store.owner_id, "admit", personal_key, hashed, draft_id=snap["draft_id"], draft_revision=1
        )
        self.store.register_operation(self.store.owner_id, "admit", personal_key, snap)

        def bind(c, task_id):
            # Same writer transaction as canonical Task/grant/ledger/outbox.
            c.execute(
                "INSERT INTO fleet110_targets VALUES(?,?,?,?,?,?,0,0)",
                (identity, r["operation_key"], self.authority, b["digest"], task_id, wire(b).decode()),
            )
            c.execute("INSERT INTO fleet110_target_events VALUES(?,?,?)", (identity, 1, wire(b).decode()))
            if receipt is not None:
                receipt(c, task_id)
            self.store._hit("fleet110_accept_before_commit")

        outcome = self.store.admit(
            self.store.owner_id, "admit", personal_key, hashed, _guard=guard, _before_commit=bind
        )
        self._settle_intent(identity)
        return outcome["task_id"]

    def _settle_intent(self, identity):
        with self.store.transaction() as c:
            row = c.execute("SELECT * FROM fleet111_cancellations WHERE identity=?", (identity,)).fetchone()
            if row is None:
                row = c.execute("SELECT * FROM fleet110_target_intents WHERE identity=?", (identity,)).fetchone()
        snap = decode(row["snapshot"])
        key = row["personal_key"]
        hashed = digest(snap)
        receipt = self.store.lookup_operation(self.store.owner_id, "admit", key, hashed)
        if receipt["status"] == "accepted":
            self.store.settle_intent(
                self.store.owner_id, "admit", key, hashed, commit_id=receipt["commit_id"], revision=receipt["revision"]
            )

    def _accept_cancellation(self, b):
        """Admission-only receipt under positive original Server no-GO fence.

        No code/input/profile/Host execution admission is requested. A requested
        cancel is monotone and Server GO already denies it. Local absence alone
        is never evidence of no start; contradictory/unknown history is held.
        """
        identity = self._identity(b)
        r = b["submission"]["request"]
        key = r["operation_key"]
        current = self._bind(self.transport.device_read(key))
        observe(b, current)
        b = current
        if (
            b["cancel"] not in ("requested", "delivered")
            or b["phase"] != "server_accepted"
            or b["go_authorized"]
            or b["target_task_id"] is not None
            or b["target_run_id"] is not None
            or b["resource_end"] != "unobserved"
            or b["usage"] is not None
        ):
            raise FleetError("fleet_no_start_reconciliation_required", 409)
        with self.store.transaction() as c:
            original = c.execute("SELECT * FROM fleet110_target_intents WHERE identity=?", (identity,)).fetchone()
            intent = c.execute("SELECT * FROM fleet111_cancellations WHERE identity=?", (identity,)).fetchone()
        if original:
            if original["digest"] != b["digest"]:
                raise FleetError("fleet_idempotency_conflict", 409)
            snap = decode(original["snapshot"])
            hashed = digest(snap)
            oldkey = original["personal_key"]
            receipt = self.store.lookup_operation(self.store.owner_id, "admit", oldkey, hashed)
            if receipt["status"] == "accepted" or receipt["observation"] == "unknown" and receipt["revision"] > 0:
                raise FleetError("fleet_no_start_reconciliation_required", 409)
            # Positive original Server no-GO fence plus authoritative local
            # nonacceptance permits closing ONLY that unaccepted operation.
            closed = self.store.close_operation(self.store.owner_id, "admit", oldkey, hashed)
            self.store.settle_intent(
                self.store.owner_id, "admit", oldkey, hashed, commit_id=closed["commit_id"], revision=closed["revision"]
            )
        if intent:
            if intent["digest"] != b["digest"]:
                raise FleetError("fleet_idempotency_conflict", 409)
            snap = decode(intent["snapshot"])
            personal_key = intent["personal_key"]
        else:
            draft_id, personal_key = new_id(), new_id()
            payload = dict(
                kind="freeform", text=b["submission"]["spec"]["text"] or "Cancellation before dispatch", input_refs=[]
            )
            ctx = dict(
                revision=1,
                route="cancel_only",
                object_version_ids=[],
                solution_ref=None,
                model_pin=None,
                tool_digests=[],
                validator_digests=[],
            )
            snap = dict(
                draft_id=draft_id,
                draft_revision=1,
                payload=payload,
                context=ctx,
                budget_limits=dict(max_actions=1, max_tokens=0, max_active_ms=1000, wall_seconds=60),
                scope=dict(
                    input_refs=[], tool_digests=[], effects="read_selected_write_task", output_policy="new_task_owned"
                ),
                authorization_template_ref=None,
            )
            snap["summary_digest"] = digest(snap)
            draft = dict(
                id=draft_id,
                installation_id=self.store.installation_id,
                project_id=self.store.project_id,
                owner_id=self.store.owner_id,
                revision=1,
                payload=payload,
                lineage=None,
                launch_summary_digest=snap["summary_digest"],
            )

            def save(c, _):
                c.execute(
                    "INSERT INTO fleet111_cancellations VALUES(?,?,?,?,?,?)",
                    (identity, key, self.authority, b["digest"], personal_key, wire(snap).decode()),
                )

            self.store.save_draft(draft, expected_revision=0, _before_commit=save)
        hashed = digest(snap)
        self.store.record_intent(
            self.store.owner_id, "admit", personal_key, hashed, draft_id=snap["draft_id"], draft_revision=1
        )
        self.store.register_operation(self.store.owner_id, "admit", personal_key, snap)

        def bind(c, task_id):
            c.execute(
                "INSERT INTO fleet110_targets VALUES(?,?,?,?,?,?,0,0)",
                (identity, key, self.authority, b["digest"], task_id, wire(b).decode()),
            )
            c.execute("INSERT INTO fleet110_target_events VALUES(?,?,?)", (identity, 1, wire(b).decode()))
            self.store._hit("fleet111_cancel_accept_before_commit")

        outcome = self.store.admit(self.store.owner_id, "admit", personal_key, hashed, _before_commit=bind)
        self._settle_intent(identity)
        # Existing positive admission-plan/outbox/zero-ledger proof, not TTL or
        # absence of a process, confirms no dispatch and charges known zero.
        task = self.store.request_cancel(
            outcome["task_id"], expected_revision=self.store.task(outcome["task_id"])["revision"]
        )
        self.store.finish_unprepared_cancel(task["id"])
        return task["id"]

    def _report(self, identity, b, **changes):
        fields = ("attempt_id", "target_task_id", "target_run_id", "phase", "cancel", "usage", "resource_end", "result")
        report = {k: changes.get(k, b[k]) for k in fields}
        return self._record(
            identity, self.transport.report(b["submission"]["request"]["operation_key"], b["revision"], report)
        )

    def _guarded_spawn(self, d, *, recover_only=False):
        if self.offline is not None and self.offline.owns_task(d["task_id"]):
            return self.offline.spawn(d, self._spawn, recover_only=recover_only)
        with self.store.transaction() as c:
            row = c.execute("SELECT * FROM fleet110_targets WHERE task_id=?", (d["task_id"],)).fetchone()
        if row is None:
            return self._spawn(d, recover_only=recover_only)
        if recover_only or d["cancel_requested"]:
            return self._spawn(d, recover_only=recover_only)
        b = decode(row["body"])
        # Reconciliation never calls the effect seam a second time.
        if row["start_intent"]:
            return
        self._preflight(b)
        b = self._report(row["identity"], b, target_run_id=d["run_id"])
        go = self._bind(self.transport.go(row["operation_key"], b["attempt_id"]))
        observe(b, go)
        if not go["go_authorized"] or instant(go["go_expires_at"]) <= datetime.now(timezone.utc):
            raise FleetError("fleet_current_online_go_required", 409)
        self._record(row["identity"], go)
        with self.store.transaction() as c:
            c.execute(
                "UPDATE fleet110_targets SET start_intent=1 WHERE identity=? AND start_intent=0", (row["identity"],)
            )
            self.store._hit("fleet110_start_intent_before_commit")
        self._spawn(d, recover_only=False)

    def _sync_outcome(self, identity, b, task_id):
        d = self.store.dispatch(task_id)
        task = self.store.task(task_id)
        if d is None:
            if task["state"] == "cancelled":
                return self._report(
                    identity,
                    b,
                    phase="cancelled",
                    cancel="effective",
                    usage=dict(actions=0, tokens=0, canonical_ms=0),
                    resource_end="confirmed",
                    target_task_id=task_id,
                )
            return b
        lease = self.engine.host.linked(d["attempt_id"])
        known_end = bool(lease and lease["state"] in ("released", "cancelled"))
        result = d["result"]
        if not result:
            if task["effect_hold_refs"] or task["state"] == "needs_review":
                return self._report(
                    identity,
                    b,
                    phase="unknown",
                    resource_end="confirmed" if known_end else "unknown",
                    target_run_id=d["run_id"],
                )
            if task["state"] == "running":
                return self._report(identity, b, phase="running", target_run_id=d["run_id"])
            return b
        active = result.get("active_ms")
        usage = dict(actions=1, tokens=0, canonical_ms=active) if type(active) is int else None
        changes = dict(target_run_id=d["run_id"], usage=usage, resource_end="confirmed" if known_end else "unknown")
        if result["status"] == "succeeded":
            ref = b["result"]
            if ref is None:
                raw = self.store.read_artifact(result["artifact"]["id"])
                if len(raw) > b["submission"]["spec"]["output"]["max_bytes"]:
                    raise FleetError("fleet_output_too_large", 413)
                ref = self.transport.result(
                    b["submission"]["request"]["operation_key"], b["attempt_id"], base64.b64encode(raw).decode()
                )
            changes.update(phase="result_committed", result=ref)
        elif result["status"] == "cancelled":
            changes.update(phase="cancelled", cancel="effective" if known_end else "delivered")
        else:
            changes.update(phase="failed")
        return self._report(identity, b, **changes)

    def cycle(self, *, deadline=None):
        import time

        if self.control is None:
            raise FleetError("fleet_control_admission_required", 409)
        self.control.admit()
        with self.transport.control_window(deadline or time.monotonic() + 30, max_calls=64):
            if self.offline is not None:
                return self.offline.cycle()
            return self._cycle()

    def console_observation(self):
        """An allowlisted declared snapshot, never admission or resource telemetry."""
        from spl.fleet.console112 import observation

        p = self.store.profile(self.profile_digest, authorized=False)
        life = self.engine.host.lifecycle()
        with self.store.transaction() as c:
            control = dict(c.execute("SELECT * FROM fleet110_control WHERE id=1").fetchone())
        permission = "allowed"
        try:
            self.store.profile(self.profile_digest)
        except Exception as exc:
            from .errors import PersonalError

            if not isinstance(exc, PersonalError) or str(exc.code) != "revoked":
                raise
            permission = "revoked"
        if permission == "allowed" and self.engine.host.execution_profile()["mode"] == "native_admission_monitoring":
            from .fleet_context110 import policy_body

            expected = policy_body(self.profile_digest)
            with self.store.transaction() as c:
                row = c.execute(
                    "SELECT body FROM metadata WHERE kind='policy' AND id=? AND revision=1", (expected["id"],)
                ).fetchone()
                if row is None or decode(row[0]) != expected:
                    permission = "native_owner_approval_required"
                elif c.execute(
                    "SELECT 1 FROM policy09_revocations WHERE id=? AND revision=1", (expected["id"],)
                ).fetchone():
                    permission = "native_owner_approval_revoked"
        try:
            environment = capabilities()
        except OSError:
            raise FleetError("fleet_runtime_pin_unavailable", 409) from None
        return observation(
            dict(
                schema_version=1,
                profile_digest=self.profile_digest,
                code_sha256=p["core_sha256"],
                environment=environment,
                remote_enabled=bool(control["remote_enabled"]),
                permission_state=permission,
                drained=bool(control["drained"]),
                host_enabled=life["execution_enabled"],
                queue_paused=life["queue_paused"],
                enforcement_grade="admission_monitoring",
                resource_sampled_at=None,
                resource_state="unknown",
            )
        )

    def reconcile_existing(self, *, online_only=False):
        # Reconcile already accepted identities before inspecting new intents.
        # An ACK lost after Server END must not strand the target's last receipt.
        cursor_name = "online_reconcile_cursor" if online_only else "reconcile_cursor"
        progress_scope = fingerprint(
            dict(target_scope=self.progress_scope, purpose="terminal_cursor116", online_only=online_only)
        )
        extra = (
            " AND NOT EXISTS(SELECT 1 FROM fleet114_occurrences o WHERE o.identity=fleet110_targets.identity)"
            if online_only
            else ""
        )
        with self.store.transaction() as c:
            progress = c.execute("SELECT cursor FROM fleet111_progress WHERE scope=?", (progress_scope,)).fetchone()
            old = [
                dict(r)
                for r in c.execute(
                    "SELECT rowid,identity,operation_key,body,task_id,start_intent FROM fleet110_targets WHERE authority=? AND rowid>? AND (json_extract(body,'$.resource_end')!='confirmed' OR json_extract(body,'$.usage') IS NULL)"
                    + extra
                    + " ORDER BY rowid LIMIT 8",
                    (self.authority, progress[0] if progress else 0),
                )
            ]
            c.execute(
                "INSERT INTO fleet111_progress VALUES(?,?) ON CONFLICT(scope) DO UPDATE SET cursor=excluded.cursor",
                (progress_scope, old[-1]["rowid"] if old else 0),
            )
        setattr(self, cursor_name, old[-1]["rowid"] if old else 0)
        observations = []
        terminal_refused = False
        for row in old:
            with self.store.transaction() as c:
                original = c.execute(
                    "SELECT grant_id,start_body,start_acked FROM fleet114_occurrences WHERE identity=?",
                    (row["identity"],),
                ).fetchone()
            if original and original["start_body"] is not None and not original["start_acked"]:
                # This bounded page has not acknowledged the saved original
                # start yet. Never report its outcome before that owner step.
                code = "receipt_pending"
                if self.offline is not None:
                    for group in getattr(self.offline, "last_sync_recovery", {}).get("groups", []):
                        if group["grant_id"] == original["grant_id"] and group["state"] == "refused":
                            code = group["code"]
                terminal_refused = terminal_refused or code == "fleet_terminal_recovery_required"
                observations.append(
                    self._observe_item(
                        decode(row["body"]),
                        code,
                        "refused" if code == "fleet_terminal_recovery_required" else "waiting",
                        self.cursor,
                    )
                )
                continue
            try:
                self._reconcile_existing(row)
            except Exception as exc:
                from .errors import PersonalError

                if not isinstance(exc, (FleetError, PersonalError)):
                    raise
                code = str(exc.code)
                local = isinstance(exc, FleetError) and code == "fleet_terminal_recovery_required" and exc.status == 403
                if local:
                    terminal_refused = True
                    if self.offline is not None:
                        self.offline._hold_authority(exc)
                elif code not in ITEM_REFUSALS | ITEM_WAITS:
                    if self.offline is not None:
                        self.offline._hold_authority(exc)
                    raise
                observations.append(
                    self._observe_item(
                        decode(row["body"]), code, "waiting" if code in ITEM_WAITS else "refused", self.cursor
                    )
                )
            else:
                current = decode(self._row(row["identity"])["body"])
                observations.append(
                    dict(
                        operation_key=row["operation_key"],
                        state="reconciled"
                        if current["resource_end"] == "confirmed" and current["usage"] is not None
                        else "pending",
                        code=None,
                    )
                )
        with self.store.transaction() as c:
            more = (
                c.execute(
                    "SELECT 1 FROM fleet110_targets WHERE authority=? AND (json_extract(body,'$.resource_end')!='confirmed' OR json_extract(body,'$.usage') IS NULL)"
                    + extra
                    + " LIMIT 1",
                    (self.authority,),
                ).fetchone()
                is not None
            )
        return dict(observations=observations, terminal_refused=terminal_refused, more_pending=more)

    def _cycle(self):
        recovery = self.reconcile_existing()
        if recovery["terminal_refused"]:
            return dict(
                deliveries=[],
                observations=recovery["observations"],
                terminal_only=True,
                physical_qualification="NOT_ESTABLISHED",
            )
        polled = self.transport.poll(self.cursor)
        if (
            polled.get("target") != self.target
            or not isinstance(polled.get("deliveries"), list)
            or len(polled["deliveries"]) > 1
        ):
            raise FleetError("fleet_target_mismatch", 403)
        if callable(getattr(self.transport, "observe_console", None)):
            supports = getattr(self.transport, "console_supported", None)
            if supports is None or supports():
                try:
                    declared = self.console_observation()
                except Exception as exc:
                    from .errors import PersonalError

                    # This optional view must not gate the accepted no-start
                    # cancellation path on executable profile/interpreter pins.
                    if not isinstance(exc, (FleetError, PersonalError)) or str(exc.code) not in (
                        "runtime_unavailable",
                        "pin_missing",
                        "revoked",
                        "fleet_runtime_pin_unavailable",
                    ):
                        raise
                    declared = None
                if declared is not None:
                    try:
                        self.transport.observe_console(declared)
                    except FleetError as exc:
                        # Terminal prepass ran first. No enable to settle.
                        if exc.code != "fleet_worker_disabled":
                            raise
                        if self.offline is not None:
                            self.offline._hold_authority(exc)
        receipts = []
        observations = []
        if not polled["deliveries"]:
            with self.store.transaction() as c:
                c.execute(
                    "INSERT INTO fleet111_progress VALUES(?,0) ON CONFLICT(scope) DO UPDATE SET cursor=0",
                    (self.progress_scope,),
                )
            self.cursor = 0
        for value in polled["deliveries"]:
            b = self._bind(value)
            try:
                current = self._process_delivery(b)
            except Exception as exc:
                from .errors import PersonalError

                if not isinstance(exc, (FleetError, PersonalError)):
                    raise
                code = str(exc.code)
                if code not in ITEM_REFUSALS | ITEM_WAITS:
                    raise
                observations.append(
                    self._observe_item(b, code, "waiting" if code in ITEM_WAITS else "refused", polled["next_cursor"])
                )
            else:
                receipts.append(current)
                row = self._row(self._identity(current))
                task = self.store.task(row["task_id"])
                waiting = task["state"] in ("queued", "waiting_resources", "needs_review")
                observations.append(
                    self._observe_item(
                        current,
                        "fleet_target_waiting" if waiting else "delivery_observed",
                        "waiting" if waiting else "observed",
                        polled["next_cursor"],
                    )
                )
        return dict(deliveries=receipts, observations=observations, physical_qualification="NOT_ESTABLISHED")

    def _reconcile_existing(self, row):
        b = decode(row["body"])
        if b["resource_end"] == "confirmed" and b["usage"] is not None:
            return
        current = self._bind(self.transport.device_read(row["operation_key"]))
        self._record(row["identity"], current)
        # Original terminal receipts must be deliverable during bounded
        # disabled-Worker grace, before a poll for new work can refuse.
        task = self.store.task(row["task_id"])
        if current["cancel"] in ("requested", "delivered"):
            dispatch = self.store.dispatch(task["id"])
            if dispatch is None:
                if task["state"] != "cancelled":
                    self.store.request_cancel(task["id"], expected_revision=task["revision"])
                    self.store.finish_unprepared_cancel(task["id"])
            else:
                # Offline permits never appear in ordinary poll. Apply the
                # authenticated original cancel to their existing owner here,
                # including an admitted/prepared dispatch before start_intent.
                if current["phase"] == "server_accepted":
                    current = self._report(
                        row["identity"],
                        current,
                        phase="target_accepted",
                        target_task_id=task["id"],
                        target_run_id=dispatch["run_id"],
                    )
                if current["cancel"] == "requested":
                    current = self._report(row["identity"], current, cancel="delivered")
                self.engine.cancel(task["id"], task["revision"])
                self.engine.reconcile(task["id"])
            self._sync_outcome(row["identity"], current, task["id"])
        elif row["start_intent"]:
            self.engine.reconcile(task["id"])
            # Positive physical END/result may coexist with a needs_review Task
            # and financial NULL. The existing serializer preserves all three.
            self._sync_outcome(row["identity"], current, task["id"])

    def _observe_item(self, b, code, state, cursor):
        identity = self._identity(b)
        key = b["submission"]["request"]["operation_key"]
        with self.store.transaction() as c:
            target = c.execute("SELECT task_id,body FROM fleet110_targets WHERE identity=?", (identity,)).fetchone()
            if target:
                b = decode(target["body"])
            task_id = target["task_id"] if target else None
            old = c.execute("SELECT * FROM fleet111_observations WHERE identity=?", (identity,)).fetchone()
            if old and old["digest"] != b["digest"]:
                raise FleetError("fleet_idempotency_conflict", 409)
            changed = old is None or (old["code"], old["state"], old["body"], old["task_id"]) != (
                code,
                state,
                wire(b).decode(),
                task_id,
            )
            seq = old["seq"] + (1 if changed else 0) if old else 1
            if changed:
                c.execute(
                    "INSERT INTO fleet111_observations VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(identity) DO UPDATE SET body=excluded.body,code=excluded.code,state=excluded.state,task_id=excluded.task_id,seq=excluded.seq",
                    (identity, key, self.authority, b["digest"], wire(b).decode(), code, state, task_id, seq),
                )
                c.execute(
                    "INSERT INTO fleet111_observation_events VALUES(?,?,?,?,?)",
                    (identity, seq, code, state, b["revision"]),
                )
            c.execute(
                "INSERT INTO fleet111_progress VALUES(?,?) ON CONFLICT(scope) DO UPDATE SET cursor=excluded.cursor",
                (self.progress_scope, cursor),
            )
            self.store._hit("fleet111_observation_before_commit")
        self.cursor = cursor
        return dict(operation_key=key, state=state, code=code, target_task_id=task_id, server_revision=b["revision"])

    def _process_delivery(self, value):
        b = self._bind(value)
        identity = self._identity(b)
        row = self._row(identity)
        task_id = self.accept(b)
        if b["cancel"] in ("requested", "delivered") and self.store.dispatch(task_id) is None:
            task = self.store.task(task_id)
            if task["state"] != "cancelled":
                self.store.request_cancel(task_id, expected_revision=task["revision"])
                self.store.finish_unprepared_cancel(task_id)
            return self._sync_outcome(identity, decode(self._row(identity)["body"]), task_id)
        if b["phase"] == "server_accepted":
            b = self._report(identity, b, phase="target_accepted", target_task_id=task_id)
        if b["cancel"] in ("requested", "delivered"):
            if b["cancel"] == "requested":
                b = self._report(identity, b, cancel="delivered")
            self.engine.cancel(task_id, self.store.task(task_id)["revision"])
        else:
            row = self._row(identity)
            if row["start_intent"]:
                self.engine.reconcile(task_id)
                d = self.store.dispatch(task_id)
                task = self.store.task(task_id)
                lease = self.engine.host.linked(d["attempt_id"]) if d else None
                if (
                    d
                    and d["result"] is None
                    and task["state"] in ("queued", "waiting_resources")
                    and lease
                    and lease["no_start_proven"]
                    and not any(lease[k] for k in ("prep", "process", "uncertainty"))
                ):
                    # A consumed start-intent is not a retry permit. Preserve
                    # its conservative ledger/hold with an explicit durable
                    # diagnostic instead of displaying queued forever.
                    self.store.finish_dispatch(
                        task_id,
                        d["attempt_id"],
                        writer_token=d["writer_token"] or "",
                        outcome=dict(
                            status="needs_review",
                            reason="fleet_start_intent_consumed_reconcile_only",
                            run_id=d["run_id"],
                            epoch=d["epoch"],
                            active_ms=None,
                        ),
                    )
                    with self.store.transaction() as c:
                        taskrow = self.store._task_row(c, task_id)
                        self.store._change(
                            c,
                            taskrow,
                            "fleet110_start_attention",
                            dict(reason="fleet_start_intent_consumed_reconcile_only"),
                            reason="fleet_start_intent_consumed_reconcile_only",
                        )
            else:
                self._preflight(b)
                self.engine.execute(
                    task_id,
                    dict(
                        expected_revision=self.store.task(task_id)["revision"],
                        capability_version=1,
                        profile_digest=self.profile_digest,
                    ),
                )
        b = decode(self._row(identity)["body"])
        return self._sync_outcome(identity, b, task_id)
