"""Production Solution runtime from a canonical trusted preparation, not a DTO.

Reuses ActualAdapter's strict policy, external deadline and positive END. Fixed
owner probes retain their historical factory and cannot qualify a Solution.
"""

import copy
import json
import time
from pathlib import Path
from .validation import digest, canonical, new_id
from .database import encode, decode
from .errors import PersonalError, ErrorCode
from .sandbox_adapter12 import checked_profile, BackendError, FAMILY, OwnedUnixTransport
from .qualification_actual81 import ActualAdapter, FixedRuntime, FixedQualification, WatchdogTransport
from .qualification_attempts12 import QualificationAttempts, TERMINAL
from .solution_lifecycle85 import KIND
from .solution_registration85 import checked as checked_registrations


class SolutionWatchdog(WatchdogTransport):
    def call(self, op, binding, cid, *, body_witness=None, budget_ms=None, body_context=None):
        if op not in {"arm", "go", "stop", "status", "retire", "quiesce", "ready83", "body100"}:
            raise BackendError("closed_watchdog_operation")
        request = dict(binding=binding, container_id=cid)
        limit = 131072
        transport = self
        reply_deadline = None
        if op == "body100":
            from .body_witness100 import expectation, MAX_BUDGET_MS

            try:
                expectation(body_witness)
            except Exception:
                raise BackendError("body100_expectation") from None
            if (
                type(budget_ms) is not int
                or not 1 <= budget_ms <= MAX_BUDGET_MS
                or self.deadline is None
                or time.monotonic() >= self.deadline
            ):
                raise BackendError("body100_deadline")
            request.update(body_witness=body_witness, budget_ms=budget_ms)
            limit = 16384
            reply_deadline = min(self.deadline, time.monotonic() + budget_ms / 1000)
            transport = copy.copy(self)
            transport.deadline = reply_deadline
        elif body_witness is not None or budget_ms is not None or body_context is not None:
            raise BackendError("closed_watchdog_request")
        status, raw = transport.request("POST", "/v1.47/" + op, canonical(request), limit)
        from .validation import loads

        if op == "body100":
            from .body_witness100 import loads as body_loads

            try:
                out = body_loads(raw, limit)
            except Exception as exc:
                error = BackendError("body100_receipt")
                error.diagnostics = (
                    dict(
                        stage=getattr(exc, "stage", "receipt"),
                        state=getattr(exc, "state", "INVALID_DATA"),
                        code=getattr(exc, "code", "wire_json"),
                    ),
                )
                raise error from None
        else:
            out = loads(raw, max_bytes=limit)
        if op == "body100" and time.monotonic() >= reply_deadline:
            raise BackendError("body100_deadline")
        if status != 200:
            error = BackendError(
                "solution_watchdog_refused", unknown=op in {"go", "stop", "retire", "quiesce"}, partial=raw
            )
            error.diagnostics = (dict(stage="solution_watchdog", operation=op, status=status, response=out),)
            raise error
        if op != "body100" and (
            out.get("scope") != "SOLUTION_RUNTIME85"
            or out.get("ready") is not False
            or out.get("binding") != binding
            or out.get("container_id") != cid
        ):
            raise BackendError("solution_watchdog_binding")
        if op == "body100":
            from .body_witness100 import validate

            try:
                validate(out, binding=binding, cid=cid, ex=body_witness, context=body_context)
            except Exception as exc:
                error = BackendError("body100_receipt")
                error.diagnostics = (
                    dict(
                        stage=getattr(exc, "stage", "receipt"),
                        state=getattr(exc, "state", "INVALID_DATA"),
                        code=getattr(exc, "code", "receipt_structure"),
                    ),
                )
                raise error from None
            if time.monotonic() >= reply_deadline:
                raise BackendError("body100_deadline")
        return out


class SolutionAdapter(ActualAdapter):
    def labels(self, attempt):
        return dict(super().labels(attempt), **{"splime.sol85.registration": self.enrolment["registration"]["digest"]})

    def specification(self, attempt, cases):
        value = super().specification(attempt, cases)
        value["Entrypoint"] = ["/opt/python/bin/python3.13", "-I", "-B", "-m", "spl.personal.solution_guest85"]
        return value

    def guard(self, attempt, *, cleanup=False):
        if not hasattr(self, "controller"):
            raise BackendError("solution_controller_missing")
        if getattr(self.controller, "_end_only", False) and not cleanup:
            raise BackendError("solution_end_only_no_GO")
        from .qualification_budget81 import check

        check(self.controller, attempt, cleanup=cleanup)
        self.controller.runtime.require_current(cleanup=cleanup)
        if not cleanup:
            from .preparation_accounting74 import check_safety82

            check_safety82(self.controller.environment.session.driver)

    def create(self, attempt, cases, notify):
        # Exact current sources and host grants before permission; no candidate import.
        self.controller.runtime.require_solution(
            self.controller.service.solutions.get(attempt["solution_ref"]["id"], attempt["solution_ref"]["revision"])[
                "manifest"
            ]
        )
        return super().create(attempt, cases, notify)


class SolutionRuntime(FixedRuntime):
    evidence_kind = KIND

    def __init__(self, adapter, enrolment, infrastructure, environment):
        super().__init__(adapter, enrolment, infrastructure)
        self.environment = environment

    def identity(self):
        value = super().identity()
        value["evidence_kind"] = KIND
        return value

    def require_current(self, *, cleanup=False):
        d = self.environment.session.driver
        if (
            d is None
            or d.host.authority_id != self.enrolment["authority_id"]
            or d.plan["generation"] != self.enrolment["generation"]
            or digest(self.enrolment) != self.enrolment_digest
        ):
            raise BackendError("solution_environment_changed")
        from spl.daemon.scoped_campaign11 import reader

        with reader(d.host.root / "host.sqlite3") as c:
            authority = c.execute("SELECT * FROM authority WHERE id=1").fetchone()
            if (
                not authority
                or not authority["active"]
                or authority["authority_id"] != d.host.authority_id
                or authority["epoch"] != d.host.epoch
            ):
                raise BackendError("solution_authority_changed", unknown=cleanup)
            for kind, key in self.infrastructure["keys"].items():
                r = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
                if (
                    r is None
                    or r["digest"] != self.infrastructure["allocations"][kind]
                    or r["state"] not in {"reserved", "active"}
                    or r["uncertainty"] is not None
                ):
                    raise BackendError("solution_environment_unavailable", unknown=cleanup)
            saved = [
                json.loads(r[0])
                for r in c.execute(
                    "SELECT body FROM preparation_events WHERE allocation=?", (self.infrastructure["keys"]["process"],)
                )
            ]
            if not any(
                r.get("step") == "solution85_enrolment"
                and r.get("state") == "observed"
                and r.get("receipt") == self.enrolment
                for r in saved
            ):
                raise BackendError("solution_enrolment_missing")
            if not cleanup:
                # A retained VM/storage is not a live Engine. Receipts are committed by
                # Host after physical reconciliation, and apply to every registration on
                # this exact parent/Engine, including other client owners.
                for row in c.execute("SELECT body FROM physical_reconciliations"):
                    body = json.loads(row[0])
                    rt = body.get("runtime") or {}
                    infra = rt.get("infrastructure") or {}
                    if (
                        body.get("kind") != "sandbox12_qualified_runtime_end_and_cleanup"
                        or infra.get("authority_id") != self.infrastructure["authority_id"]
                        or infra.get("generation") != self.infrastructure["generation"]
                        or infra.get("keys") != self.infrastructure["keys"]
                        or infra.get("allocations") != self.infrastructure["allocations"]
                    ):
                        continue
                    profile = rt.get("profile") or {}
                    if any(
                        profile.get(k) != self.profile.get(k) for k in ("daemon_id", "generation", "preparation_digest")
                    ):
                        continue
                    end = (body.get("receipt") or {}).get("end") or {}
                    engine = (end.get("guest_authority") or {}).get("Engine_end") or {}
                    if engine.get("pidfd_ended") is True and engine.get("descendants_ended") is True:
                        raise BackendError("solution_engine_ended")

    def require_solution(self, doc, *, connection=None):
        r = self.enrolment["registration"]
        m = doc["manifest"]
        s = self.environment.service
        if (
            doc["digest"] != r["manifest_digest"]
            or doc["solution"]["id"] != r["solution_ref"]["id"]
            or doc["solution"]["revision"] != r["solution_ref"]["revision"]
            or doc["owner_id"] != self.owner_id
            or doc["installation_id"] != self.installation_id
        ):
            raise BackendError("solution_not_prepared")
        # Ref checks are pure registry/SQLite metadata, never imports or probes.
        s.solutions._validate_manifest(m, connection=connection)
        if m["core_refs"] != [r["core_ref"]] or [d["digest"] for d in m["dependencies"]] != r["dependency_digests"]:
            raise BackendError("solution_dependencies_changed")
        source = s.registry.store.opaque_source(r["core_ref"]["version_id"])
        if source["source_sha256"] != r["source_sha256"]:
            raise BackendError("solution_source_substitution")
        return r


class SolutionEnvironment:
    def __init__(self, service, session, base_profile, setup_receipt):
        from .preparation_service73 import PreparationSession
        from .preparation_bridge73 import control_root, NativeCommands
        from .qualification_profile82 import checked, validate_config

        if (
            type(session) is not PreparationSession
            or session.driver is None
            or type(session.commands) is not NativeCommands
            or session.commands.controlled is not False
        ):
            raise BackendError("solution_preparation_handle_required")
        d = session.driver
        p = checked_profile(base_profile)
        g = d.plan["generation"]
        gc = setup_receipt.get("config", {})
        if (
            g not in {"prep85a", "prep85b", "prep85c"}
            or d.host.authority_id != service.host.authority_id
            or d.readback()["steps"].get("materialize_image") != "observed"
            or gc.get("generation") != g
            or gc.get("scope") != "SOLUTION_RUNTIME85"
            or gc.get("plan_digest") != d.identity["plan_digest"]
            or gc.get("image") != p["image"]
            or gc.get("daemon_id") != p["daemon_id"]
            or gc.get("profile_generation") != p["generation"]
            or gc.get("source_sha256") != d.plan["inputs"]["guest_bootstrap81.py"]["sha256"]
        ):
            raise BackendError("solution_preparation_identity")
        registrations = checked_registrations(gc.get("solutions85"))
        if digest(registrations) != gc.get("solutions85_digest"):
            raise BackendError("solution_registration_changed")
        if digest(registrations) != d.plan["inputs"]["solutions85.json"]["sha256"]:
            raise BackendError("solution_unplanned_registration")
        validate_config(gc, checked(gc.get("engine_profile82"), g))
        expected = d.backend.ssh(
            d,
            [
                "sudo",
                "-n",
                "/usr/bin/python3",
                "/opt/splime-inputs/" + g + "/inputs/guest_bootstrap81.py",
                "setup",
                g,
                d.identity["plan_digest"],
            ],
        )

        def saved(e):
            r = e.get("receipt") or {}
            if (
                not e.get("step", "").startswith("command_result:")
                or e.get("state") != "observed"
                or r.get("step") != "bootstrap85_setup"
                or r.get("primary") is not None
                or r.get("exit_code") != 0
                or r.get("process_waited") is not True
                or r.get("pipes_closed") is not True
                or r.get("argv") != expected
                or r.get("identity") != d.identity
                or r.get("task_id") != d.backend.rights.task_id
                or r.get("grant_id") != d.backend.rights.grant_id
            ):
                return False
            try:
                import base64
                import hashlib

                out = r["output"]
                stdout = out["stdout"]
                raw = base64.b64decode(stdout["base64"], validate=True)
                return (
                    out["capture_complete"] is True
                    and out["truncated"] is False
                    and len(raw) == stdout["retained_bytes"]
                    and hashlib.sha256(raw).hexdigest() == stdout["retained_sha256"]
                    and raw.decode() == stdout["text"]
                    and json.loads(raw) == setup_receipt
                )
            except (KeyError, TypeError, ValueError, UnicodeError):
                return False

        with d.host.transaction() as c:
            events = d._rows(c)
        if not any(saved(e) for e in events):
            raise BackendError("solution_setup_receipt_not_canonical")
        self.service = service
        self.session = session
        self.runtimes = {}
        self.setup_receipt = copy.deepcopy(setup_receipt)
        for registration in registrations["registrations"]:
            if (registration["installation_id"], registration["owner_id"]) != (
                service.store.installation_id,
                service.store.owner_id,
            ):
                continue
            profile = copy.deepcopy(p)
            profile.update(
                input_volume=registration["input_volume"],
                manifest_digest=registration["manifest_digest"],
                dependency_digests=registration["dependency_digests"],
            )
            profile = checked_profile(profile)
            binding = copy.deepcopy(d.runtime.infrastructure)
            binding.update(profile_digest=digest(profile), evidence_kind=KIND)
            receipt = dict(
                scope="SOLUTION_RUNTIME85",
                ready=False,
                authority_id=d.host.authority_id,
                installation_id=service.store.installation_id,
                owner_id=service.store.owner_id,
                generation=g,
                parents=binding["allocations"],
                profile=profile,
                profile_digest=digest(profile),
                manifest_digest=registration["manifest_digest"],
                registration=registration,
                guest=copy.deepcopy(setup_receipt),
                guest_caps=dict(
                    memory_bytes=256 << 20,
                    cpu_millicores=500,
                    pids=16,
                    tmp_bytes=16 << 20,
                    output_bytes=65536,
                    simultaneous=1,
                    control_bytes=256 << 20,
                ),
            )
            prefix = Path(control_root(d))
            adapter = SolutionAdapter(profile, OwnedUnixTransport(prefix), SolutionWatchdog(prefix), receipt)
            runtime = SolutionRuntime(adapter, receipt, binding, self)
            with d.host.transaction() as c:
                # Runtime and client ownership originate only at this canonical live factory.
                for kind, key in binding["keys"].items():
                    row = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
                    if (
                        not row
                        or row["digest"] != binding["allocations"][kind]
                        or row["state"] not in {"reserved", "active"}
                        or row["uncertainty"] is not None
                    ):
                        raise BackendError("solution_parent_unavailable")
                ordinal = c.execute(
                    "SELECT coalesce(max(ordinal),0)+1 FROM preparation_events WHERE allocation=?",
                    (binding["keys"]["process"],),
                ).fetchone()[0]
                c.execute(
                    "INSERT INTO preparation_events VALUES(?,?,?)",
                    (
                        binding["keys"]["process"],
                        ordinal,
                        json.dumps(
                            dict(
                                kind="solution85_enrolment",
                                step="solution85_enrolment",
                                state="observed",
                                receipt=receipt,
                            )
                        ),
                    ),
                )
            self.runtimes[registration["manifest_digest"]] = runtime
        if not self.runtimes:
            raise BackendError("solution_no_owned_registered_inputs")

    def for_ref(self, ref):
        runtime = self.runtimes.get(ref["digest"])
        if runtime is None or runtime.enrolment["registration"]["solution_ref"] != ref:
            raise BackendError("solution_unprepared")
        return runtime


class SolutionAttempts(FixedQualification):
    def __init__(self, service, environment):
        self.environment = environment
        super().__init__(service, next(iter(environment.runtimes.values())))
        for r in environment.runtimes.values():
            r.adapter.controller = self

    def _select(self, ref):
        self.runtime = self.environment.for_ref(ref)

    def create(self, value):
        with self.lock:
            req = self.q.get_request(value["request_id"])["request"]
            self._select(req["solution_ref"])
            return super().create(value)

    def _command(self, entity, value, action):
        with self.store.transaction() as c:
            doc = self._owned(c, entity)
        self._select(doc["solution_ref"])
        return super()._command(entity, value, action)

    def _blockers(self, doc, request, sol, *, connection=None):
        try:
            self.runtime.require_solution(sol, connection=connection)
            if self.runtime.identity() != doc["runtime"]:
                raise BackendError("solution_runtime_changed")
            intent = request["backend_intent"]
            if intent != dict(kind="desired", family=FAMILY, profile_digest=doc["profile_digest"]):
                raise BackendError("backend_not_exactly_selected")
            return []
        except BackendError as e:
            return [e.code]

    def _pass_verdict(self):
        return "PASS_SOLUTION_TESTS"

    def get(self, entity):
        out = QualificationAttempts.get(self, entity)
        out["scope"] = "SOLUTION_TESTS85"
        out["capabilities"] = dict(test=True, approve=False, run=False)
        return out

    def finalize(self, entity, value):
        answer = super().finalize(entity, value)
        h = self.get(entity)["observation"]
        if (
            h["state"] == "completed"
            and h.get("verdict") == self._pass_verdict()
            and not self.get(entity)["attempt"].get("execution85")
        ):
            self.service.solution_lifecycle.tested(entity)
        return answer

    def _execution(self, c, request_id):
        r = c.execute("SELECT body FROM solution12_executions WHERE request_id=?", (request_id,)).fetchone()
        return decode(r[0]) if r else None

    def _refs(self, c, request_id, *, launch=False):
        req, sol, suite = super()._refs(c, request_id, launch=launch)
        ex = self._execution(c, request_id)
        if ex:
            if ex["solution_ref"] != req["solution_ref"] or ex["suite_ref"] != req["suite_ref"]:
                raise BackendError("solution_execution_binding_changed")
            suite = copy.deepcopy(suite)
            suite["cases"] = [
                dict(
                    id=ex["case_id"],
                    name="Explicit approved Solution execution",
                    input=ex["arguments"],
                    expected=dict(kind="success", output=ex["expected_output"]),
                )
            ]
        return req, sol, suite

    def _decorate(self, doc, request, sol, suite, *, connection=None):
        ex = self._execution(connection, request["id"])
        if ex:
            row = self.service.solution_execution._admission(connection, ex["task_id"])
            self.service.solution_execution._execution_identity(connection, ex, request)
            if doc["id"] != ex["attempt_id"] or doc["request_id"] != ex["request_id"]:
                raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
            snapshot = decode(row["snapshot"])
            doc["task_key"] = row["key"]
            doc["ordinary_snapshot85"] = snapshot
            doc["execution85"] = ex
            doc["request_digest"] = digest(dict(request=request, execution=ex))
        return doc

    def _valid_result(self, doc, sol, case, value):
        if not doc.get("execution85"):
            return super()._valid_result(doc, sol, case, value)
        from jsonschema import Draft202012Validator
        from referencing import Registry
        from .validation import schema

        return Draft202012Validator(
            {**sol["manifest"]["output_schema"], "$defs": schema()["$defs"]}, registry=Registry()
        ).is_valid(value) and canonical(value) == canonical(doc["execution85"]["expected_output"])

    def _task(self, doc, sol):
        ex = doc.get("execution85")
        if ex is None:
            return super()._task(doc, sol)
        tid = ex["task_id"]
        self.service.solution_execution.guard(tid)
        self._event(
            doc["id"], "task_bound", task_id=tid, task_snapshot=doc["ordinary_snapshot85"], ordinary_task85=True
        )
        self._fund(doc, tid)
        t = self.store.task(tid)
        if t["state"] != "running":
            self.store.transition(
                tid,
                expected_revision=t["revision"],
                state="running",
                reason="approved_solution85",
                proof=dict(kind="start_guards", digest=doc["digest"]),
            )
        return tid

    def _revalidate(self, doc, task_id):
        super()._revalidate(doc, task_id)
        if doc.get("execution85"):
            self.service.solution_execution.guard(task_id)

    def _settle(self, doc, active_ms, terminal, *, never_started=False):
        if doc.get("execution85") and terminal == "succeeded":
            self.service.solution_execution.publish(doc)
        return super()._settle(doc, active_ms, terminal, never_started=never_started)

    def _reconcile_terminal85(self, doc, terminal):
        if not doc.get("execution85"):
            raise BackendError("solution_reconciliation_scope")
        h = self.get(doc["id"])["observation"]
        tid = doc["execution85"]["task_id"]
        with self.store.transaction() as c:
            self.service.solution_execution._execution_identity(c, doc["execution85"], task_id=tid)
        receipt = h.get("cleanup_receipt") or {}
        deferred = (
            h.get("storage_retained_by_parent") is True
            and receipt.get("removed") is False
            and receipt.get("deferred_to_parent") == doc["runtime"]["infrastructure"]
        )
        removed = (
            set(receipt) == {"removed", "container_id", "end"}
            and receipt.get("removed") is True
            and h.get("removed") is True
        )
        if (
            not h.get("end")
            or not (removed or deferred and set(receipt) == {"removed", "container_id", "end", "deferred_to_parent"})
            or receipt.get("end") != h["end"]
            or receipt.get("container_id") != h.get("container_id")
            or terminal not in {"cancelled", "failed", "succeeded"}
            or terminal == "succeeded"
            and (h.get("first_error") or h.get("cleanup_errors"))
        ):
            raise BackendError("solution_reconciliation_end_unknown", unknown=True)
        from spl.daemon.scoped_campaign11 import reader

        with reader(self.service.host.root / "host.sqlite3") as c:
            row = c.execute("SELECT *FROM allocations WHERE key=?", ("sandbox12:" + doc["id"],)).fetchone()
            saved = c.execute(
                "SELECT body FROM physical_reconciliations WHERE allocation=?", ("sandbox12:" + doc["id"],)
            ).fetchone()
            expected = dict(
                kind="sandbox12_qualified_runtime_end_and_cleanup",
                attempt_id=doc["id"],
                attempt_digest=doc["digest"],
                runtime=doc["runtime"],
                receipt=receipt,
                evidence_kind=doc["runtime"]["evidence_kind"],
            )
            if (
                row is None
                or row["state"] != "released"
                or row["uncertainty"] is not None
                or row["scope"] != "qualification12:" + doc["installation_id"]
                or row["link"] != doc["id"]
                or row["process"] is not None
                or row["prep"] is not None
                or saved is None
                or json.loads(saved[0]) != expected
            ):
                raise BackendError("solution_reconciliation_canonical_END_missing", unknown=True)
        end = receipt["end"]
        state = end.get("state") or {}
        cid = receipt["container_id"]
        if (
            end.get("kind") not in {"qualified_docker_pid_namespace_end", "owned_guest_cgroup_runtime_end81"}
            or end.get("container_id") != cid
            or end.get("binding") != self.runtime.adapter.binding(doc)
            or state.get("Running") is not False
            or state.get("Pid") != 0
            or state.get("Dead") is not False
        ):
            raise BackendError("solution_reconciliation_END_binding", unknown=True)
        if state.get("Status") != "created":
            self.runtime.adapter._proof(doc, cid, end.get("guest_authority"), engine_closed=deferred)
        elif deferred:
            raise BackendError("solution_reconciliation_created_deferred", unknown=True)
        proof = dict(
            kind="authoritative_reconciliation",
            digest=digest(dict(end=h["end"], cleanup=h.get("cleanup_receipt"), attempt=doc["digest"])),
        )
        t = self.store.task(tid)
        if t["state"] != "needs_review" and not (t["state"] == "cancel_requested" and terminal == "cancelled"):
            raise BackendError("solution_reconciliation_Task_state", unknown=True)
        for hold in t["effect_hold_refs"]:
            self.store.resolve_hold(hold, proof=proof)
        t = self.store.task(tid)
        if t["state"] == "needs_review":
            self.store.reconcile_task(tid, expected_revision=t["revision"], state=terminal, proof=proof)
        elif t["state"] == "cancel_requested" and terminal == "cancelled":
            self.store.transition(
                tid,
                expected_revision=t["revision"],
                state="cancelled",
                reason="solution85_proven_END_after_cancel",
                proof=dict(kind="proven_ended", digest=proof["digest"]),
            )
        else:
            raise BackendError("solution_reconciliation_Task_state", unknown=True)

    def _before_create(self, doc):
        from spl.daemon.solution_scope85 import reserve_container

        return reserve_container(self.service.host, doc)


from .qualification_actual81 import EndOnlyController


class SolutionEndOnly(EndOnlyController):
    """Existing registered Solution only; no create/arm/GO/funding capability."""

    def __init__(self, service, runtime, entity):
        if not isinstance(runtime, SolutionRuntime):
            raise BackendError("solution_existing_runtime_required")
        runtime.require_current(cleanup=True)
        self.environment = runtime.environment
        super().__init__(service, runtime, entity)
        doc = self.get(entity)["attempt"]
        if doc["runtime"] != runtime.identity() or doc["runtime"]["evidence_kind"] != KIND:
            raise BackendError("solution_existing_runtime_changed")

    _reconcile_terminal85 = SolutionAttempts._reconcile_terminal85


class _EndOnlyEngine95(OwnedUnixTransport):
    """Only read/retire the one original container; never create/start/exec."""

    def __init__(self, prefix, cid):
        super().__init__(prefix)
        self.cid = cid

    def request(self, method, path, body, limit):
        base = "/v1.47/containers/" + self.cid
        allowed = (
            method == "GET"
            and path
            in {
                "/v1.47/info",
                base + "/json",
                base + "/logs?stdout=1&stderr=0&timestamps=0",
                base + "/logs?stdout=0&stderr=1&timestamps=0",
            }
            or method == "DELETE"
            and path == base + "?v=0&force=0"
        )
        if not allowed:
            raise BackendError("solution_end_only_transport_no_GO")
        return super().request(method, path, body, limit)


class _SavedSolutionEndOnly95(SolutionEndOnly):
    def get(self, entity):
        out = super().get(entity)
        out["scope"] = "SOLUTION_END_ONLY85"
        out["capabilities"] = dict(test=False, approve=False, run=False)
        return out


class _EndOnlyWatchdog95(SolutionWatchdog):
    def __init__(self, prefix, binding, cid):
        super().__init__(prefix)
        self.saved_binding = copy.deepcopy(binding)
        self.cid = cid

    def request(self, method, path, body, limit):
        if method != "POST" or path not in {"/v1.47/" + op for op in ("status", "stop", "retire", "quiesce")}:
            raise BackendError("solution_end_only_watchdog_no_GO")
        try:
            value = json.loads(body)
        except (ValueError, TypeError):
            raise BackendError("solution_end_only_watchdog_binding") from None
        if value != dict(binding=self.saved_binding, container_id=self.cid):
            raise BackendError("solution_end_only_watchdog_binding")
        return super().request(method, path, body, limit)


def open_existing_solution_end_only95(service, session, entity):
    """Reconstruct ONE saved Solution for END on the currently owned authority.

    Trusted local composition only: no runtime DTO, new enrolment, readiness,
    Task, funding or GO. An owned NativeCommands PreparationSession supplies the
    old plan/prefix/rights (original or reconstructed with operation='cleanup');
    metadata-only readback sessions without commands are not accepted. Uncertain
    or foreign parents retain the existing refusal.
    The caller owns this new handle's close, never the service/session through it.
    """
    from types import SimpleNamespace
    from .preparation_service73 import PreparationSession
    from .preparation_bridge73 import control_root, NativeCommands
    from .qualification_attempts12 import QualificationAttempts

    q = None
    try:
        if (
            type(session) is not PreparationSession
            or session.driver is None
            or type(session.commands) is not NativeCommands
            or session.commands.controlled is not False
            or getattr(service, "_closed", False)
        ):
            raise BackendError("solution_end_only_session_required")
        d = session.driver
        if (d.host.root, d.host.authority_id, d.host.epoch) != (
            service.host.root,
            service.host.authority_id,
            service.host.epoch,
        ) or d.backend.rights.store.home != service.store.home:
            raise BackendError("solution_end_only_authority")
        d.backend.rights.check(d.plan, cleanup=True)
        with service.store.transaction() as c:
            doc = QualificationAttempts._owned(service.qualification_attempts, c, entity)
            if doc.get("digest") != digest({k: v for k, v in doc.items() if k != "digest"}):
                raise BackendError("solution_end_only_attempt_changed")
            if (doc["installation_id"], doc["owner_id"], doc["project_id"]) != (
                service.store.installation_id,
                service.store.owner_id,
                service.store.project_id,
            ):
                raise BackendError("solution_end_only_foreign_attempt")
            if doc.get("execution85"):
                ex = doc["execution85"]
                if (
                    ex["attempt_id"] != entity
                    or ex["request_id"] != doc["request_id"]
                    or ex["solution_ref"] != doc["solution_ref"]
                ):
                    raise BackendError("solution_end_only_execution_changed")
                service.solution_execution._execution_identity(c, ex)
            h = QualificationAttempts._head(service.qualification_attempts, c, entity)
        old = doc["runtime"]
        b = old["infrastructure"]
        p = old["profile"]
        cid = h.get("container_id")
        if old.get("evidence_kind") != KIND or not cid or h["state"] in TERMINAL:
            raise BackendError("solution_end_only_existing_active_attempt_required")
        # Reuse the canonical cleanup session, never a caller-selected socket/plan.
        if (
            p["preparation_digest"] != d.identity["plan_digest"]
            or digest(d.plan) != d.identity["plan_digest"]
            or d.identity["generation"] != b["generation"]
            or any(b[k] != d.binding[k] for k in ("authority_id", "scope", "generation", "keys", "allocations"))
        ):
            raise BackendError("solution_end_only_parent_binding")
        with service.host.transaction() as c:
            for kind, key in b["keys"].items():
                parent = c.execute("SELECT *FROM allocations WHERE key=?", (key,)).fetchone()
                if (
                    parent is None
                    or parent["digest"] != b["allocations"][kind]
                    or parent["scope"] != b["scope"]
                    or parent["link"] != b["generation"]
                    or parent["epoch"] != service.host.epoch
                    or parent["state"] not in {"reserved", "active"}
                    or parent["uncertainty"] is not None
                ):
                    raise BackendError("solution_end_only_parent_not_current")
            events = [
                json.loads(r[0])
                for r in c.execute("SELECT body FROM preparation_events WHERE allocation=?", (b["keys"]["process"],))
            ]
        matches = [
            e["receipt"]
            for e in events
            if e.get("step") == "solution85_enrolment"
            and e.get("state") == "observed"
            and digest(e.get("receipt")) == old["enrolment_digest"]
        ]
        if len(matches) != 1:
            raise BackendError("solution_end_only_enrolment_missing_or_ambiguous")
        e = matches[0]
        gc = e["guest"]["config"]
        registrations = checked_registrations(gc["solutions85"])
        registration = e["registration"]
        if (
            e["scope"] != "SOLUTION_RUNTIME85"
            or e["ready"] is not False
            or e["authority_id"] != service.host.authority_id
            or e["installation_id"] != service.store.installation_id
            or e["owner_id"] != service.store.owner_id
            or e["profile"] != p
            or e["profile_digest"] != digest(p)
            or e["generation"] != b["generation"]
            or e["parents"] != b["allocations"]
        ):
            raise BackendError("solution_end_only_enrolment_changed")
        if (
            gc["plan_digest"] != d.identity["plan_digest"]
            or gc["source_sha256"] != d.plan["inputs"]["guest_bootstrap81.py"]["sha256"]
            or digest(registrations) != gc["solutions85_digest"]
            or digest(registrations) != d.plan["inputs"]["solutions85.json"]["sha256"]
            or sum(r == registration for r in registrations["registrations"]) != 1
            or registration["solution_ref"] != doc["solution_ref"]
            or registration["manifest_digest"] != p["manifest_digest"]
            or registration["input_volume"] != p["input_volume"]
            or registration["dependency_digests"] != p["dependency_digests"]
        ):
            raise BackendError("solution_end_only_registration_changed")
        prefix = Path(control_root(d))
        transport = _EndOnlyEngine95(prefix, cid)
        # Adapter validates the persisted container id before either transport opens.
        a = SolutionAdapter(p, transport, None, e)
        a._id(cid)
        a.watchdog = _EndOnlyWatchdog95(prefix, a.binding(doc), cid)
        environment = SimpleNamespace(service=service, session=session)
        runtime = SolutionRuntime(a, e, b, environment)
        if runtime.identity() != old:
            raise BackendError("solution_end_only_runtime_changed")
        q = _SavedSolutionEndOnly95(service, runtime, entity)
        return q
    except BaseException as primary:
        if q is not None:
            try:
                q.close()
            except BaseException as cleanup:
                primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (type(cleanup).__name__,)
        raise
