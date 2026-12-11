"""A -> B -> C coordinator. No worker is started without an explicit durable intent."""

from __future__ import annotations

import io
from pathlib import Path
import subprocess
import sqlite3
import sys
from threading import Event, RLock, Thread
import time
from typing import Any, Callable

from spl.daemon.personal_admission import PersonalAdmission
from spl.daemon.host_resources import HostAccess, ended, tool_demand
from .dispatch_process import alive, child_environment, identity as process_identity
from .dispatch_recovery import completed_result
from .dispatch_store import DispatchStore
from .domain import TERMINAL
from .errors import ErrorCode, PersonalError
from .validation import canonical, digest, new_id


class DispatchEngine:
    def __init__(
        self,
        store: DispatchStore,
        registry: Any,
        profile_digest: str,
        *,
        host: HostAccess,
        fault: Callable[[str], None] = lambda _: None,
    ):
        self.store = store
        self.host = host
        from .context_guard import check

        self.store.context09_guard = lambda c, ctx: check(self.store, self.host, c, ctx)
        self.resource_scope = "personal:" + store.installation_id
        self.registry = registry
        self.profile_digest = profile_digest
        self.fault = fault
        self.profile = store.profile(profile_digest, authorized=False)
        self.scope = {
            "installation_id": store.installation_id,
            "project_id": store.project_id,
            "owner_id": store.owner_id,
            "caller_id": store.owner_id,
        }
        self.admission = PersonalAdmission(
            registry, self.scope, authorize=self._authorize, before_admit=self._before_admit, fault=fault
        )
        self.stop = Event()
        self.thread: Thread | None = None
        self.lock = RLock()
        self.children: dict[str, subprocess.Popen[bytes]] = {}
        self.scan_after = ""
        self.pending_after = 0
        self.deferred: dict[str, tuple[float, float]] = {}
        self.scan_error: str | None = None
        with store.transaction() as conn:
            old_dispatches = [
                dict(row) for row in conn.execute("SELECT task_id,attempt_id FROM dispatches WHERE run_id IS NOT NULL")
            ]
        for old_dispatch in old_dispatches:
            existing = store.dispatch(old_dispatch["task_id"], old_dispatch["attempt_id"])
            if existing is not None:
                self._import_previous(existing)

    def _admission_for(self, d):
        # Scoped facade over the SAME registry/inbox/serializer. Scope is read
        # only from the immutable canonical dispatch; parent is rechecked by
        # Personal's Task guards before GO, never inferred from caller input.
        scope = d["document"]["scope"]
        if scope == self.scope:
            return self.admission
        return PersonalAdmission(
            self.registry, scope, authorize=self._authorize, before_admit=self._before_admit, fault=self.fault
        )

    def _import_previous(self, d: dict[str, Any]) -> dict[str, Any] | None:
        """Import all known legacy physical work before accepting new work.

        An allocated Run without witnesses is unknown, never positive no-start.
        Current-protocol records already carry their fenced physical knowledge.
        """
        lease = self.host.linked(d["attempt_id"])
        if lease is not None and lease["key"] != "upgrade04:" + d["attempt_id"]:
            return lease
        old = self._admission_for(d).view(d["attempt_id"], d["digest"])
        if old is not None and old["run_id"] is not None:
            return self.host.import_quarantine(
                self.resource_scope,
                "upgrade04:" + d["attempt_id"],
                d["attempt_id"],
                old["child_identity"],
                old["supervisor_identity"],
            )
        return lease

    def _authorize(self, value: dict[str, Any]) -> None:
        if self.store.task(value["task_id"])["context"]["route"] == "cancel_only":
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        dispatch = self.store.dispatch(value["task_id"], value["attempt_id"])
        if dispatch is None or dispatch["document"] != value or dispatch["digest"] != digest(value):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        if self.host.execution_profile()["mode"] == "native_admission_monitoring":
            from .context_guard import check

            with self.store.transaction() as c:
                check(self.store, self.host, c, self.store._task(c, value["task_id"])["context"])
        self.store.profile(dispatch["profile_digest"])

    def _before_admit(self, value: dict[str, Any]) -> None:
        self._authorize(value)
        dispatch = self.store.dispatch(value["task_id"], value["attempt_id"])
        if dispatch is None:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        lease = self._resource_for(dispatch)
        if lease is None or lease["state"] != "reserved":
            raise PersonalError(ErrorCode.RESOURCE_WAIT)

    def enable(self) -> None:
        life = self.host.lifecycle()
        if not life["execution_enabled"]:
            self.host.mutate(
                "lifecycle",
                {
                    "schema_version": 1,
                    "operation_id": new_id(),
                    "expected_revision": life["revision"],
                    "action": "start",
                },
            )
        self.store.set_execution_gates(enabled=True)

    def start(self) -> None:
        if self.thread is not None:
            return
        self.admission.cleanup_orphans()
        self.thread = Thread(target=self._loop, name="personal-dispatch", daemon=True)
        self.thread.start()

    def _loop(self) -> None:
        while not self.stop.wait(0.25):
            try:
                self.host.reconcile()
                pending_page = self.host.pending(self.resource_scope, after_seq=self.pending_after)
                self.pending_after = pending_page[-1]["seq"] if pending_page else 0
                for pending in pending_page:
                    task_id = None
                    retry_at, delay = self.deferred.get(pending["key"], (0.0, 0.25))
                    if time.monotonic() < retry_at:
                        continue
                    try:
                        intent = __import__("json").loads(pending["consumer"])
                        if "legacy_attempt_id" in intent:
                            continue  # Existing dispatch scan below owns this receipt.
                        task_id = intent["task_id"]
                        task = self.store.task(task_id)
                        if task["state"] in TERMINAL or task["state"] == "cancel_requested":
                            self.host.cancel_wait(pending["key"])
                        else:
                            self.execute(task_id, intent["body"], retry=intent["retry"], _renew=False)
                        self.deferred.pop(pending["key"], None)
                    except (PersonalError, OSError, RuntimeError, ValueError, KeyError) as exc:
                        code = exc.code if isinstance(exc, PersonalError) else ErrorCode.STORAGE_IO
                        if code in {ErrorCode.REVISION_CONFLICT, ErrorCode.REVOKED, ErrorCode.BUDGET_EXHAUSTED}:
                            self.host.defer_preparation(pending["key"])
                            self.host.cancel_wait(pending["key"])
                        delay = min(5.0, delay * 2)
                        self.deferred[pending["key"]] = (time.monotonic() + delay, delay)
                        # Before A there is no dispatch diagnostic to mutate:
                        # preserve the user's CAS, grant and original explicit intent.
                        self.scan_error = code.value
                with self.store.transaction() as conn:
                    tasks = [
                        r[0]
                        for r in conn.execute(
                            "SELECT id FROM tasks WHERE id>? AND (state='cancel_requested' OR EXISTS "
                            "(SELECT 1 FROM dispatches d WHERE d.task_id=tasks.id AND d.result IS NULL)) "
                            "ORDER BY id LIMIT 32",
                            (self.scan_after,),
                        )
                    ]
                self.scan_error = None
                self.scan_after = tasks[-1] if tasks else ""
                for task_id in tasks:
                    if self.stop.is_set():
                        break
                    retry_at, delay = self.deferred.get(task_id, (0.0, 0.25))
                    if time.monotonic() < retry_at:
                        continue
                    try:
                        self.reconcile(task_id)
                        d = self.store.dispatch(task_id)
                        if d and d["state"] == "prepared" and not d["cancel_requested"]:
                            self.deliver(task_id)
                        elif (
                            d and d["run_id"] and d["result"] is None and d["state"] not in {"terminal", "needs_review"}
                        ):
                            self._spawn(d)
                        self.deferred.pop(task_id, None)
                    except (PersonalError, OSError, RuntimeError) as exc:
                        # A refusal/unknown observation belongs to this Task only.
                        # Retain its intent and all start/usage fences; do not replay.
                        code = exc.code if isinstance(exc, PersonalError) else ErrorCode.STORAGE_IO
                        delay = min(5.0, delay * 2)
                        self.deferred[task_id] = (time.monotonic() + delay, delay)
                        try:
                            self.store.defer_dispatch(task_id, code)
                        except (PersonalError, OSError, RuntimeError) as diagnostic_error:
                            self.scan_error = (
                                diagnostic_error.code.value
                                if isinstance(diagnostic_error, PersonalError)
                                else ErrorCode.STORAGE_IO.value
                            )
            except (PersonalError, OSError, RuntimeError) as exc:
                # Read failure proves nothing about any process/effect.
                self.scan_error = exc.code.value if isinstance(exc, PersonalError) else ErrorCode.STORAGE_IO.value
            for key, child in list(self.children.items()):
                if child.poll() is not None:
                    self.reap_preparation(key, child)

    def _tool_demand11(self, task_id):
        value = tool_demand()
        from spl.daemon.qualification11 import current

        trial = current(self.host)
        if trial is not None:
            if trial.get("scope") == "SELECTED_EXACT_PAIR11":
                from spl.daemon.parallel_profiles11 import task_member

                with self.host.transaction() as c:
                    eligible = task_member(self.host, c, task_id, trial)
            else:
                eligible = task_id in trial["tasks"]
            if eligible:
                value["cpu_millicores"] = 500
        return value

    def execute(
        self, task_id: str, body: dict[str, Any], *, retry: bool = False, _renew: bool = True
    ) -> dict[str, Any]:
        expected = {"expected_revision", "capability_version", "profile_digest"} | (
            {"previous_attempt_id"} if retry else set()
        )
        if (
            not isinstance(body, dict)
            or set(body) != expected
            or type(body["capability_version"]) is not int
            or body["capability_version"] not in (1, 2)
        ):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if body["profile_digest"] != self.profile_digest:
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
        prior = self.store.dispatch(task_id)
        if prior and not (retry and prior["attempt_id"] == body.get("previous_attempt_id")):
            self.deliver(task_id, renew=_renew)
            return self.view(task_id)
        # Validate grant/CAS before allocating; wait creates no Attempt/Run/charge.
        with self.store.transaction() as conn:
            row = self.store._task_row(conn, task_id)
            self.store._cas(row, body["expected_revision"])
            profile = self.store._qualified_task(conn, row, self.profile_digest)
            self.store._dispatch_budget(conn, row, profile, retry=prior is not None)
        resource_key = "personal:" + task_id + ":" + (body.get("previous_attempt_id") or "initial")
        consumer = {"task_id": task_id, "body": body, "retry": retry}
        waiting = self.host.personal_candidate(self.resource_scope, task_id, body.get("previous_attempt_id"))
        if (
            waiting
            and waiting["state"] in {"queued", "reserved"}
            and waiting["no_start_proven"]
            and waiting["process"] is None
            and waiting["prep"] is None
            and waiting["uncertainty"] is None
        ):
            saved = __import__("json").loads(waiting["consumer"])
            old_body = saved.get("body")
            if (
                isinstance(old_body, dict)
                and saved.get("retry") == retry
                and {k: v for k, v in old_body.items() if k != "expected_revision"}
                == {k: v for k, v in body.items() if k != "expected_revision"}
            ):
                resource_key = waiting["key"]
                consumer = saved
        try:
            request = self.host.request(
                self.resource_scope, resource_key, self._tool_demand11(task_id), consumer=consumer, renew=_renew
            )
        except PersonalError as exc:
            if exc.code != ErrorCode.IDEMPOTENCY_CONFLICT:
                raise
            # A new explicit, already CAS-validated pre-A command has its own
            # physical request; it never rewrites an older command's receipt.
            resource_key += ":" + digest(consumer)[:16]
            request = self.host.request(
                self.resource_scope, resource_key, self._tool_demand11(task_id), consumer=consumer, renew=_renew
            )
        if request["state"] != "reserved" or not self._start_enabled():
            return self.view(task_id)
        try:
            self.fault("host_after_reserve_before_A")
            self.store.prepare_dispatch(
                task_id,
                self.profile_digest,
                expected_revision=body["expected_revision"],
                previous_attempt_id=body.get("previous_attempt_id"),
            )
        except (PersonalError, OSError, RuntimeError):
            # The conditional host transition cannot free a linked/started
            # concurrent winner. If A committed, the existing dispatch scan
            # links/re-admits the same Attempt before B; no new charge/retry.
            self.host.defer_preparation(resource_key)
            raise
        dispatch = self.store.dispatch(task_id)
        assert dispatch is not None
        self.host.link(resource_key, dispatch["attempt_id"])
        self.fault("dispatch_after_prepare")
        self.deliver(task_id)
        return self.view(task_id)

    def _start_enabled(self) -> bool:
        life = self.host.lifecycle()
        return bool(life["execution_enabled"] and not life["queue_paused"])

    def _resource_for(self, d: dict[str, Any], *, renew: bool = False) -> dict[str, Any] | None:
        with self.store.transaction() as conn:
            attempts = [
                r[0]
                for r in conn.execute(
                    "SELECT attempt_id FROM dispatches WHERE task_id=? ORDER BY rowid", (d["task_id"],)
                )
            ]
        index = attempts.index(d["attempt_id"])
        resource_key = "personal:" + d["task_id"] + ":" + (attempts[index - 1] if index else "initial")
        lease = self._import_previous(d)
        if lease is None:
            lease = self.host.personal_candidate(
                self.resource_scope, d["task_id"], attempts[index - 1] if index else None
            )
        if lease is None:
            lease = self.host.lookup(resource_key)
        else:
            resource_key = lease["key"]
        if lease is None:
            lease = self.host.request(
                self.resource_scope,
                resource_key,
                self._tool_demand11(d["task_id"]),
                consumer={"task_id": d["task_id"], "legacy_attempt_id": d["attempt_id"]},
            )
        elif lease["state"] == "queued" or (renew and lease["state"] == "expired"):
            lease = self.host.request(
                self.resource_scope,
                resource_key,
                self._tool_demand11(d["task_id"]),
                consumer=__import__("json").loads(lease["consumer"]),
                renew=renew,
            )
        if lease["reason"] == "v1_preparation_unknown":
            old = self._admission_for(d).view(d["attempt_id"], d["digest"])
            if old and old["supervisor_identity"] and old["child_identity"]:
                self.host.prove_v1_preparation(
                    resource_key, d["attempt_id"], old["supervisor_identity"], old["child_identity"]
                )
                lease = self.host.lookup(resource_key) or lease
        if lease["state"] in {"reserved", "queued", "expired", "cancelled"} and lease["link"] is None:
            self.host.link(resource_key, d["attempt_id"])
            lease = self.host.lookup(resource_key)
        return lease

    def deliver(self, task_id: str, *, renew: bool = False) -> dict[str, Any]:
        with self.lock:
            d = self.store.dispatch(task_id)
            if d is None:
                raise PersonalError(ErrorCode.MISSING_ENTITY)
            if d["result"] is not None:
                return d
            lease = self._resource_for(d, renew=renew)
            if not d["cancel_requested"] and not self._start_enabled():
                return d
            if not d["cancel_requested"] and (
                lease is None or lease["state"] not in {"reserved", "active", "quarantined"}
            ):
                return d
            if d["cancel_requested"]:
                receipt = self._admission_for(d).cancel(d["document"])
            else:
                receipt = self._admission_for(d).admit(
                    d["document"], capability_version=d["document"]["capability_version"]
                )
            self.fault("dispatch_after_B_before_C")
            d = self.store.bind_dispatch(task_id, receipt)
            self.fault("dispatch_after_C")
            if d["run_id"] and not d["cancel_requested"]:
                self._spawn(d)
            elif d["cancel_requested"]:
                self._settle_no_start(d)
            return d

    def _adopt_control(self, d: dict[str, Any], writer: str) -> None:
        self.store.adopt_dispatch(
            d["task_id"],
            d["attempt_id"],
            writer,
            lambda: self._admission_for(d).required(d["attempt_id"], d["digest"])["writer_token"] == writer,
        )

    def _settle_no_start(self, d: dict[str, Any]) -> bool:
        """Settle the existing action under positive durable no-start proof.

        Host tombstone commits first; holding the same gate excludes GO/start
        across both stores. Replays never create a process, Attempt or Run.
        """
        lease = self._resource_for(d)
        if lease is None:
            return False
        with self.host.cancel_unstarted_fence(lease["key"], d["attempt_id"], self.resource_scope) as proven:
            if not proven:
                return False
            self.fault("no_start_cancel_after_host_commit")
            receipt = self._admission_for(d).cancel(d["document"])
            d = self.store.bind_dispatch(d["task_id"], receipt)
            row = self._admission_for(d).required(d["attempt_id"], d["digest"])
            writer = ""
            if row["run_id"] is not None:
                writer = self._admission_for(d).claim_control(d["attempt_id"], d["digest"], no_start=True, ended=ended)
                self._adopt_control(d, writer)
            outcome = row["outcome"] or {
                "status": "cancelled",
                "reason": "cancelled_before_start",
                "run_id": d["run_id"],
                "epoch": d["epoch"],
                "active_ms": 0,
                "returncode": None,
            }
            if row["run_id"] is not None:
                outcome = self._admission_for(d).complete(d["attempt_id"], d["digest"], writer, outcome)
            self.fault("no_start_cancel_after_daemon_commit")
            self.fault("no_start_cancel_before_personal_commit")
            self.store.finish_dispatch(d["task_id"], d["attempt_id"], writer_token=writer, outcome=outcome)
            return True

    def _recover_completed(self, d: dict[str, Any]) -> bool:
        """Verify past computation in bounded control-plane work, without Popen."""
        lease = self._resource_for(d)
        if lease is None:
            return False
        with self.host.result_recovery_fence(lease["key"], d["attempt_id"], self.resource_scope) as proven:
            if proven is None:
                return False
            row = self._admission_for(d).required(d["attempt_id"], d["digest"])
            if row["outcome"] is not None:
                return False  # Normal committed-outcome replay owns this case.
            writer = self._admission_for(d).claim_control(d["attempt_id"], d["digest"], no_start=False, ended=ended)
            self._adopt_control(d, writer)
            try:
                outcome = completed_result(self.store, self.registry, self._admission_for(d), d, row, proven)
            except (PersonalError, OSError, ValueError, KeyError, TypeError):
                outcome = {
                    "status": "needs_review",
                    "reason": "result_evidence_unavailable",
                    "run_id": d["run_id"],
                    "epoch": d["epoch"],
                    "active_ms": None,
                    "returncode": None,
                }
            outcome = self._admission_for(d).complete(d["attempt_id"], d["digest"], writer, outcome)
            self.fault("result_recovery_after_daemon_commit")
            self.fault("result_recovery_before_personal_commit")
            self.store.finish_dispatch(d["task_id"], d["attempt_id"], writer_token=writer, outcome=outcome)
            return True

    def _settle_startup_refusal(self, d: dict[str, Any]) -> bool:
        # Deliver the owned wait before interpreting an absent durable receipt.
        # Otherwise a fast failed bootstrap can be observed between poll() and
        # the loop's trailing reap, spuriously placing the Task on hold.
        own = self.children.get(d["attempt_id"])
        if own is not None:
            if own.poll() is None or not self.reap_preparation(d["attempt_id"], own):
                return False
        lease = self.host.linked(d["attempt_id"])
        if lease is None:
            return False
        lineage = {k: d[k] for k in ("task_id", "attempt_id", "run_id")}
        lineage["dispatch_digest"] = d["digest"]
        with self.host.startup_refusal_fence(lease["key"], self.resource_scope, lineage) as proof:
            if proof is None:
                if lease["state"] in {"released", "quarantined"}:
                    own = self.children.get(d["attempt_id"])
                    preparation = __import__("json").loads(lease["prep"]) if lease["prep"] else None
                    if (own is not None and own.poll() is None) or (preparation is not None and alive(preparation)):
                        return False  # A live bootstrap's transient marker is not an unknown-end observation.
                    observation = self._admission_for(d).observe_startup_unknown(d["attempt_id"], d["digest"])
                    if observation is not None:
                        row = self._admission_for(d).required(d["attempt_id"], d["digest"])
                        self.store.finish_dispatch(
                            d["task_id"], d["attempt_id"], writer_token=row["writer_token"] or "", outcome=observation
                        )
                        return True
                return False
            from .dispatch_process import read_json

            diagnostic = None
            path = Path(self.registry.get_run(d["run_id"])["run_dir"]) / (
                "personal-startup-" + proof["owner"]["nonce"] + ".json"
            )
            if path.exists():
                candidate = read_json(path, 4096)
                if (
                    all(candidate.get(k) == lineage[k] for k in ("task_id", "attempt_id", "run_id", "dispatch_digest"))
                    and candidate.get("nonce") == proof["owner"]["nonce"]
                    and candidate.get("pid") == proof["wait"]["details"]["pid"]
                    and isinstance(candidate.get("primary"), dict)
                    and isinstance(candidate["primary"].get("code"), str)
                ):
                    diagnostic = candidate
                else:
                    raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            # Same Personal writer fence as start/cancel: a committed cancel
            # intent cannot be missed between reading it and Core finalization.
            with self.store.transaction() as conn:
                task = self.store._task_row(conn, d["task_id"])
                if (
                    task["state"] == "cancel_requested"
                    or conn.execute(
                        "SELECT 1 FROM task_events WHERE task_id=? AND kind='cancel_intent' LIMIT 1", (d["task_id"],)
                    ).fetchone()
                    is not None
                ):
                    self._admission_for(d).cancel(d["document"])
                outcome = self._admission_for(d).settle_startup_refusal(d["attempt_id"], d["digest"], proof, diagnostic)
            if outcome is None:
                return False
            self.fault("startup_refusal_after_core_commit")
            row = self._admission_for(d).required(d["attempt_id"], d["digest"])
            writer = row["writer_token"]
            self._adopt_control(d, writer)
            self.store.finish_dispatch(d["task_id"], d["attempt_id"], writer_token=writer, outcome=outcome)
            return True

    def _cancel_unprepared(self, task_id: str) -> None:
        lease = self.host.personal_candidate(self.resource_scope, task_id)
        if lease is not None:
            self.host.cancel_wait(lease["key"])
        self.store.finish_unprepared_cancel(task_id)

    def _spawn(self, d: dict[str, Any], *, recover_only: bool = False) -> None:
        if not recover_only and not self._start_enabled():
            return
        row = self._admission_for(d).view(d["attempt_id"], d["digest"])
        if row is None or row["outcome"] is not None:
            return
        if row["supervisor_identity"] and alive(row["supervisor_identity"]):
            return
        own = self.children.get(d["attempt_id"])
        if own is not None:
            if own.poll() is not None:
                self.reap_preparation(d["attempt_id"], own)
            return
        task = self.store.task(d["task_id"])
        if task["state"] in TERMINAL or (task["effect_hold_refs"] and not recover_only):
            return
        if recover_only and row["child_identity"] is None:
            return
        lease = self._resource_for(d)
        if lease is None or (not recover_only and lease["state"] != "reserved"):
            return
        if not recover_only and lease["prep"] is not None:
            return  # Existing preparation must reconcile; end is never a new launch grant.
        run = self.registry.get_run(d["run_id"])
        run_dir = Path(run["run_dir"])
        nonce = new_id()
        cmd = [
            sys.executable,
            "-m",
            "spl.personal.dispatch_worker",
            "supervise",
            "--home",
            str(self.store.home),
            "--task-id",
            d["task_id"],
            "--attempt-id",
            d["attempt_id"],
            "--nonce",
            nonce,
            "--reserve-bytes",
            str(self.store.reserve_bytes),
        ]
        if recover_only:
            cmd.append("--observe-only")
        # Cleanup remains inside the same Host gate, including lost bind ACK.
        # The owned supervisor cannot start a Core child while this gate is held.
        owner = {"task_id": d["task_id"], "attempt_id": d["attempt_id"], "run_id": d["run_id"], "nonce": nonce}
        launch_env = child_environment(run_dir / "tmp", self.host.binding())
        launch_env["SPL_PERSONAL_DISPATCH_BINDING"] = canonical(
            {
                "schema_version": 1,
                "home": str(self.store.home),
                "scope": d["document"]["scope"],
                **owner,
                "dispatch_digest": d["digest"],
                "host": self.host.binding(),
            }
        ).decode()
        with self.host.start_fence(
            lease["key"], preparation=True, observe_only=recover_only, preparation_owner=None if recover_only else owner
        ) as bind_preparation:
            child = None
            stage = "popen"
            try:
                child = subprocess.Popen(
                    cmd,
                    cwd=run_dir,
                    env=launch_env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                self.children[d["attempt_id"]] = child
                if not recover_only:
                    bind_preparation.record("created", {"pid": child.pid})
                stage = "identity"
                until = time.monotonic() + 1
                observations = 0
                while True:
                    observations += 1
                    try:
                        witness = process_identity(child.pid, nonce)
                        break
                    except PersonalError as exc:
                        if (
                            exc.code != ErrorCode.PROCESS_UNCERTAIN
                            or child.poll() is not None
                            or time.monotonic() >= until
                        ):
                            raise
                        time.sleep(0.01)
                stage = "bind"
                bind_preparation(witness)
                if not recover_only:
                    bind_preparation.record("bound", {"pid": child.pid, "observations": observations})
            except BaseException as primary:
                diagnostic = {
                    "stage": stage,
                    "primary": getattr(getattr(primary, "code", None), "value", type(primary).__name__),
                    "end": "unknown",
                    "cleanup_errors": [],
                    "gate_held": True,
                }
                if child is None and stage == "popen" and isinstance(primary, OSError):
                    diagnostic["end"] = "no_child"
                elif child is not None:
                    diagnostic["pid"] = child.pid
                    try:
                        # Popen owns the unreaped child; never kill an adopted PID.
                        if child.poll() is None:
                            child.kill()
                        diagnostic["returncode"] = child.wait(timeout=3)
                        if not recover_only:
                            diagnostic["end"] = "owned_preparation_wait"
                    except (OSError, subprocess.SubprocessError) as cleanup:
                        diagnostic["cleanup_errors"].append(type(cleanup).__name__)
                if not recover_only:
                    try:
                        bind_preparation.record("failed", diagnostic)
                        if diagnostic["end"] == "owned_preparation_wait":
                            self.children.pop(d["attempt_id"], None)
                    except (OSError, RuntimeError, PersonalError, sqlite3.Error) as receipt_error:
                        primary.add_note("preparation_receipt_write_failed:" + type(receipt_error).__name__)
                raise

    def preparation_session_recovery(self, task_id: str, *, checkpoint_id: str | None = None) -> dict[str, Any]:
        """Supported explicit, non-executing recovery of this exact dispatch lineage."""
        with self.lock:
            d = self.store.dispatch(task_id)
            if d is None or d["run_id"] is None:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            row = self._admission_for(d).view(d["attempt_id"], d["digest"])
            lease = self.host.linked(d["attempt_id"])
            if row is None or row["run_id"] != d["run_id"] or lease is None:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            lineage = {
                "task_id": task_id,
                "attempt_id": d["attempt_id"],
                "run_id": d["run_id"],
                "dispatch_digest": d["digest"],
            }
            if checkpoint_id is None:
                return self.host.checkpoint_preparation(lease["key"], lineage)
            return self.host.recover_preparation_session(lease["key"], checkpoint_id, lineage)

    def reconcile(self, task_id: str, *, allow_recovery: bool = False) -> dict[str, Any]:
        with self.lock:
            d = self.store.dispatch(task_id)
            if d is None:
                if self.store.task(task_id)["state"] == "cancel_requested":
                    self._cancel_unprepared(task_id)
                return self.view(task_id)
            if d["state"] == "retryable" and self.store.task(task_id)["state"] == "cancel_requested":
                self.store.cancel_safe_failure(task_id)
                return self.view(task_id)
            row = self._admission_for(d).view(d["attempt_id"], d["digest"])
            if row is None:
                if d["cancel_requested"]:
                    self.deliver(task_id)
                return self.view(task_id)
            if d["run_id"] is None:
                self.store.bind_dispatch(task_id, row["receipt"])
                d = self.store.dispatch(task_id) or d
            if d["cancel_requested"] and row["outcome"] is None:
                self._admission_for(d).cancel(d["document"])
                if self._settle_no_start(d):
                    return self.view(task_id)
            if row["outcome"] is None and d["result"] is None and self._settle_startup_refusal(d):
                return self.view(task_id)
            if row["outcome"] is None and d["result"] is None and self._recover_completed(d):
                return self.view(task_id)
            if row["outcome"] is not None and d["result"] is None:
                try:
                    self._adopt_control(d, row["writer_token"] or "")
                except PersonalError as exc:
                    if exc.code != ErrorCode.REVISION_CONFLICT:
                        raise
                    # The separately owned worker may have committed after our
                    # Core read. Recognize only that exact verified completion;
                    # a changed lineage, writer or outcome remains a conflict.
                    current = self.store.dispatch(task_id)
                    if (
                        current is not None
                        and all(current[key] == d[key] for key in ("attempt_id", "digest", "run_id", "epoch"))
                        and current["writer_token"] == (row["writer_token"] or "")
                        and current["result"] == row["outcome"]
                    ):
                        return self.view(task_id)
                    raise
                self.store.finish_dispatch(
                    task_id, d["attempt_id"], writer_token=row["writer_token"] or "", outcome=row["outcome"]
                )
            elif row["observation"] is not None and d["result"] is None:
                self.store.finish_dispatch(
                    task_id, d["attempt_id"], writer_token=row["writer_token"] or "", outcome=row["observation"]
                )
                if allow_recovery:
                    self._spawn(d, recover_only=True)
            if d["cancel_requested"] and row["outcome"] is None:
                self._admission_for(d).cancel(d["document"])
            return self.view(task_id)

    def cancel(self, task_id: str, expected_revision: int) -> dict[str, Any]:
        task = self.store.request_cancel(task_id, expected_revision=expected_revision)
        if task["state"] in TERMINAL:
            return self.view(task_id)
        d = self.store.dispatch(task_id)
        if d is None:
            self._cancel_unprepared(task_id)
        elif d["state"] == "retryable":
            self.store.cancel_safe_failure(task_id)
        elif d["result"] is None:
            receipt = self._admission_for(d).cancel(d["document"])
            self.store.bind_dispatch(task_id, receipt)
            if not self._settle_no_start(self.store.dispatch(task_id) or d):
                self._spawn(self.store.dispatch(task_id) or d)
        return self.view(task_id)

    def view(self, task_id: str) -> dict[str, Any]:
        task = self.store.task(task_id)
        d = self.store.dispatch(task_id)
        qualified = self.profile["tool_digest"] in task["context"]["tool_digests"]
        reason = task["reason"] if qualified else "dispatch_profile_not_admitted"
        authorized = False
        if qualified:
            try:
                self.store.profile(self.profile_digest)
                with self.store.transaction() as conn:
                    gates = conn.execute("SELECT enabled,paused FROM dispatch_control WHERE id=1").fetchone()
                authorized = bool(gates[0] and not gates[1])
                if not authorized:
                    reason = "execution_gate_closed"
            except PersonalError as exc:
                reason = exc.code.value
        lifecycle = self.host.lifecycle()
        if not lifecycle["execution_enabled"] or lifecycle["queue_paused"]:
            authorized = False
            reason = "execution_disabled" if not lifecycle["execution_enabled"] else "queue_paused"
        if d is None:
            waiting = self.host.personal_candidate(self.resource_scope, task_id)
            if waiting and waiting["state"] in {"queued", "expired"}:
                reason = waiting["reason"]
        actions = []
        if not task["effect_hold_refs"]:
            if task["state"] == "queued" and authorized and d is None:
                actions.append("dispatch")
            elif task["state"] in {"queued", "waiting_resources"} and authorized and d and d["result"] is None:
                lease = self.host.linked(d["attempt_id"])
                if lease and lease["state"] == "expired" and lease["no_start_proven"]:
                    actions.append("dispatch")  # Explicit renewal keeps the same compute identity.
                    reason = lease["reason"]
            if task["state"] == "waiting_resources" and authorized and d and d["state"] == "retryable":
                actions.append("retry")
        if task["state"] not in TERMINAL and task["state"] != "cancel_requested":
            actions.append("cancel")
        if d or task["state"] == "cancel_requested":
            actions.append("reconcile")
        result = d["result"] if d else None
        if result and result["status"] == "succeeded":
            try:
                if canonical(result["value"]) != self.store.read_artifact(result["artifact"]["id"]):
                    raise PersonalError(ErrorCode.RESULT_INVALID)
            except (PersonalError, OSError):
                result = None
                reason = "artifact_unavailable"
        return {
            "task": task,
            "execution": {
                "capability_version": 1,
                "profile_digest": self.profile_digest,
                "qualified_task": qualified,
                "state": task["state"],
                "reason": reason,
                "allowed_actions": actions,
                "attempt_id": d["attempt_id"] if d else None,
                "run_id": d["run_id"] if d else None,
                "dispatch_state": d["state"] if d else None,
                "result": result,
            },
            "execution_reason": reason,
        }

    def close(self) -> None:
        from .shutdown86 import scope, remaining

        with scope(time.monotonic() + 24):
            return self._close86()

    def _close86(self):
        from .shutdown86 import remaining

        self.stop.set()
        errors = []
        if self.thread:
            self.thread.join(timeout=remaining(6))
            if self.thread.is_alive():
                errors.append(RuntimeError("dispatch_controller_end_unknown"))
        until = time.monotonic() + remaining(18)
        for attempt_id, child in list(self.children.items()):
            try:
                child.wait(timeout=max(0, until - time.monotonic()))
                if not self.reap_preparation(attempt_id, child):
                    errors.append(RuntimeError("preparation_wait_receipt_unknown:" + attempt_id))
            except BaseException as exc:
                errors.append(exc)
        if errors:
            raise BaseExceptionGroup("Dispatch incomplete; durable holds retained", errors)

    def reap_preparation(self, attempt_id: str, child: subprocess.Popen[bytes]) -> bool:
        returncode = child.wait(timeout=0)
        try:
            self.host.record_preparation_wait(attempt_id, child.pid, returncode)
            # The positive parent wait is one fact, not a tree-END shortcut.
            # Consume it through the existing witness/descendant reconciliation
            # before dependent cleanup I/O is admitted during shutdown.
            self.host.reconcile()
        except (OSError, RuntimeError, sqlite3.Error, PersonalError) as exc:
            # Keep this same owned Popen for a later receipt retry. A journal
            # failure must not stop draining other children or kill the scanner.
            self.scan_error = "preparation_wait_receipt:" + type(exc).__name__
            return False
        self.children.pop(attempt_id, None)
        return True


def publish_result(store: DispatchStore, task_id: str, value: Any) -> dict[str, Any]:
    raw = canonical(value)
    hashed = __import__("hashlib").sha256(raw).hexdigest()
    with store.transaction() as conn:
        prior = conn.execute(
            "SELECT a.id FROM artifacts a JOIN artifact_roots r ON r.artifact_id=a.id WHERE r.kind='task_output' AND r.root_id=? AND a.state='ready' AND a.expected_hash=?",
            (task_id, hashed),
        ).fetchone()
    if prior:
        return store.artifact(prior[0])
    return store.upload(
        io.BytesIO(raw),
        sha256=hashed,
        size=len(raw),
        media_type="application/json",
        scope="task_output",
        task_id=task_id,
    )
