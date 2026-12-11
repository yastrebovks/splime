"""Narrow browser commands over trusted storage, never a controller dispatcher."""

from __future__ import annotations
from pathlib import Path
from threading import RLock
from typing import Any

from .database import decode
from .local_auth import LocalFailure
from .errors import ErrorCode, PersonalError
from .local_registry import LocalRegistry
from .dispatch_store import DispatchStore
from .validation import digest, integer, new_id, text_bytes, validate, loads, canonical

LIMITS = {"max_actions": 12, "max_tokens": 8192, "max_active_ms": 600000, "wall_seconds": 86400}
TERMINAL = {"accepted", "rejected", "registration_refused"}
REFUSALS = {ErrorCode.SUMMARY_CHANGED, ErrorCode.REVISION_CONFLICT, ErrorCode.PIN_MISSING, ErrorCode.REVOKED}


def closed(body: Any, keys: set[str]) -> dict[str, Any]:
    if not isinstance(body, dict) or set(body) != keys:
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    return body


def _reconcile_generation_history(owner, telemetry):
    from .telemetry_generation import reconcile

    # Terminal live caches hold lifecycle metadata only. Read each saved
    # durable record before replay, releasing its payload before the next read.
    for entity in owner.generations:
        reconcile(owner.generation(entity), telemetry)


class LocalService:
    def __init__(
        self,
        home: Path,
        ids: tuple[str, str, str],
        *,
        reserve_bytes: int = 10_737_418_240,
        dispatch_profile: str | None = None,
        model_fixture: dict[str, Any] | None = None,
        inference_test_driver: Any = None,
        task_executor: bool = True,
        qualification_test_runtime: Any = None,
    ):
        from spl.daemon.host_resources import HostAuthority

        from threading import Lock
        from .shutdown86 import Closers

        self._close_lock86 = Lock()
        self._closers86 = Closers()
        self.engine = None
        # One controller per home, acquired before any runtime recovery. Distinct
        # homes share the Host allocator but never each other's controllers.
        import os
        import fcntl
        from .database import safe_directory
        from spl.daemon.host_resources import safe_file

        directory = safe_directory(home.absolute())
        os.close(directory)
        # A restored history is readable before capabilities are rebound. Do
        # not instantiate a persisted executor first and disable it afterwards.
        if (home / "moved15.json").exists() or (home / "maintenance15.json").exists():
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        from .restore15 import pending

        self.restore_pending15 = pending(home)
        if self.restore_pending15:
            task_executor = False
            if dispatch_profile is not None:
                raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
        self._controller11 = safe_file(home / "controller11.lock")
        try:
            fcntl.flock(self._controller11, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(self._controller11)
            self._controller11 = -1
            raise PersonalError(ErrorCode.HOST_AUTHORITY_CONFLICT) from exc
        from .resource_defaults import initial_limits

        try:
            self.host = HostAuthority.open(home, initial_limits=initial_limits)
        except BaseException:
            os.close(self._controller11)
            self._controller11 = -1
            raise
        registry = None
        store = None
        try:
            registry = LocalRegistry(home / "core")
            self.registry = registry
            store = DispatchStore(home, *ids, core_version_exists=self.registry.exists, reserve_bytes=reserve_bytes)
            self.store = store
            from .telemetry import Telemetry

            self.telemetry = Telemetry(store)
            store.telemetry_committed = self.telemetry.committed
            from .runtime_session import RuntimeSession

            self.runtime_session = RuntimeSession(home)
            # Read-only historical receipt verification survives controller close;
            # this binding does not open a new Host epoch or grant effect rights.
            store.accounting_host97 = self.host
            from spl.daemon.scoped_campaign11 import bind_store

            bind_store(self.host, store)
            from spl.daemon.solution_scope85 import bind_store as bind_solution_scope85

            bind_solution_scope85(self.host, store)
            from spl.daemon.resource_boundary import ResourceBoundary

            self.boundary = ResourceBoundary(self.host, ids[0], ids[2])
            self.lock = RLock()
            from .model_catalog import CatalogProvider
            from .model_downloads import ModelManager

            # No public request or environment variable can enable fixture sources.
            options = model_fixture or {}
            if set(options) - {"snapshot", "transport", "budget_bytes"}:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            self.models = ModelManager(
                store,
                self.host,
                catalog=CatalogProvider(store, fixture_snapshot=options.get("snapshot")),
                transport=options.get("transport"),
                test_budget_bytes=options.get("budget_bytes", 0),
            )
            # Resolve membership from the existing catalog, never from caller aliases.
            self.boundary.catalog = lambda: {
                (entry["id"], entry["revision"], digest(entry["technical"]))
                for entry in self.models.catalog.usable_entries()
                if entry["technical"] is not None
            }
            from .inference import InferenceService

            self.inference = InferenceService(self.models, test_driver=inference_test_driver)
            from .context_service import ContextService

            self.context = ContextService(self)
            from .solutions12 import SolutionDrafts

            self.solutions = SolutionDrafts(self)
            from .solution_qualification12 import SolutionQualification

            self.solution_qualification = SolutionQualification(self)
            from .qualification_attempts12 import QualificationAttempts

            self.qualification_attempts = QualificationAttempts(self, test_runtime=qualification_test_runtime)
            from .solution_lifecycle85 import SolutionLifecycle

            self.solution_lifecycle = SolutionLifecycle(self)
            self.store.solution12_guard = self.solution_lifecycle.guard_context
            from .solution_sources85 import SolutionSources

            self.solution_sources = SolutionSources(self)
            from .solution_execution85 import SolutionExecution

            self.solution_execution = SolutionExecution(self)
            from .mcp_connections14 import MCPConnections

            self.mcp = MCPConnections(self)
            self.store.context09_guard = self.context.guard
            from .parallel_profiles11 import ParallelProfiles

            self.parallel = ParallelProfiles(self)
            if dispatch_profile is not None:
                self.host.require_boundary("dispatch_setup", always=True)
                from .dispatch import DispatchEngine

                self.engine = DispatchEngine(self.store, self.registry.store, dispatch_profile, host=self.host)
                life = self.host.lifecycle()
                self.store.set_execution_gates(enabled=life["execution_enabled"], paused=life["queue_paused"])
            elif task_executor and self.native_selected():
                from .task_executor import TaskExecutor

                self.engine = TaskExecutor(self)
                self.sync_host_gates()
                # Native is selected explicitly; every costly action still goes
                # through Host admission/start/permissions and Task budgets.
                self.engine.start()
            from .schedules10 import Schedules

            self.scheduler = Schedules(self)
            self.scheduler.start()
            self.qualification_attempts._watch_start()
            if self.mcp.list():
                self.mcp.activate_control()
            from .local_python.service import LocalPython

            with self.telemetry.creation_origin("restore"):
                self.local_python = LocalPython(self)
            from .registry_mcp_service import RegistryMCP

            self.registry_mcp = RegistryMCP(self)
            from .native_inference import NativeInference

            self.native_models = NativeInference(self)
            from .local_ai import LocalAI

            self.local_ai = LocalAI(self)
            from .agents import Agents

            self.agents = Agents(self)
            from .model_api import ModelAPI

            self.model_api = ModelAPI(self)
            from .experience import Experience

            self.experience = Experience(self)
            from .chat import Conversations

            self.chats = Conversations(self)
            from .runtime_placements import Placements

            self.placements = Placements(self)
            from .code_placements import CodePlacements

            self.code_placements = CodePlacements(self)
            from .model_blobs import ModelBlobs

            self.blobs = ModelBlobs(self)
            from .task_setup import TaskSetup

            self.task_setup = TaskSetup(self)
            from .media import MediaStore

            self.media = MediaStore(self.store)
            from .task_models import TaskModels

            self.task_models = TaskModels(self)
            from .recipes import Recipes

            self.recipes = Recipes(self)
            self.local_python.model_calls.recover()
            from .task_catalog import PersonalSearch

            self.search = PersonalSearch(self)
            self.runtime_session.recovered(self)
            self.media.start_retention(self)
            from .native_schedules import NativeSchedules

            self.native_schedules = NativeSchedules(self)
            from .studio_presets import StudioPresets

            self.studio = StudioPresets(self)
            from .hub_recipes import HubRecipes

            self.hub_recipes = HubRecipes(self)
            from .telemetry_generation import reconcile

            for owner in (self.local_ai, self.native_models):
                _reconcile_generation_history(owner, self.telemetry)
                for model in getattr(owner, "models", {}).values():
                    reconcile(model, self.telemetry)
                if getattr(owner, "data", None):
                    reconcile(owner.data, self.telemetry)
            for job in getattr(getattr(self.local_ai.owner, "imports", None), "jobs", {}).values():
                reconcile(job, self.telemetry)
            for job in getattr(getattr(self.local_ai.owner, "qualifications", None), "jobs", {}).values():
                reconcile(job, self.telemetry)
            if self.task_setup.current:
                reconcile(self.task_setup.current, self.telemetry)
            self.scheduler.wake()
        except BaseException as primary:
            try:
                self.close()
            except BaseException as exc:
                primary.cleanup_errors = getattr(exc, "exceptions", (exc,))
                # Retain the original object for supported addressed cleanup.
                primary.incomplete_service = self
            raise

    def close(self) -> None:
        from .shutdown86 import scope, lock
        import time
        import os

        # The same fence serializes admission of a replacement and transition
        # to closing; it is distinct from bookkeeping readback locks.
        with scope(time.monotonic() + 24), lock(self._close_lock86):
            if getattr(self, "_closed", False):
                return
            self._closing = True
            for name in ("qualification_attempts", "scheduler", "engine", "models"):
                value = getattr(self, name, None)
                event = (
                    getattr(value, "_closing", None)
                    if name == "qualification_attempts"
                    else getattr(value, "stop", None)
                )
                if event is not None:
                    event.set()
            inference = getattr(self, "inference", None)
            if inference is not None:
                inference.closing = True
                for event in list(inference.cancels.values()):
                    event.set()
            # Independent shutdown callbacks all get a chance. Opaque blocked
            # callbacks retain their Thread handles and every dependency below.
            names = (
                "telemetry",
                "chats",
                "search",
                "model_api",
                "agents",
                "registry_mcp",
                "task_models",
                "task_setup",
                "local_ai",
                "native_models",
                "local_python",
                "media",
                "mcp",
                "qualification_attempts",
                "scheduler",
                "engine",
                "context",
                "inference",
            )
            errors = self._closers86.close([(n, getattr(self, n, None)) for n in names])
            if not errors:
                errors = self._closers86.close([("models", getattr(self, "models", None))])
            if not errors:
                # These dependencies are released only after all controllers
                # positively returned. A failed layer blocks dependent layers.
                for name in ("store", "registry", "host"):
                    errors = self._closers86.close([(name, getattr(self, name, None))])
                    if errors:
                        break
            if errors:
                raise BaseExceptionGroup("LocalService incomplete cleanup; owners and holds retained", errors)
            if self._controller11 >= 0:
                os.close(self._controller11)
                self._controller11 = -1
            self._closed = True
            session = getattr(self, "runtime_session", None)
            if session:
                session.close()

    def preparation_session73(self, task_id, grant_id, plan, expected_digest, *, operation="readback"):
        """Exact canonical Task preparation only; never qualifies a backend."""
        from .preparation_service73 import PreparationSession

        return PreparationSession(self, task_id, grant_id, plan, expected_digest, operation=operation)

    def enrol_solution_environment85(self, session, profile, setup_receipt):
        """Trusted local preparation only. No HTTP ready/enrolment DTO endpoint."""
        from .shutdown86 import lock

        with lock(self._close_lock86):
            self._require_controller_mutation87()
            from .solution_runtime85 import SolutionEnvironment, SolutionAttempts

            environment = SolutionEnvironment(self, session, profile, setup_receipt)
            with self.lock:
                self.qualification_attempts.close()
                self.qualification_attempts = SolutionAttempts(self, environment)
                self.solution_environment85 = environment
            return dict(scope="SOLUTION_RUNTIME85", ready=False, registered=list(environment.runtimes))

    def _require_controller_mutation87(self):
        if (
            getattr(self, "_closing", False)
            or getattr(self, "_closed", False)
            or (self.store.home / "maintenance15.json").exists()
        ):
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)

    def native_selected(self) -> bool:
        if getattr(self, "restore_pending15", False):
            return False
        from .deployment15 import managed_plan

        plan = managed_plan(self.host)
        if plan and plan["state"] != "admissible":
            return False
        mode = self.host.execution_profile()
        return mode["selected"] and mode["mode"] == "native_admission_monitoring"

    def select_execution_profile(self, body: dict[str, Any]) -> dict[str, Any]:
        from .shutdown86 import lock

        with lock(self._close_lock86):
            self._require_controller_mutation87()
            if self.restore_pending15:
                raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
            from .deployment15 import require_composition

            require_composition(self.host)
            result = self.host.select_execution_profile(body)
            if not self.native_selected() and self.engine is not None:
                self.engine.close()
                self.engine = None
            if self.native_selected() and self.engine is None:
                from .task_executor import TaskExecutor

                self.engine = TaskExecutor(self)
                self.sync_host_gates()
                self.engine.start()
            return result

    def sync_host_gates(self) -> dict[str, Any]:
        life = self.host.lifecycle()
        self.store.set_execution_gates(
            enabled=life["execution_enabled"] and not self.restore_pending15, paused=life["queue_paused"]
        )
        return life

    def dispatch_engine(self) -> Any:
        if self.engine is None:
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
        return self.engine

    def dispatch_task(self, task_id: str, value: dict[str, Any], *, retry: bool = False) -> dict[str, Any]:
        return self.dispatch_engine().execute(task_id, value, retry=retry)  # type: ignore[no-any-return]

    def task_view(self, task_id: str) -> dict[str, Any]:
        value = self._task_view(task_id)
        from .accounting_readback97 import view as accounting_view

        value["accounting"] = accounting_view(self.store, task_id)
        with self.store.transaction() as c:
            row = self.store._task_row(c, task_id)
            a = c.execute("SELECT archived FROM archives WHERE task_id=?", (task_id,)).fetchone()
            ar = c.execute(
                "SELECT revision FROM task_archive_events WHERE task_id=? ORDER BY revision DESC LIMIT 1", (task_id,)
            ).fetchone()
            value["archive"] = dict(
                revision=ar[0] if ar else row["revision"],
                archived=bool(a[0]) if a else False,
                allowed=row["state"] in {"succeeded", "failed", "cancelled", "expired"}
                and not self.store._holds(c, task_id),
            )
        value["timeline"] = [
            dict(seq=r["seq"], kind=r["kind"], at=r.get("at", r.get("created_at")))
            for r in self.store.events(task_id, after=max(0, value["task"]["event_seq"] - 25), limit=25)
        ]
        value["timeline_partial"] = value["task"]["event_seq"] > 25
        return value

    def _task_view(self, task_id: str) -> dict[str, Any]:
        if self.context.accounting.for_task(task_id):
            return self.context.accounting.view(task_id)
        if self.engine is not None:
            return self.engine.view(task_id)
        task = self.store.task(task_id)
        saved = self.store.dispatch(task_id)
        result = saved["result"] if saved else None
        reason = "explicit_profile_required"
        if result and result["status"] == "succeeded":
            try:
                self.task_result(task_id)
            except PersonalError as exc:
                result = None
                reason = exc.code.value
        return {
            "task": task,
            "execution_reason": reason,
            "execution": {
                "state": task["state"],
                "reason": reason,
                "allowed_actions": [],
                "attempt_id": saved["attempt_id"] if saved else None,
                "run_id": saved["run_id"] if saved else None,
                "dispatch_state": saved["state"] if saved else None,
                "result": result,
            },
        }

    def model_catalog_view(self) -> dict[str, Any]:
        data = self.models.catalog_view()
        routing = self.context.router.recommendations()
        candidates = [c for c in [routing["selected"], *routing["alternatives"]] if c]
        for entry in data["entries"]:
            candidate = next(
                c for c in candidates if c["reference"] == dict(id=entry["id"], revision=entry["revision"])
            )
            entry["assessment"] = candidate["resource_assessment"]
            entry["resource_assessment"] = candidate["resource_assessment"]
            entry["behavioral_assessment09"] = candidate["assessment"]["behavioral"]
            entry["runtime_recommendation09"] = candidate
        data["recommendations09"] = routing
        return data

    def task_result(self, task_id: str) -> dict[str, Any]:
        self.store.task(task_id)
        saved = self.store.dispatch(task_id)
        result = saved["result"] if saved else None
        if not result:
            from .task_tools import work

            w = work(self.store, task_id)
            if w and w["plan"]["route"] == "solution" and self.store.task(task_id)["state"] == "succeeded":
                result = w["result"]
        if not result or result["status"] != "succeeded":
            raise PersonalError(ErrorCode.ARTIFACT_UNAVAILABLE)
        artifact = result["artifact"]
        with self.store.transaction() as conn:
            bound = conn.execute(
                "SELECT 1 FROM artifact_roots WHERE artifact_id=? AND kind='task_output' AND root_id=?",
                (artifact["id"], task_id),
            ).fetchone()
        if not bound or artifact["scope"] != "task_output":
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        raw = self.store.read_artifact(artifact["id"])
        value = loads(raw, max_bytes=65536)
        if canonical(value) != canonical(result["value"]):
            raise PersonalError(ErrorCode.RESULT_INVALID)
        return {"value": value, "artifact": artifact, "validation": result["validation"]}

    @property
    def fleet_contracts(self):
        from .fleet109 import FleetOrigin

        return FleetOrigin(self.store)

    @property
    def fleet_delivery(self):
        from .fleet_origin110 import FleetDeliveryOrigin

        return FleetDeliveryOrigin(
            self.store,
            transport=getattr(self, "fleet_transport110", None),
            account_id=getattr(self, "fleet_account110", None),
        )

    @property
    def fleet_console(self):
        from .fleet_console112 import FleetConsole

        if not hasattr(self, "_fleet_console112"):
            self._fleet_console112 = FleetConsole(self)
        return self._fleet_console112

    def capabilities(self) -> dict[str, Any]:
        def cap(ready: bool, reason: str | None) -> dict[str, Any]:
            return {"implemented": ready, "available": ready, "qualified": ready, "reason": reason, "version": 1}

        result = {
            k: cap(
                k in {"control", "task_storage"}, None if k in {"control", "task_storage"} else "runtime_unavailable"
            )
            for k in ["control", "task_storage", "execution", "models", "scheduler", "sandbox", "mcp"]
        }
        if self.engine is not None:
            try:
                self.store.profile(self.engine.profile_digest)
                available, reason = True, "trusted_deterministic_test_profile"
            except PersonalError as exc:
                available, reason = False, exc.code.value
            result["execution"] = {
                "implemented": True,
                "available": available,
                "qualified": False,
                "reason": reason,
                "version": 1,
            }
            result["personal_dispatch"] = {**result["execution"], "profile_digest": self.engine.profile_digest}
        else:
            result["personal_dispatch"] = {
                "implemented": True,
                "available": False,
                "qualified": False,
                "reason": "explicit_profile_required",
                "version": 1,
            }
        result["host_resources"] = {
            "implemented": True,
            "available": True,
            "qualified": False,
            "reason": "native_admission_monitoring",
            "version": 1,
        }
        result["models"] = {
            "implemented": True,
            "available": True,
            "qualified": False,
            "reason": "runtime_readiness_is_profile_specific",
            "version": 1,
        }
        result["model_files"] = {
            **result["models"],
            "fixture": self.models.transport.fixture,
            "production_download_budget_bytes": self.models.policy()["real_weight_download_budget_bytes"],
        }
        # Preserve historical evidence without hashing/loading weights outside
        # a qualified boundary just to answer capability polling.
        with self.store.transaction() as conn:
            historical_native = bool(conn.execute("SELECT 1 FROM runtime07_evidence LIMIT 1").fetchone())
        qualified = False
        life = self.host.lifecycle()
        enabled = life["execution_enabled"] and not life["queue_paused"]
        result["inference"] = {
            "implemented": True,
            "available": False,
            "qualified": False,
            "historical_native_evidence": historical_native,
            "reason": "host_boundary_unproven",
            "version": 1,
        }
        preparable = any(
            e["technical"] is not None and e["technical"]["resource_estimate"] is not None
            for e in self.models.catalog.current()["entries"]
        )
        result["model_preparation"] = {
            "implemented": True,
            "available": False,
            "qualified": False,
            "reason": "host_boundary_unproven",
            "version": 1,
        }
        from .task_executor import TaskExecutor

        if isinstance(self.engine, TaskExecutor):
            result["execution"] = {
                "implemented": True,
                "available": enabled,
                "qualified": False,
                "reason": None if enabled else "execution_disabled",
                "version": 2,
            }
            result["task_executor08"] = {
                **result["execution"],
                "routes": ["deterministic", "answer", "file", "solution"],
                "trusted_core_version": self.engine.profile["core_version_id"],
            }
            result["personal_dispatch"] = {**result["execution"], "profile_digest": self.engine.profile_digest}
        profile = self.host.execution_profile()
        result["execution_profile09"] = {
            **profile,
            "implemented": True,
            "available": self.native_selected(),
            "qualified": False,
            "version": 1,
            "notice": "Resource checks and usage tracking are available; hard system limits are unavailable.",
        }
        # Read only existing owned registration/SQLite; no remote health, hashing,
        # probe, environment preparation, model load or resource allocation.
        with self.store.transaction() as c:
            historical_solution = bool(
                c.execute(
                    "SELECT 1 FROM solution12_lifecycle WHERE json_extract(body,'$.state') IN('tested','approved') AND json_extract(body,'$.evidence') IS NOT NULL LIMIT 1"
                ).fetchone()
            )
        environment = getattr(self, "solution_environment85", None)
        runtimes = list(getattr(environment, "runtimes", {}).values())
        live, readiness, why = False, "unprepared", "owned_solution_environment_unprepared"
        if runtimes:
            readiness, why = "unavailable", "solution_environment_unavailable"
            for runtime in runtimes[:32]:
                try:
                    from .solution_lifecycle85 import KIND

                    if runtime.evidence_kind != KIND:
                        continue
                    runtime.require_current()
                    live, readiness, why = (
                        bool(enabled),
                        "available" if enabled else "stopped",
                        None if enabled else "execution_disabled",
                    )
                    if live:
                        break
                except Exception as exc:
                    code = str(getattr(exc, "code", "solution_readiness_unknown"))
                    why = code if __import__("re").fullmatch("[a-z0-9_]{1,96}", code) else "solution_readiness_unknown"
                    readiness = (
                        "unavailable"
                        if why
                        in {
                            "solution_engine_ended",
                            "solution_authority_changed",
                            "solution_environment_unavailable",
                            "solution_parent_unavailable",
                        }
                        else "unknown"
                    )
        result["solutions12"] = {
            "implemented": True,
            "available": True,
            "qualified": False,
            "version": 3,
            "reason": why,
            "ready": live,
            "live_ready": live,
            "readiness_state": readiness,
            "historical_qualified": historical_solution,
            "observation": "local_registration_and_owned_end_receipts_only_recheck_before_GO",
        }
        result["context09"] = {
            "implemented": True,
            "available": True,
            "qualified": False,
            "version": 1,
            "reason": "exact_method_qualification_required",
        }
        if self.native_selected():
            result["inference"]["available"] = bool(enabled)
            result["inference"]["reason"] = "native_admission_monitoring" if enabled else "execution_disabled"
            result["model_preparation"]["available"] = bool(enabled)
            result["model_preparation"]["reason"] = "native_admission_monitoring" if enabled else "execution_disabled"
        result["resource_boundary"] = {
            "implemented": True,
            "available": False,
            "qualified": False,
            "reason": "host_boundary_unproven",
            "version": 1,
        }
        from spl.daemon.admission11 import PROFILE

        result["admission11"] = {
            **PROFILE,
            "implemented": True,
            "available": self.native_selected(),
            "qualified": False,
            "reason": "exact_profile_selection_and_current_admission_required",
        }
        result["scheduler"] = {
            "implemented": True,
            "available": True,
            "qualified": False,
            "reason": "once_daily_skip300_no_overlap",
            "version": 1,
        }
        result["inbox"] = {**result["scheduler"], "reason": "local_revision_bound_input"}
        result["mcp"] = {
            "implemented": True,
            "available": True,
            "qualified": False,
            "version": 1,
            "transport": "stdio",
            "protocol_version": "2025-11-25",
            "default_enabled": False,
            "reason": "explicit_scoped_connection_required",
        }
        return result

    def _snapshot(self, draft: dict[str, Any], core_id: str, *, authorized: bool = True) -> dict[str, Any]:
        validate("core_object_version_id", core_id)
        if not self.registry.exists(core_id):
            raise PersonalError(ErrorCode.PIN_MISSING)
        ctx: dict[str, Any] = {
            "revision": 1,
            "route": "deterministic_core",
            "object_version_ids": [core_id],
            "solution_ref": None,
            "model_pin": None,
            "tool_digests": [],
            "validator_digests": [],
        }
        if self.engine is not None and core_id == self.engine.profile["core_version_id"]:
            profile = self.store.profile(self.engine.profile_digest, authorized=authorized)
            ctx["tool_digests"] = [profile["tool_digest"]]
        # Legacy Core drafts still pass the shared dispatch provenance guard.
        # Bind their deterministic context exactly as current Task drafts do.
        policy = self.context.policies.active(role="assistant")
        plan = self.context.assemble(
            draft["payload"]["text"],
            [],
            policy,
            {},
            None,
            deterministic_route=True,
        )
        ctx.update(
            resource_profile=self.host.execution_profile(),
            policy_ref={"id": policy["id"], "revision": policy["revision"]},
            context_plan_digest=plan["digest"],
        )
        result = {
            "draft_id": draft["id"],
            "draft_revision": draft["revision"],
            "payload": draft["payload"],
            "context": ctx,
            "budget_limits": dict(LIMITS),
            "scope": {
                "input_refs": [],
                "tool_digests": list(ctx["tool_digests"]),
                "effects": "read_selected_write_task",
                "output_policy": "new_task_owned",
            },
            "authorization_template_ref": None,
        }
        result["summary_digest"] = digest(result)
        return result

    def draft_view(self, draft: dict[str, Any], core_id: str | None = None) -> dict[str, Any]:
        if self.engine is not None and hasattr(self.engine, "draft_view"):
            view = self.engine.draft_view(draft)
            if view is not None:
                return view
        summary = None
        if draft["launch_summary_digest"]:
            for plan in [{"id": core_id}] if core_id else self.registry.plans():
                try:
                    candidate = self._snapshot(draft, plan["id"], authorized=False)
                    if candidate["summary_digest"] == draft["launch_summary_digest"]:
                        summary = candidate
                        break
                except PersonalError as exc:
                    if exc.code != ErrorCode.PIN_MISSING:
                        raise
        return {
            "draft": draft,
            "summary": summary,
            "request_digest": digest(summary) if summary else None,
            "execution_reason": "runtime_unavailable",
        }

    def save(self, body: dict[str, Any]) -> dict[str, Any]:
        closed(body, {"id", "expected_revision", "text", "core_version_id"})
        integer(body["expected_revision"])
        text_bytes(body["text"])
        if body["id"] is None:
            if body["expected_revision"] != 0:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            entity_id = new_id()
        else:
            validate("personal_id", body["id"])
            entity_id = body["id"]
        draft = {
            "id": entity_id,
            "installation_id": self.store.installation_id,
            "project_id": self.store.project_id,
            "owner_id": self.store.owner_id,
            "revision": body["expected_revision"] + 1,
            "payload": {"kind": "freeform", "text": body["text"], "input_refs": []},
            "lineage": None,
            "launch_summary_digest": None,
        }
        if body["core_version_id"] is not None:
            draft["launch_summary_digest"] = self._snapshot(draft, body["core_version_id"])["summary_digest"]
        saved = self.store.save_draft(draft, expected_revision=body["expected_revision"])
        return self.draft_view(saved, body["core_version_id"])

    def drafts(self) -> list[dict[str, Any]]:
        with self.store.transaction() as conn:
            ids = [r[0] for r in conn.execute("SELECT id FROM drafts ORDER BY rowid DESC LIMIT 100")]
        return [self.draft_view(self.store.draft(i)) for i in ids]

    def tasks(self, archived: str = "false") -> list[dict[str, Any]]:
        if archived not in {"false", "true", "all"}:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        with self.store.transaction() as conn:
            # Filter before the bound. Attention with a hold can never be hidden.
            where = (
                ""
                if archived == "all"
                else "WHERE coalesce(a.archived,0)="
                + (
                    "1"
                    if archived == "true"
                    else "0 OR t.state NOT IN('succeeded','failed','cancelled','expired') OR EXISTS(SELECT 1 FROM holds h WHERE h.task_id=t.id AND h.resolved=0)"
                )
            )
            rows = conn.execute(
                "SELECT t.id,coalesce(a.archived,0) FROM tasks t LEFT JOIN archives a ON a.task_id=t.id "
                + where
                + " ORDER BY t.created_at DESC,t.id DESC LIMIT 100"
            ).fetchall()
        result = []
        for r in rows:
            task = {**self.store.task(r[0]), "archived": bool(r[1])}
            names = []
            for version in task["context"].get("object_version_ids", [])[:1]:
                try:
                    names.append(self.registry.store.opaque_source(version)["entrypoint"])
                except (ValueError, KeyError):
                    pass
            task["display"] = {"function": names[0] if names else None, "device": "This computer"}
            result.append(task)
        return result

    def outcome(self, key: str, hashed: str) -> dict[str, Any]:
        out = self.store.lookup_operation(self.store.owner_id, "admit", key, hashed)
        if out["status"] in TERMINAL:
            self.store.settle_intent(
                self.store.owner_id, "admit", key, hashed, commit_id=out["commit_id"], revision=out["revision"]
            )
        pending = self.store.pending_intent(self.store.owner_id, "admit")
        if out["status"] == "accepted" and self.engine is not None and hasattr(self.engine, "accepted"):
            self.engine.accepted(self.store.task(out["task_id"]))
        return {
            "outcome": out,
            "settled": out["status"] in TERMINAL and (not pending or pending["key"] != key),
            "task": self.store.task(out["task_id"]) if out["status"] == "accepted" else None,
            "execution_reason": "runtime_unavailable",
        }

    def pending(self) -> dict[str, Any]:
        old = self.store.pending_intent(self.store.owner_id, "admit")
        if not old:
            return {"correlation": None, "operation": None}
        return {
            "correlation": {k: old[k] for k in ["key", "digest", "draft_id", "draft_revision"]},
            "operation": self.outcome(old["key"], old["digest"]),
        }

    def intent(self, body: dict[str, Any]) -> dict[str, Any]:
        closed(
            body, {"request_key", "request_digest", "draft_id", "draft_revision", "core_version_id", "summary_digest"}
        )
        validate("personal_id", body["request_key"])
        integer(body["draft_revision"], minimum=1)
        validate("personal_id", body["draft_id"])
        validate("core_object_version_id", body["core_version_id"])
        validate("artifact_pin", {"id": body["request_key"], "sha256": body["request_digest"]})
        key, hashed = body["request_key"], body["request_digest"]
        with self.lock:
            # Replays resolve the durable original identity before current pins.
            with self.store.transaction() as conn:
                correlation = conn.execute(
                    "SELECT * FROM correlations WHERE caller=? AND operation='admit' AND key=?",
                    (self.store.owner_id, key),
                ).fetchone()
                operation = conn.execute(
                    "SELECT * FROM operations WHERE caller=? AND operation='admit' AND key=?",
                    (self.store.owner_id, key),
                ).fetchone()
            if correlation or operation:
                row = correlation if correlation else operation
                if row["digest"] != hashed:
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                if correlation and (correlation["draft_id"], correlation["draft_revision"]) != (
                    body["draft_id"],
                    body["draft_revision"],
                ):
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                if operation and operation["snapshot"]:
                    original = decode(operation["snapshot"])
                    if (original["summary_digest"], original["context"]["object_version_ids"]) != (
                        body["summary_digest"],
                        [body["core_version_id"]],
                    ):
                        raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                # An orphan is unknown, never reconstructed/registered by retry.
                return self.outcome(key, hashed)
            saved = self.store.draft(body["draft_id"], body["draft_revision"])
            snap = self._snapshot(saved, body["core_version_id"])
            if (
                digest(snap) != hashed
                or snap["summary_digest"] != body["summary_digest"]
                or saved["launch_summary_digest"] != body["summary_digest"]
            ):
                raise PersonalError(ErrorCode.SUMMARY_CHANGED)
            self.store.record_intent(
                self.store.owner_id, "admit", key, hashed, draft_id=saved["id"], draft_revision=saved["revision"]
            )
            self.store._hit("local_after_record_before_register")
            try:
                self.store.register_operation(self.store.owner_id, "admit", key, snap)
            except PersonalError as exc:
                if exc.code not in REFUSALS:
                    raise
                self.store.refuse_registration(self.store.owner_id, "admit", key, hashed, reason=exc.code.value)
            return self.outcome(key, hashed)

    def admit(self, key: str, hashed: str, *, queue_consent: bool = True) -> dict[str, Any]:
        with self.lock:
            old = self.store.lookup_operation(self.store.owner_id, "admit", key, hashed)
            if old["status"] in TERMINAL:
                return self.outcome(key, hashed)
            if old["status"] != "pending" or old["observation"] == "unknown":
                return self.outcome(key, hashed)
            # One owned control is the only browser admission authority; this
            # lock serializes its capacity check and CommitA across requests.
            try:
                criteria = (
                    self.engine.criteria(key, hashed)
                    if self.engine is not None and hasattr(self.engine, "criteria")
                    else None
                )

                def guard(conn):
                    observed = conn.execute(
                        "SELECT observation FROM operations WHERE caller=? AND operation='admit' AND key=?",
                        (self.store.owner_id, key),
                    ).fetchone()
                    if observed is None or observed[0] != "known":
                        raise PersonalError(ErrorCode.RECEIPT_PENDING)
                    if conn.execute("SELECT count(*) FROM tasks WHERE state='queued'").fetchone()[0] >= 32:
                        raise PersonalError(ErrorCode.QUEUE_FULL)
                    if not life["execution_enabled"] and not queue_consent:
                        raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)

                with self.host.transaction() as hc:
                    life = self.host._lifecycle(hc)
                    from spl.daemon.solution_scope85 import reserve_task

                    with self.store.transaction() as tc:
                        row = tc.execute(
                            "SELECT snapshot FROM operations WHERE caller=?AND operation='admit'AND key=?",
                            (self.store.owner_id, key),
                        ).fetchone()
                        scoped_snapshot = decode(row[0]) if row and row[0] else None
                    if scoped_snapshot is not None:
                        scoped_intent = reserve_task(self.host, self.store, key, scoped_snapshot, connection=hc)
                        if scoped_intent is not None:
                            hc.commit()  # durable before Personal; SAME Host gate remains held
                    self.store.admit(self.store.owner_id, "admit", key, hashed, criteria=criteria, _guard=guard)
            except PersonalError as exc:
                if exc.code not in REFUSALS | {
                    ErrorCode.QUEUE_FULL,
                    ErrorCode.RUNTIME_UNAVAILABLE,
                    ErrorCode.BUDGET_EXHAUSTED,
                }:
                    raise
                self.store.reject_admission(self.store.owner_id, "admit", key, hashed, reason=exc.code.value)
            return self.outcome(key, hashed)

    def close_intent(self, key: str, hashed: str) -> dict[str, Any]:
        with self.lock:
            self.store.close_operation(self.store.owner_id, "admit", key, hashed)
            return self.outcome(key, hashed)
