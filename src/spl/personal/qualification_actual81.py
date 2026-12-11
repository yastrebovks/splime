"""Closed fixed-probe bootstrap composition on existing Task/Host/adapter.

No API/config/env selector. Public Solution execution stays unqualified. Actual
identity is derived from a live PreparationSession and exact pinned probe bytes.
"""

import copy
import json
import time
import os
import stat
from pathlib import Path
from .validation import digest, canonical
from .sandbox_adapter12 import (
    DockerSandboxAdapter,
    OwnedUnixTransport,
    BackendError,
    checked_profile,
    FAMILY,
    MASKED_PATHS,
    READONLY_PATHS,
)
from .qualification_attempts12 import QualificationAttempts
from .qualification_probe81 import SOURCE_SHA256, LEGACY_SOURCE_SHA256, INPUT_SCHEMA, OUTPUT_SCHEMA
from .qualification_probe83 import SOURCE_SHA256 as SOURCE83
from . import qualification_budget81 as budget

KIND = "ACTUAL_FIXED_BACKEND_PROBES81"


class WatchdogTransport(OwnedUnixTransport):
    def __init__(self, prefix):
        super().__init__(prefix)
        self.endpoint = prefix / "watchdog81.sock"

    def call(self, op, binding, cid):
        if op not in {"arm", "go", "stop", "status", "retire", "quiesce", "ready83"}:
            raise BackendError("closed_watchdog_operation")
        status, raw = self.request("POST", "/v1.47/" + op, canonical(dict(binding=binding, container_id=cid)), 131072)
        from .validation import loads

        out = loads(raw, max_bytes=131072)
        if status != 200:
            error = BackendError(
                "guest_watchdog_refused", unknown=op in {"go", "stop", "retire", "quiesce"}, partial=raw
            )
            error.diagnostics = (
                dict(
                    stage="guest_watchdog",
                    operation=op,
                    status=status,
                    response=out,
                    partial_base64=__import__("base64").b64encode(raw).decode(),
                ),
            )
            raise error
        if out.get("scope") != "FIXED_OWNER_BACKEND_PROBES81" or out.get("ready") is not False:
            raise BackendError("guest_watchdog_scope")
        if out.get("binding") != binding or out.get("container_id") != cid:
            raise BackendError("guest_watchdog_binding")
        return out


class ActualAdapter(DockerSandboxAdapter):
    def __init__(self, profile, transport, watchdog, enrolment):
        super().__init__(profile, transport)
        self.watchdog = watchdog
        self.enrolment = enrolment

    def guard(self, attempt, *, cleanup=False):
        if hasattr(self, "controller"):
            if getattr(self.controller, "_end_only", False) and not cleanup:
                raise BackendError("bootstrap81_reopened_end_only_no_GO")
            budget.check(self.controller, attempt, cleanup=cleanup)
            if not cleanup and getattr(self.controller, "_preparation82", None) is not None:
                from .preparation_accounting74 import check_safety82

                check_safety82(self.controller._preparation82.driver)

    def specification(self, attempt, cases):
        value = super().specification(attempt, cases)
        value["Entrypoint"] = ["/opt/python/bin/python3.13", "-I", "-B", "-m", "spl.personal.qualification_guest12"]
        # Do not depend on the daemon filtering absent default masked paths or
        # serializing an unspecified OOM flag. Request the complete strict policy
        # explicitly, then require its exact producer readback before payload GO.
        # Explicit private write ownership for the fixed non-root candidate.
        value["HostConfig"]["Tmpfs"] = {
            k: v + ",uid=65532,gid=65532,mode=0700" for k, v in value["HostConfig"]["Tmpfs"].items()
        }
        value["HostConfig"]["LogConfig"]["Config"]["compress"] = "false"
        value["HostConfig"].update(
            MaskedPaths=list(MASKED_PATHS), ReadonlyPaths=list(READONLY_PATHS), OomKillDisable=False
        )
        return value

    def preflight(self, attempt):
        # No physical action before the canonical Task exists. Full producer
        # checks execute again in create, inside its funded/Host start fence.
        if digest(self.profile) != attempt["profile_digest"]:
            raise BackendError("bootstrap81_profile_changed")
        return dict(binding=self.binding(attempt), profile_digest=digest(self.profile))

    def create(self, attempt, cases, notify):
        self.guard(attempt)
        DockerSandboxAdapter.preflight(self, attempt)

        def strict_created(kind, receipt):
            if kind == "validated" and hasattr(self, "controller"):
                raw = self.last_effective81
                self.controller._event(
                    attempt["id"],
                    "strict_created_policy82",
                    strict_created_policy82=dict(
                        container_id=receipt["container_id"],
                        binding=self.binding(attempt),
                        spec_digest=digest(self.specification(attempt, cases)),
                        projection=copy.deepcopy(self._strict_projection82[receipt["container_id"]]),
                    ),
                )
            notify(kind, receipt)

        return super().create(attempt, cases, strict_created)

    @staticmethod
    def _policy_projection82(raw):
        return copy.deepcopy({k: raw[k] for k in ("Config", "HostConfig", "Mounts")})

    def _ended_nullable_projection82(self, attempt, raw, value):
        # Engine27 serializes the optional false pointer as null both while
        # running and after exit. Normalize only against this exact server-owned
        # pre-GO snapshot; this is policy projection, never an END witness.
        state = raw.get("State") or {}
        if value.get("HostConfig", {}).get("OomKillDisable", "MISSING") is not None:
            return
        running = (
            state.get("Status") == "running"
            and state.get("Running") is True
            and type(state.get("Pid")) is int
            and state["Pid"] > 0
            and state.get("Dead") is False
        )
        exited = (
            state.get("Status") == "exited"
            and state.get("Running") is False
            and type(state.get("Pid")) is int
            and state["Pid"] == 0
            and state.get("Dead") is False
            and type(state.get("FinishedAt")) is str
            and state["FinishedAt"] not in {"", "0001-01-01T00:00:00Z"}
        )
        if not (running or exited) or not hasattr(self, "controller"):
            return
        h = self.controller.get(attempt["id"])["observation"]
        prior = h.get("strict_created_policy82") or {}
        if (
            h.get("start_ack") is not True
            or prior.get("container_id") != raw.get("Id")
            or prior.get("binding") != self.binding(attempt)
            or prior.get("spec_digest") != digest(self.specification(attempt, attempt["valid_cases"]))
            or prior.get("projection", {}).get("HostConfig", {}).get("OomKillDisable") is not False
        ):
            return
        candidate = copy.deepcopy(value)
        candidate["HostConfig"]["OomKillDisable"] = False
        if self._policy_projection82(candidate) != prior["projection"]:
            return
        if exited:
            status = self.watchdog.call("status", self.binding(attempt), raw["Id"])
            self._proof(attempt, raw["Id"], status.get("end_proof"))
        value["HostConfig"]["OomKillDisable"] = False
        if not h.get("nullable_projection83"):
            self.controller._event(
                attempt["id"],
                "nullable_projection83",
                nullable_projection83=dict(
                    raw_OomKillDisable=None,
                    normalized=False,
                    reason="Engine27_optional_false_pointer_exact_pre_GO_projection",
                    producer_state=state["Status"],
                    not_an_end_witness=True,
                    pre_GO_spec_digest=prior["spec_digest"],
                    raw_projection_digest=digest(self._policy_projection82(raw)),
                ),
            )

    def _effective(self, attempt, raw):
        # Engine's Mounts is also a descriptive projection of HostConfig.Tmpfs.
        # It never replaces the exact requested options/caps checked by base.
        # Preserve the original producer before normalizing redundant entries.
        self.last_effective81 = copy.deepcopy(raw)
        value = copy.deepcopy(raw)
        mounts = value.get("Mounts")
        extra = []
        if isinstance(mounts, list):
            extra = [m for m in mounts if isinstance(m, dict) and m.get("Type") == "tmpfs"]
        if extra:
            wanted = self.specification(attempt, attempt["valid_cases"])["HostConfig"]["Tmpfs"]
            if (
                raw.get("HostConfig", {}).get("Tmpfs") != wanted
                or len(extra) != 2
                or {m.get("Destination") for m in extra} != {"/tmp", "/output"}
                or any(
                    set(m) - {"Type", "Source", "Destination", "Mode", "RW", "Propagation"}
                    or m.get("Source") not in {"", "tmpfs"}
                    or m.get("RW") is not True
                    or m.get("Mode", "") != ""
                    or m.get("Propagation", "") not in {"", "rprivate"}
                    for m in extra
                )
            ):
                raise BackendError("effective_tmpfs_changed")
            value["Mounts"] = [m for m in mounts if m not in extra]
        try:
            self._ended_nullable_projection82(attempt, raw, value)
            result = super()._effective(attempt, value)
            if raw.get("State", {}).get("Status") == "created":
                if not hasattr(self, "_strict_projection82"):
                    self._strict_projection82 = {}
                self._strict_projection82[raw["Id"]] = self._policy_projection82(value)
            return result
        except BackendError as e:
            e.diagnostics = tuple(getattr(e, "diagnostics", ())) + (
                dict(
                    stage="actual_effective_configuration", raw=raw, normalization="only exact declared tmpfs metadata"
                ),
            )
            raise

    def results(self, cid, on_record=None):
        self._id(cid)
        try:
            records = super().results(cid, on_record=on_record)
            if not records:
                raise BackendError("output_empty")
            return records
        except BackendError as primary:
            import base64
            import hashlib
            import struct

            raw = b""
            secondary = None
            truncated = False
            try:
                raw = self._wire("GET", "/containers/" + cid + "/logs?stdout=0&stderr=1&timestamps=0", limit=8192)
            except BackendError as exc:
                raw = (exc.partial or b"")[:8192]
                truncated = True
                secondary = dict(code=exc.code, unknown=exc.unknown, cleanup_errors=list(exc.cleanup_errors))
                primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + tuple(exc.cleanup_errors)
            except Exception as exc:
                truncated = True
                secondary = dict(code=type(exc).__name__, unknown=True, message=str(exc)[:512], cleanup_errors=[])
            text = bytearray()
            parse = None
            pending = raw
            try:
                frames = 0
                while pending:
                    frames += 1
                    if frames > 128 or len(pending) < 8 or pending[:4] != b"\x02\0\0\0":
                        raise ValueError("stderr_frame")
                    n = struct.unpack(">I", pending[4:8])[0]
                    if n > 8192 or len(pending) < 8 + n:
                        raise ValueError("stderr_frame_bound")
                    text.extend(pending[8 : 8 + n])
                    pending = pending[8 + n :]
                    if len(text) > 8192:
                        raise ValueError("stderr_text_bound")
            except ValueError as exc:
                parse = str(exc)
            primary.diagnostics = tuple(getattr(primary, "diagnostics", ())) + (
                dict(
                    stage="bounded_stderr_before_DELETE82",
                    data_only=True,
                    cap_bytes=8192,
                    raw_bytes=len(raw),
                    raw_sha256=hashlib.sha256(raw).hexdigest(),
                    raw_base64=base64.b64encode(raw).decode(),
                    text=text.decode(errors="replace"),
                    capture_complete=not truncated and parse is None,
                    transport_secondary=secondary,
                    parse_secondary=parse,
                    case_records_created_from_stderr=0,
                ),
            )
            raise

    def arm(self, attempt, cid):
        self.guard(attempt)
        r = self.watchdog.call("arm", self.binding(attempt), cid)
        gc = self.enrolment["guest"]["config"]
        identity = dict(
            config_digest=digest(gc),
            source_sha256=gc["source_sha256"],
            daemon_id=gc["daemon_id"],
            boot_id=gc["boot_id"],
            cgroup_identity=gc["cgroup_identity"],
        )
        if not r.get("armed") or r["start_count"] != 0 or r["launch_closed"] or r.get("watchdog_identity") != identity:
            raise BackendError("watchdog_arm_missing")
        return r

    def start(self, attempt, cid, notify):
        self.guard(attempt)
        r = self.watchdog.call("go", self.binding(attempt), cid)
        if r["start_count"] != 1 or not r.get("go_returned"):
            raise BackendError("watchdog_start_unknown", unknown=True)
        notify("started", dict(container_id=cid, binding=self.binding(attempt), watchdog=r))

    def _proof(self, attempt, cid, proof, *, engine_closed=False):
        gc = self.enrolment["guest"]["config"]
        expected = dict(
            kind="guest_cgroup_namespace_authority81",
            binding=self.binding(attempt),
            container_id=cid,
            daemon_id=self.profile["daemon_id"],
            boot_id=gc["boot_id"],
            cgroup_identity=gc["cgroup_identity"],
            populated=0,
            procs=[],
            start_count=1,
            watchdog_source=gc["source_sha256"],
        )
        if not isinstance(proof, dict) or any(proof.get(k) != v for k, v in expected.items()):
            raise BackendError("independent_cgroup_end_unproven", unknown=True)
        if gc.get("engine_profile82") is not None or str(gc.get("generation", "")).startswith(("prep82", "prep83")):
            from .qualification_profile82 import checked as checked82

            try:
                value = checked82(gc.get("engine_profile82"), gc["generation"])
            except (ValueError, KeyError, TypeError) as exc:
                raise BackendError("independent_engine_profile82_end_changed", unknown=True) from exc
            if proof.get("engine_profile82") != value:
                raise BackendError("independent_engine_profile82_end_changed", unknown=True)
        if engine_closed:
            e = proof.get("Engine_end", {})
            if e != dict(
                unit=gc["engine_unit"],
                process=gc["engine_process"],
                cgroup_identity=gc["engine_cgroup_identity"],
                pidfd_ended=True,
                descendants_ended=True,
            ):
                raise BackendError("Engine_end_unproven", unknown=True)
        return proof

    def inspect(self, attempt, cid=None, *, policy=True, require_stopped=False):
        self.guard(attempt, cleanup=True)
        try:
            view = super().inspect(attempt, cid, policy=policy, require_stopped=require_stopped)
        except BackendError:
            if not cid or require_stopped:
                raise
            r = self.watchdog.call("status", self.binding(attempt), cid)
            if not r.get("engine_quiesced") or not r.get("end_proof"):
                raise
            proof = self._proof(attempt, cid, r["end_proof"], engine_closed=True)
            return dict(
                container_id=cid,
                running=False,
                exit_code=None,
                status="namespace_ended_engine_quiesced",
                watchdog=r,
                end=dict(
                    kind="owned_guest_cgroup_runtime_end81",
                    binding=self.binding(attempt),
                    container_id=cid,
                    state=r["current_state"],
                    guest_authority=proof,
                ),
            )
        # Created objects are distinct NO_PAYLOAD_GO; not proof of started end.
        if view["status"] == "created":
            return view
        r = self.watchdog.call("status", self.binding(attempt), view["container_id"])
        proof = r.get("end_proof")
        view["watchdog"] = r
        if view["end"]:
            self._proof(attempt, view["container_id"], proof)
            view["end"]["guest_authority"] = proof
        return view

    def cancel(self, attempt, cid, *, before_stop=None):
        self.guard(attempt, cleanup=True)
        view = self.inspect(attempt, cid, policy=False)
        if view["end"]:
            return view
        if before_stop:
            before_stop()
        self.watchdog.call("stop", self.binding(attempt), cid)
        until = time.monotonic() + 3
        while True:
            self.guard(attempt, cleanup=True)
            view = self.inspect(attempt, cid, policy=False)
            if view["end"]:
                return view
            if time.monotonic() > until:
                raise BackendError("owned_cgroup_end_pending", unknown=True)
            time.sleep(0.05)

    def cleanup(self, attempt, cid):
        self.guard(attempt, cleanup=True)
        view = self.inspect(attempt, cid, policy=False)
        if not view["end"]:
            raise BackendError("descendant_end_unknown", unknown=True)
        if view.get("watchdog", {}).get("engine_quiesced"):
            return dict(
                removed=False,
                container_id=cid,
                end=view["end"],
                deferred_to_parent=attempt["runtime"]["infrastructure"],
            )
        self.watchdog.call("retire", self.binding(attempt), cid)
        self._wire("DELETE", "/containers/" + cid + "?v=0&force=0", expected=(204,))
        return dict(removed=True, container_id=cid, end=view["end"])


class FixedRuntime:
    evidence_kind = KIND

    def __init__(self, adapter, enrolment, infrastructure):
        self.adapter = adapter
        self.profile = checked_profile(adapter.profile)
        self.enrolment = copy.deepcopy(enrolment)
        self.enrolment_digest = digest(enrolment)
        self.infrastructure = copy.deepcopy(infrastructure)
        self.installation_id = enrolment["installation_id"]
        self.owner_id = enrolment["owner_id"]

    def identity(self):
        if checked_profile(self.adapter.profile) != self.profile or digest(self.enrolment) != self.enrolment_digest:
            raise BackendError("bootstrap81_identity_changed")
        return dict(
            profile=self.profile,
            profile_digest=digest(self.profile),
            installation_id=self.installation_id,
            owner_id=self.owner_id,
            evidence_kind=KIND,
            infrastructure=self.infrastructure,
            enrolment_digest=self.enrolment_digest,
        )


class RuntimeVersionDiagnosticAdapter(ActualAdapter):
    """Private fixed Engine diagnostic; never dispatches a Core or verdict.

    Reuses the same Task/Host/Engine/watchdog execution and end accounting.
    This is not an argv option or a public alternate runtime/qualification.
    """

    def specification(self, attempt, cases):
        if self.enrolment.get("runtime_diagnostic_only") is not True or self.enrolment.get("Core_GO") is not False:
            raise BackendError("runtime_diagnostic_enrolment_missing")
        value = super().specification(attempt, cases)
        value["Entrypoint"] = ["/opt/python/bin/python3.13", "-I", "-B", "--version"]
        value["Cmd"] = []
        return value

    def results(self, *args, **kwargs):
        raise BackendError("runtime_version_diagnostic_is_not_Core_evidence")


class FixedQualification(QualificationAttempts):
    def __init__(self, service, runtime):
        # Base's public/test constructor remains controlled-only. This internal
        # composition has no alternate public parameter or ready flag.
        super().__init__(service)
        self.runtime = runtime
        self._io = {}
        runtime.adapter.controller = self
        if getattr(runtime, "preparation82", None) is not None:
            self._preparation82 = runtime.preparation82

    def _blockers(self, doc, request, sol, *, connection=None):
        blockers = super()._blockers(doc, request, sol, connection=connection)
        m = sol["manifest"]
        if (
            len(m["core_refs"]) != 1
            or m["core_refs"][0] != self.runtime.enrolment["guest"]["config"]["core_ref"]
            or self.runtime.enrolment["guest"]["config"]["core_source_sha256"] not in {SOURCE_SHA256, SOURCE83}
            or m["input_schema"] != INPUT_SCHEMA
            or m["output_schema"] != OUTPUT_SCHEMA
            or sol["digest"] != self.runtime.enrolment["manifest_digest"]
        ):
            blockers.append("fixed_owner_probe_only81")
        return blockers

    def _task_limits(self, doc):
        return budget.limits(doc)

    def _fund(self, doc, tid):
        budget.fund(self, doc, tid)
        self._open_io(doc, tid)

    def _open_io(self, doc, tid, *, end_only=False):
        self._end_only = end_only
        from spl.daemon import host_file_io
        from .preparation_bridge73 import close_owned_guard

        root = self.store.home / "tasks" / tid / "qualification81-io"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        guard = host_file_io.IOGuard(root)
        key = (
            "qualification81-io:"
            + doc["id"]
            + ":"
            + __import__("spl.personal.validation", fromlist=["new_id"]).new_id()
        )
        try:
            if not guard.acquire():
                raise BackendError("bootstrap81_IO_busy")
            host_file_io.recover(self.service.host, guard)
            self._event(doc["id"], "bootstrap81_IO_intent", control_io_key=key, control_io_owner=guard.owner())
            if end_only:
                from .qualification_control81 import begin

                begin(self, doc, guard, key)
            else:
                host_file_io.begin(
                    self.service.host,
                    guard,
                    key,
                    2 << 20,
                    profile=dict(
                        version=1,
                        incremental_bytes=32 << 20,
                        cpu_millicores=100,
                        processes=1,
                        scope="qualification81_control",
                    ),
                )
            self._end_only = end_only
            self._io[doc["id"]] = (guard, key)
            self._event(doc["id"], "bootstrap81_IO_bound", control_io_key=key, control_io_owner=guard.owner())
        except BaseException as primary:
            try:
                saved = host_file_io.lookup(self.service.host, guard, key) if guard.locked else None
                if saved is not None and saved["state"] == "running":
                    if not host_file_io.finish(self.service.host, guard, key, handles_closed=True):
                        raise BackendError("bootstrap81_unstarted_IO_end_unknown", unknown=True)
                self._io.pop(doc["id"], None)
                close_owned_guard(guard)
            except BaseException as secondary:
                primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (
                    str(getattr(secondary, "code", type(secondary).__name__)),
                )
            raise

    def _reopen_io(self, entity):
        record = self.get(entity)
        doc = record["attempt"]
        h = record["observation"]
        if (
            entity not in self._io
            and h.get("bootstrap81_funded")
            and h["state"] not in {"completed", "failed", "cancelled", "blocked"}
        ):
            self._open_io(doc, h["task_id"], end_only=True)

    def _command(self, entity, value, action):
        result = super()._command(entity, value, action)
        if result[1] is not None and action in {"reconcile", "cancel", "finalize"}:
            self._reopen_io(entity)
        return result

    def _finish_io(self, entity):
        pair = self._io.get(entity)
        if pair:
            from spl.daemon import host_file_io
            from .preparation_bridge73 import close_owned_guard

            if not host_file_io.finish(self.service.host, pair[0], pair[1], handles_closed=True):
                raise BackendError("bootstrap81_IO_end_unknown", unknown=True)
            close_owned_guard(pair[0])
            self._io.pop(entity)

    def close(self):
        with self.lock:
            super().close()
            # This lease owns synchronous HTTP/control handles only. Container
            # lifetime remains in its independent Host child/cgroup reservation.
            errors = []
            for entity in list(self._io):
                try:
                    self._finish_io(entity)
                except BaseException as e:
                    errors.append(str(getattr(e, "code", type(e).__name__)))
            if errors:
                raise BackendError("bootstrap81_controller_close_unknown", unknown=True, cleanup_errors=errors)

    def _settle(self, doc, active_ms, terminal, *, never_started=False):
        if never_started:
            lease = self.service.host.linked(doc["id"])
            if lease and not self.service.host.release(lease["key"]):
                raise BackendError("no_start_lease_end_unknown", unknown=True)
        budget.settle(self, doc, terminal)
        self._finish_io(doc["id"])

    def quiesce(self, entity):
        with self.lock:
            self._reopen_io(entity)
            record = self.get(entity)
            doc = record["attempt"]
            h = record["observation"]
            budget.check(self, doc, cleanup=True)
            self._event(entity, "bootstrap81_Engine_end_intent", engine_end_intent=True)
            r = self.runtime.adapter.watchdog.call("quiesce", self.runtime.adapter.binding(doc), h["container_id"])
            self._failure(
                entity,
                BackendError(
                    "owned_Engine_ended_for_safe_recovery",
                    unknown=bool(h.get("first_error", {}).get("unknown")) if h.get("first_error") else False,
                ),
                "owned_runtime_end",
                state="ended",
            )
            view = self.runtime.adapter.inspect(doc, h["container_id"], policy=False)
            self._event(entity, "bootstrap81_Engine_end", end=view["end"], engine_end_receipt=r)
            self._cleanup(doc, h["container_id"])
            return self.get(entity)

    def wait_ready83(self, entity, *, seconds=8):
        """Bounded observation only; never starts/retries a payload or invents END."""
        from .qualification_readiness83 import validate as ready

        if type(seconds) not in (int, float) or not 0 < seconds <= 8:
            raise BackendError("active_Core_readiness83_bound")
        deadline = time.monotonic() + seconds
        while True:
            with self.lock:
                if time.monotonic() >= deadline:
                    raise BackendError("active_Core_readiness83_timeout")
                record = self.get(entity)
                doc = record["attempt"]
                h = record["observation"]
                budget.check(self, doc)
                if (
                    h["state"] != "active"
                    or h.get("start_ack") is not True
                    or self.runtime.enrolment["guest"]["config"]["core_source_sha256"] != SOURCE83
                ):
                    raise BackendError("active_Core_readiness83_precondition")
                r = self.runtime.adapter.watchdog.call("ready83", self.runtime.adapter.binding(doc), h["container_id"])
                if time.monotonic() >= deadline:
                    raise BackendError("active_Core_readiness83_timeout")
                if r.get("active_core83") is not None:
                    proof = ready(
                        r["active_core83"],
                        binding=self.runtime.adapter.binding(doc),
                        cid=h["container_id"],
                        cfg=self.runtime.enrolment["guest"]["config"],
                    )
                    self._event(entity, "active_Core_readiness83", active_core83=proof)
                    return proof
            if time.monotonic() >= deadline:
                raise BackendError("active_Core_readiness83_timeout")
            time.sleep(0.05)

    def _committed_cleanup(self, doc, cid, *, cancel=False):
        # A physical END/cleanup may commit before canonical terminal ACK. Read
        # the original server-owned receipt before requesting any new HTTP work.
        # Terminal Tasks cannot acquire fresh lifecycle permission and do not
        # need it to settle the exact already-completed operation.
        with self.service.host.transaction() as c:
            row = c.execute("SELECT *FROM allocations WHERE key=?", ("sandbox12:" + doc["id"],)).fetchone()
            saved = c.execute(
                "SELECT body FROM physical_reconciliations WHERE allocation=?", ("sandbox12:" + doc["id"],)
            ).fetchone()
        if saved is None:
            return False
        body = json.loads(saved[0])
        receipt = body.get("receipt") or {}
        expected = dict(
            kind="sandbox12_qualified_runtime_end_and_cleanup",
            attempt_id=doc["id"],
            attempt_digest=doc["digest"],
            runtime=doc["runtime"],
            receipt=receipt,
            evidence_kind=doc["runtime"]["evidence_kind"],
        )
        if (
            body != expected
            or row is None
            or row["state"] != "released"
            or row["uncertainty"] is not None
            or row["process"] is not None
            or row["prep"] is not None
            or row["link"] != doc["id"]
            or row["scope"] != "qualification12:" + doc["installation_id"]
        ):
            raise BackendError("committed_cleanup82_binding", unknown=True)
        deferred = (
            set(receipt) == {"removed", "container_id", "end", "deferred_to_parent"}
            and receipt.get("removed") is False
            and receipt["deferred_to_parent"] == doc["runtime"]["infrastructure"]
        )
        if not deferred and (set(receipt) != {"removed", "container_id", "end"} or receipt.get("removed") is not True):
            raise BackendError("committed_cleanup82_receipt", unknown=True)
        end = receipt["end"]
        state = end.get("state") or {}
        if (
            end.get("kind") not in {"qualified_docker_pid_namespace_end", "owned_guest_cgroup_runtime_end81"}
            or receipt["container_id"] != cid
            or end.get("container_id") != cid
            or end.get("binding") != self.runtime.adapter.binding(doc)
            or state.get("Running") is not False
            or state.get("Pid") != 0
            or state.get("Dead") is not False
        ):
            raise BackendError("committed_cleanup82_end", unknown=True)
        if state.get("Status") != "created":
            self.runtime.adapter._proof(doc, cid, end.get("guest_authority"), engine_closed=deferred)
        elif deferred:
            raise BackendError("committed_cleanup82_created_deferred", unknown=True)
        h = self.get(doc["id"])["observation"]
        if h.get("end") not in (None, end) or h.get("cleanup_receipt") not in (None, receipt):
            raise BackendError("committed_cleanup82_observation", unknown=True)
        self._event(
            doc["id"],
            "committed_cleanup_readback82",
            end=end,
            cleanup_receipt=receipt,
            removed=receipt["removed"],
            storage_retained_by_parent=deferred,
            committed_cleanup_digest82=digest(body),
        )
        h = self.get(doc["id"])["observation"]
        t = self.store.task(h["task_id"])
        passed = (
            not cancel and not h["first_error"] and not h["cleanup_errors"] and h.get("verdict") == self._pass_verdict()
        )
        terminal = "cancelled" if cancel else "succeeded" if passed else "failed"
        if t["state"] in {"cancelled", "failed", "succeeded"}:
            terminal = t["state"]
        if t["state"] in {"cancelled", "failed", "succeeded"}:
            # Only this path has validated the immutable physical receipt and
            # released Host owner. Already paid terminal readback has no work
            # deadline and must not repeat settlement or physical effects.
            budget.terminal_projection83(self, doc, terminal)
            self._finish_io(doc["id"])
        else:
            self._settle(doc, 0, terminal)
            if self.store.task(h["task_id"])["state"] == "cancelled":
                terminal = "cancelled"
        self._event(
            doc["id"],
            "terminal",
            state="completed" if terminal == "succeeded" else terminal,
            reason="immutable_committed_cleanup_settled_without_effect_replay82",
            verdict=h.get("verdict", "FAIL"),
        )
        return True

    def _cleanup(self, doc, cid, *, cancel=False):
        # The saved Task cancellation wins a concurrent finalize, including an
        # END-only recovery caller. Keep the attempt event and Task projection
        # consistent; this grants no new stop/create/start permission.
        tid = self.get(doc["id"])["observation"].get("task_id")
        if tid and self.store.task(tid)["state"] == "cancel_requested":
            cancel = True
        if self._committed_cleanup(doc, cid, cancel=cancel):
            return
        h = self.get(doc["id"])["observation"]
        # Cleanup's validated receipt can survive a lost local ACK before Host
        # completion. The container may already be absent; finish the original
        # receipt/ledger rather than inspect or DELETE it again.
        if h["removed"] and h.get("cleanup_receipt"):
            return super()._cleanup(doc, cid, cancel=cancel)
        # Exceptional Engine closure cannot DELETE a stopped Engine's metadata.
        # Its bytes remain explicitly charged to the live parent storage until
        # addressed VM cleanup. Do not label them removed.
        view = self.runtime.adapter.inspect(doc, cid, policy=False)
        if not view.get("watchdog", {}).get("engine_quiesced"):
            return super()._cleanup(doc, cid, cancel=cancel)
        from .sandbox_lease12 import complete

        receipt = self.runtime.adapter.cleanup(doc, cid)
        complete(self.service.host, doc, receipt)
        self._event(
            doc["id"],
            "bootstrap81_storage_deferred",
            end=receipt["end"],
            removed=False,
            cleanup_receipt=receipt,
            storage_retained_by_parent=True,
        )
        self._settle(doc, 0, "cancelled" if cancel else "failed")
        if self.store.task(self.get(doc["id"])["observation"]["task_id"])["state"] == "cancelled":
            cancel = True
        self._event(
            doc["id"],
            "terminal",
            state="cancelled" if cancel else "failed",
            reason="owned_Engine_end_parent_storage_retained_until_VM_cleanup",
            removed=False,
            verdict="FAIL",
        )

    def _pass_verdict(self):
        return "PASS_ACTUAL_FIXED_BACKEND_PROBE"

    def _arm(self, doc, cid):
        r = self.runtime.adapter.arm(doc, cid)
        self._event(doc["id"], "watchdog_armed", watchdog=r)

    def _watch_start(self):
        pass  # independently owned guest unit enforces deadline

    def _remaining(self, doc):
        h = self.get(doc["id"])["observation"]
        if h.get("task_id"):
            budget.check(self, doc)
        return super()._remaining(doc)

    def advance(self, entity, value):
        out = super().advance(entity, value)
        record = self.get(entity)
        doc = record["attempt"]
        h = record["observation"]
        if h.get("start_ack") and h["state"] == "active":
            r = h["backend_receipt"]["watchdog"]
            with self.service.host.transaction() as c:
                row = c.execute("SELECT * FROM allocations WHERE key=?", (h["lease_key"],)).fetchone()
                if row and row["state"] != "released":
                    ordinal = c.execute(
                        "SELECT coalesce(max(ordinal),0)+1 FROM preparation_events WHERE allocation=?", (row["key"],)
                    ).fetchone()[0]
                    c.execute(
                        "INSERT INTO preparation_events VALUES(?,?,?)",
                        (
                            row["key"],
                            ordinal,
                            json.dumps(
                                dict(
                                    kind="bootstrap81_container_started",
                                    allocation_digest=row["digest"],
                                    container_id=h["container_id"],
                                    watchdog=r,
                                )
                            ),
                        ),
                    )
                    c.execute(
                        "UPDATE allocations SET state='active',uncertainty=NULL,no_start_proven=0,reason='nested_guest_watchdog_bound81'WHERE key=?",
                        (row["key"],),
                    )
        return out

    def get(self, entity):
        out = super().get(entity)
        out["scope"] = "ACTUAL_FIXED_BOOTSTRAP_NOT_SOLUTION_QUALIFIED"
        return out


def compose(service, session, profile, guest_receipt):
    """Only a live exact PreparationSession can enrol the fixed bootstrap.

    Call after pinned guest setup and owned forwarding. No caller evidence API.
    The guest receipt must be the output of a saved canonical preparation command.
    """
    d = session.driver
    host = service.host
    p = checked_profile(profile)
    if d is None or d.host is not host or d.plan["generation"] != p["local_image"]["preparation_generation"]:
        raise BackendError("bootstrap81_preparation_identity")
    if d.readback()["steps"].get("materialize_image") != "observed":
        raise BackendError("bootstrap81_image_unprepared")
    with host.transaction() as c:
        rows = [
            json.loads(r[0])
            for r in c.execute(
                "SELECT body FROM preparation_events WHERE allocation=?ORDER BY ordinal",
                (d.binding["keys"]["process"],),
            )
        ]
    derived = guest_receipt.get("scope") == "SAME_VM_DERIVED_BOOTSTRAP81"
    if derived:
        from .qualification_repair81 import COMMAND_SOURCE, COMMAND_SOURCE2, READ_SOURCE, INIT

        gc = guest_receipt.get("config", {})
        repair = guest_receipt.get("repair81", {})
        source = (
            READ_SOURCE
            if guest_receipt.get("readback_only81") is True
            else COMMAND_SOURCE2
            if repair.get("repair_revision") == 2
            else COMMAND_SOURCE
        )
        if repair.get("kind") == "SAME_VM_ENGINE_THREAD_REPAIR81":
            from .qualification_thread81 import COMMAND_SOURCE as THREAD_SOURCE, CAUSE

            rows81 = guest_receipt.get("thread_runtime")
            if (
                d.plan["generation"] != "prep81g"
                or repair.get("repair_revision") != 3
                or repair.get("cause") != CAUSE
                or guest_receipt.get("readback_only81") is True
                or not isinstance(rows81, list)
                or len(rows81) != 2
                or {r.get("exe") for r in rows81}
                != {"/opt/splime73/deps/usr/bin/dockerd", "/opt/splime73/deps/usr/bin/containerd"}
                or any(
                    r.get("GOMAXPROCS") != "1"
                    or r.get("cgroup") != "0::" + gc.get("engine_unit", {}).get("ControlGroup", "")
                    for r in rows81
                )
                or set(guest_receipt.get("thread_caps", "").splitlines()) != {"MemoryMax=1610612736", "TasksMax=32"}
            ):
                raise BackendError("bootstrap81_thread_repair_provenance")
            source = THREAD_SOURCE
        elif repair.get("kind") != "SAME_VM_INIT_PATH_REPAIR81":
            raise BackendError("bootstrap81_derived_provenance")
        if (
            repair.get("init") != INIT
            or repair.get("preparation_generation") != d.plan["generation"]
            or repair.get("original_plan_digest") != d.identity["plan_digest"]
            or repair.get("new_profile_generation") != gc.get("profile_generation")
            or gc.get("repair81") != repair
        ):
            raise BackendError("bootstrap81_derived_provenance")
        expected_argv = d.backend.ssh(
            d,
            [
                "sudo",
                "-n",
                "/usr/bin/python3",
                "-c",
                source,
                d.plan["generation"],
                d.identity["plan_digest"],
                gc["profile_generation"],
            ],
        )
    if d.plan["generation"] in {"prep82a", "prep82b", "prep82c", "prep83a", "prep83b"}:
        if derived:
            raise BackendError("bootstrap82_no_historical_derived_branch")
        resume = guest_receipt.get("config", {}).get("setup_resume82")
        if resume is not None:
            from .qualification_resume82 import marker, argv as resume_argv

            if resume != marker(d.plan["generation"], d.identity["plan_digest"]):
                raise BackendError("bootstrap82_resume_provenance")
            expected_argv = resume_argv(d)
        else:
            expected_argv = d.backend.ssh(
                d,
                [
                    "sudo",
                    "-n",
                    "/usr/bin/python3",
                    "/opt/splime-inputs/" + d.plan["generation"] + "/inputs/guest_bootstrap81.py",
                    "setup",
                    d.plan["generation"],
                    d.identity["plan_digest"],
                ],
            )

    # The command's stdout is an immutable accounted physical receipt, not ready DTO.
    def saved(e):
        r = e.get("receipt") or {}
        if (
            not e.get("step", "").startswith("command_result:")
            or r.get("step")
            != (
                "bootstrap82_resume"
                if guest_receipt.get("config", {}).get("setup_resume82") is not None
                else "bootstrap81_setup"
            )
            or r.get("primary") is not None
            or r.get("exit_code") != 0
            or r.get("process_waited") is not True
            or r.get("pipes_closed") is not True
        ):
            return False
        if (derived or d.plan["generation"] in {"prep82a", "prep82b", "prep82c", "prep83a", "prep83b"}) and (
            e.get("state") != "observed"
            or r.get("argv") != expected_argv
            or r.get("identity") != d.identity
            or r.get("task_id") != d.backend.rights.task_id
            or r.get("grant_id") != d.backend.rights.grant_id
        ):
            return False
        try:
            return json.loads(r["output"]["stdout"]["text"]) == guest_receipt
        except (KeyError, ValueError, TypeError):
            return False

    if not any(saved(e) for e in rows):
        raise BackendError("bootstrap81_setup_receipt_not_canonical")
    gc = guest_receipt.get("config", {})
    if (
        gc.get("source_sha256") != d.plan["inputs"]["guest_bootstrap81.py"]["sha256"]
        or gc.get("plan_digest") != d.identity["plan_digest"]
        or gc.get("manifest_digest") != p["manifest_digest"]
        or gc.get("image") != p["image"]
        or gc.get("daemon_id") != p["daemon_id"]
        or gc.get("profile_generation") != p["generation"]
    ):
        raise BackendError("bootstrap81_setup_identity_changed")
    if d.plan["generation"].startswith(("prep82", "prep83")):
        from .qualification_profile82 import checked as checked82, validate_config

        try:
            value = checked82(gc.get("engine_profile82"), d.plan["generation"])
            validate_config(gc, value)
            if (
                "engine_profile82.json" not in d.plan["inputs"]
                or gc.get("engine_profile82_pin") != d.plan["inputs"]["engine_profile82.json"]
            ):
                raise ValueError("profile_pin")
        except (ValueError, KeyError, TypeError) as exc:
            raise BackendError("bootstrap82_engine_profile_changed") from exc
    binding = copy.deepcopy(d.runtime.infrastructure)
    binding.update(profile_digest=digest(p), evidence_kind=KIND)
    receipt = dict(
        scope="FIXED_OWNER_BACKEND_PROBES81",
        ready=False,
        authority_id=host.authority_id,
        installation_id=service.store.installation_id,
        owner_id=service.store.owner_id,
        generation=d.plan["generation"],
        parents=binding["allocations"],
        profile=p,
        profile_digest=digest(p),
        manifest_digest=p["manifest_digest"],
        guest=guest_receipt,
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
    prefix = Path(__import__("spl.personal.preparation_bridge73", fromlist=["control_root"]).control_root(d))
    wd = WatchdogTransport(prefix)
    transport = OwnedUnixTransport(prefix)
    adapter = ActualAdapter(p, transport, wd, receipt)
    # Current producer checks repeat inside the funded first create.
    with host.transaction() as c:
        for kind, key in binding["keys"].items():
            row = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if (
                not row
                or row["digest"] != binding["allocations"][kind]
                or row["uncertainty"] is not None
                or row["state"] not in {"reserved", "active"}
            ):
                raise BackendError("bootstrap81_parent_not_live")
        ordinal = c.execute(
            "SELECT coalesce(max(ordinal),0)+1 FROM preparation_events WHERE allocation=?",
            (d.binding["keys"]["process"],),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO preparation_events VALUES(?,?,?)",
            (
                d.binding["keys"]["process"],
                ordinal,
                json.dumps(
                    dict(kind="bootstrap81_enrolment", step="bootstrap81_enrolment", state="observed", receipt=receipt)
                ),
            ),
        )
    controller = FixedQualification(service, FixedRuntime(adapter, receipt, binding))
    if d.plan["generation"] in {"prep82a", "prep82b", "prep82c", "prep83a", "prep83b"}:
        controller._preparation82 = session
        controller.runtime.preparation82 = session
    return controller


def compose_runtime_version_diagnostic(service, session, profile, guest_receipt):
    """One exact no-Core diagnostic on the owned prep81g, not a ready path."""
    if session.driver.plan["generation"] not in {"prep81g", "prep82a", "prep82b", "prep82c", "prep83a", "prep83b"}:
        raise BackendError("runtime_diagnostic_generation")
    old = compose(service, session, profile, guest_receipt)
    primary = None
    try:
        runtime = old.runtime
        receipt = copy.deepcopy(runtime.enrolment)
        receipt.update(
            runtime_diagnostic_only=True,
            Core_GO=False,
            diagnostic_command="PINNED_PYTHON_VERSION_WITHOUT_CORE81",
            predecessor_enrolment_digest=runtime.enrolment_digest,
        )
        adapter = RuntimeVersionDiagnosticAdapter(
            runtime.profile, runtime.adapter.transport, runtime.adapter.watchdog, receipt
        )
        with service.host.transaction() as c:
            key = session.driver.binding["keys"]["process"]
            ordinal = c.execute(
                "SELECT coalesce(max(ordinal),0)+1 FROM preparation_events WHERE allocation=?", (key,)
            ).fetchone()[0]
            c.execute(
                "INSERT INTO preparation_events VALUES(?,?,?)",
                (
                    key,
                    ordinal,
                    json.dumps(
                        dict(
                            kind="bootstrap81_enrolment",
                            step="bootstrap81_enrolment",
                            state="observed",
                            receipt=receipt,
                        )
                    ),
                ),
            )
        controller = FixedQualification(service, FixedRuntime(adapter, receipt, runtime.infrastructure))
        if session.driver.plan["generation"] in {"prep82a", "prep82b", "prep82c", "prep83a", "prep83b"}:
            controller._preparation82 = session
            controller.runtime.preparation82 = session
        return controller
    except BaseException as e:
        primary = e
        raise
    finally:
        try:
            old.close()
        except BaseException as e:
            if primary is None:
                raise
            primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (type(e).__name__ + ": " + str(e),)


class EndOnlyController(FixedQualification):
    def __init__(self, service, runtime, entity):
        self.entity81 = entity
        super().__init__(service, runtime)
        self._end_only = True

    def create(self, *a, **k):
        raise BackendError("bootstrap81_existing_handle_no_new_work")

    def advance(self, *a, **k):
        raise BackendError("bootstrap81_existing_handle_no_GO")

    def _fund(self, *a, **k):
        raise BackendError("bootstrap81_existing_handle_no_new_budget")

    def get(self, entity):
        if entity != self.entity81:
            raise BackendError("bootstrap81_existing_handle_wrong_attempt")
        return super().get(entity)


def open_existing_controller(home, host_binding, entity):
    """Private end-only controller handle while the SAME service owns authority.

    Uses existing HostAccess (not a second HostAuthority) and SQLite store. No
    service/bootstrap/scheduler/inference/executor is started. Only a pre-existing
    fixed actual attempt can be reopened. Caller owns the handle's close.
    """
    from types import SimpleNamespace
    from threading import RLock
    from .dispatch_store import DispatchStore
    from .local_registry import LocalRegistry
    from .launcher import identity
    from .solutions12 import SolutionDrafts
    from .solution_qualification12 import SolutionQualification
    from spl.daemon.host_resources import HostAccess

    home = Path(home)
    registry = None
    store = None
    try:
        registry = LocalRegistry(home / "core")
        store = DispatchStore(home, *identity(home), core_version_exists=registry.exists, reserve_bytes=0)
        host = HostAccess(Path(host_binding["root"]), host_binding["authority_id"], host_binding["epoch"])
        s = SimpleNamespace(store=store, registry=registry, host=host, lock=RLock())
        s.solutions = SolutionDrafts(s)
        s.solution_qualification = SolutionQualification(s)
        with store.transaction() as c:
            row = c.execute(
                "SELECT body FROM solution12_attempts WHERE id=?AND owner_id=?AND project_id=?",
                (entity, store.owner_id, store.project_id),
            ).fetchone()
            if row is None:
                raise BackendError("bootstrap81_existing_attempt_missing")
            doc = json.loads(row[0])
            runtime = doc["runtime"]
        if not runtime or runtime.get("evidence_kind") != KIND or doc["installation_id"] != store.installation_id:
            raise BackendError("bootstrap81_existing_attempt_scope")
        with host.transaction() as c:
            events = [
                json.loads(r[0])
                for r in c.execute(
                    "SELECT body FROM preparation_events WHERE allocation=?",
                    (runtime["infrastructure"]["keys"]["process"],),
                )
            ]
        e = next(
            (
                r["receipt"]
                for r in events
                if r.get("step") == "bootstrap81_enrolment"
                and r.get("state") == "observed"
                and digest(r["receipt"]) == runtime["enrolment_digest"]
            ),
            None,
        )
        if (
            e is None
            or e["owner_id"] != store.owner_id
            or e["profile"] != runtime["profile"]
            or e["guest"]["config"]["core_source_sha256"] not in {SOURCE_SHA256, LEGACY_SOURCE_SHA256, SOURCE83}
        ):
            raise BackendError("bootstrap81_existing_enrolment_missing")
        prefix = Path("/private/tmp") / (
            "s73-" + str(os.getuid()) + "-" + runtime["profile"]["preparation_digest"][:16]
        )
        a = ActualAdapter(runtime["profile"], OwnedUnixTransport(prefix), WatchdogTransport(prefix), e)
        q = EndOnlyController(s, FixedRuntime(a, e, runtime["infrastructure"]), entity)
        if q.runtime.identity() != runtime:
            raise BackendError("bootstrap81_existing_runtime_changed")
        q.get(entity)
        return q, store, registry
    except BaseException as primary:
        for obj in (store, registry):
            if obj is not None:
                try:
                    obj.close()
                except BaseException as e:
                    primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (type(e).__name__,)
        raise
