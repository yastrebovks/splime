"""Explicit legacy managed composition. Unmanaged daemon behavior is unchanged."""

from __future__ import annotations

from contextlib import contextmanager
from functools import wraps
import hashlib
from pathlib import Path
import subprocess
import sys
import time
from threading import RLock, local
from typing import Any, Callable, Iterator, TypeVar, cast

from spl.personal.dispatch_process import identity
from spl.personal.errors import ErrorCode, PersonalError
from spl.personal.validation import new_id
from .host_resources import HostAccess, tool_demand, validate
from .runtime_backend import VenvBackend

F = TypeVar("F", bound=Callable[..., Any])


def managed_entry(function: F) -> F:
    @wraps(function)
    def wrapped(self: Any, *args: Any, **kwargs: Any) -> Any:
        manager = getattr(self, "host_manager", None)
        if manager is None:
            return function(self, *args, **kwargs)
        if function.__name__ in {"resume_run", "start_remote_run", "run_remote_node"}:
            raise ManagedRefusal(ErrorCode.RUNTIME_UNAVAILABLE)
        if function.__name__ == "start_run":
            for name in [
                "runtimes",
                "runtime_port_adapters",
                "runtime_library_adapter_refs",
                "runtime_library_adapter_sources",
                "adapter_policy",
                "_browser_adapter_admission",
            ]:
                if kwargs.get(name) is not None:
                    raise ManagedRefusal(ErrorCode.RUNTIME_UNAVAILABLE)
            if kwargs.get("custom_remote_allowed") or kwargs.get("source", "auto") not in {"auto", "local"}:
                raise ManagedRefusal(ErrorCode.RUNTIME_UNAVAILABLE)
            kwargs["source"] = "local"  # Managed auto never performs a hidden central import.
        manager.host.require_boundary("managed_entry", always=True)
        with manager.entry(function.__name__):
            return function(self, *args, **kwargs)

    return cast(F, wrapped)


class RefusingPreparation:
    """Direct manager methods cannot start a build/container outside managed admission."""

    BLOCKED = {
        "ensure_ready",
        "rebuild",
        "build_spec",
        "status_for_object",
        "_start_build_thread",
        "_run_logged",
        "_build_environment",
        "prewarm_object",
        "ensure_container",
        "use_container",
        "start_container",
        "worker_command",
        "exec_worker_command",
        "cleanup_stale_containers",
        "prune_images",
        "remove_owned_container",
        "quarantine_owned_container",
        "quarantine_run_containers",
        "quarantine_container",
        "shutdown",
    }

    def __init__(self, target: Any):
        self.target = target

    def __getattr__(self, name: str) -> Any:
        if name in self.BLOCKED:

            def refuse(*args: Any, **kwargs: Any) -> Any:
                raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)

            return refuse
        return getattr(self.target, name)


class ManagedNativeBackend(VenvBackend):
    def status_for_object(self, object_record: dict[str, Any]) -> dict[str, Any]:
        self.check(object_record)
        return {
            "spec_hash": "managed-native-current-python-v1",
            "python_path": str(Path(sys.executable).absolute()),
            "status": "ready",
            "spec": {},
        }

    @staticmethod
    def check(record: dict[str, Any]) -> None:
        if (
            record.get("kind") != "function"
            or record.get("origin") not in {None, "local"}
            or record.get("distributions")
            or record.get("runtime_config", {}).get("mode", "venv") != "venv"
            or Path(str(record.get("env_python", ""))).resolve() != Path(sys.executable).resolve()
        ):
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)

    def ensure_ready(
        self, object_record: dict[str, Any], *, wait: bool = True, retry_failed: bool = False
    ) -> dict[str, Any]:
        self._environment_record = self.status_for_object(object_record)
        return self._environment_record


class ManagedBackendRegistry:
    def __init__(self, manager: Any):
        self.manager = manager

    def backend_for(self, object_record: dict[str, Any]) -> ManagedNativeBackend:
        ManagedNativeBackend.check(object_record)
        return ManagedNativeBackend(self.manager)


class ManagedRuns:
    def __init__(self, runtime: Any, host: HostAccess):
        self.runtime, self.host = runtime, host
        self.scope = "legacy:" + hashlib.sha256(str(runtime.store.home.resolve()).encode()).hexdigest()
        self.thread = local()
        self.runs: dict[str, str] = {}
        self.lock = RLock()

    @contextmanager
    def entry(self, kind: str) -> Iterator[None]:
        if getattr(self.thread, "key", None) is not None:
            yield
            return
        key = "legacy:" + new_id()
        lease = self.host.request(self.scope, key, tool_demand(), consumer={"kind": "legacy", "entry": kind})
        if lease["state"] != "reserved":
            self.host.cancel_wait(key)
            raise ManagedRefusal(ErrorCode.RESOURCE_WAIT)
        self.thread.key = key
        try:
            yield
        finally:
            self.thread.key = None
            with self.lock:
                bound = key in self.runs.values()
            if not bound:
                self.host.release(key)

    def bind(self, run_id: str) -> None:
        key = getattr(self.thread, "key", None)
        if key is None:
            raise PersonalError(ErrorCode.RESOURCE_WAIT)
        self.host.link(key, run_id)
        with self.lock:
            self.runs[run_id] = key

    def prepared(self, state: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            key = self.runs.get(state["id"])
        if key is None:
            raise PersonalError(ErrorCode.RESOURCE_WAIT)
        record = self.runtime.store.get_object_version(state["object_version_id"])
        ManagedNativeBackend.check(record)
        data = state.get("input") or {}
        if any(data.get(k) for k in ["resume", "runtime_port_adapters", "runtime_library_adapters", "runtimes"]):
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
        return state

    def finished(self, run_id: str) -> None:
        with self.lock:
            key = self.runs.pop(run_id, None)
        if key is not None:
            self.host.release(key)

    def process(self, run_id: str, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        from spl._process import run_process_tree

        with self.lock:
            key = self.runs.get(run_id)
        if key is None or not any(run_id in arg for arg in command):
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
        timeout = kwargs.get("timeout")
        kwargs["timeout"] = min(timeout, 5.0) if timeout is not None else 5.0
        deadline = time.monotonic() + kwargs["timeout"]

        # Native Python backend only: no environment/container preparation occurs here.
        @contextmanager
        def start() -> Iterator[Callable[[subprocess.Popen[str]], None]]:
            with self.host.start_fence(key) as bind:

                def on_spawn(child: subprocess.Popen[str]) -> None:
                    # run_process_tree has received READY from the held
                    # supervisor. No payload can start before this bind.
                    witness = identity(child.pid, run_id)
                    if time.monotonic() >= deadline:
                        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                    bind(witness)

                yield on_spawn

        return run_process_tree(command, **kwargs, start_context=start, supervisor_nonce=run_id)


def managed_error(error: PersonalError) -> tuple[dict[str, Any], int]:
    status = {
        "resource_wait": 503,
        "host_authority_conflict": 409,
        "runtime_unavailable": 409,
        "enforcement_unavailable": 422,
        "telemetry_stale": 503,
        "revision_conflict": 412,
        "invalid_schema": 400,
        "queue_full": 429,
    }.get(error.code.value, 503)
    return validate(
        "managed_error_output",
        {
            "schema": "spl.managed-host-error",
            "schema_version": 1,
            "code": error.code.value,
            "error": error.code.value,
            "retryable": False,
            "acceptance": "refused_before_acceptance" if isinstance(error, ManagedRefusal) else "unknown",
            "automatic_replay_allowed": False,
        },
    ), status


class ManagedRefusal(PersonalError):
    """Refusal at the managed public entry, before calling the legacy admission."""


class RefusingAdapters:
    def __init__(self, target: Any):
        self.target = target

    def __getattr__(self, name: str) -> Any:
        if name == "shutdown":
            return self.target.shutdown

        def refuse(*args: Any, **kwargs: Any) -> Any:
            raise ManagedRefusal(ErrorCode.RUNTIME_UNAVAILABLE)

        return refuse
