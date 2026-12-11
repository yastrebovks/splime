"""Per-task model transport; existing LocalPython/LocalAI remain owners."""

from .workload_limits import current as workload_limits
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
from threading import Thread, Event
import time
from uuid import UUID

from spl.model_client import private_json, write_private
from .local_python.service import PythonFailure
from .errors import PersonalError
from .local_auth import LocalFailure

FINISHED = {"succeeded", "failed", "cancelled", "unknown", "interrupted"}


def checked_access(ai, value):
    if isinstance(value, dict) and ("tasks" in value or "max_calls" in value or "max_tokens" in value):
        if set(value) - {"profiles", "calls", "tokens", "max_calls", "max_tokens", "tasks"}:
            raise PythonFailure("model_access_invalid", 422, "Unknown model access field.")
        from .model_task_calls import checked_tasks

        tasks = checked_tasks(ai, value.get("tasks", {}))
        profiles = value.get("profiles", [])
        legacy = {
            "profiles": profiles,
            "calls": value.get("max_calls", value.get("calls", 8)),
            "tokens": value.get("max_tokens", value.get("tokens", 8192)),
        }
        if (
            not isinstance(profiles, list)
            or any(not isinstance(p, str) for p in profiles)
            or type(legacy["calls"]) is not int
            or not 1 <= legacy["calls"] <= workload_limits(ai.service)["function_calls"]
            or type(legacy["tokens"]) is not int
            or not 1 <= legacy["tokens"] <= workload_limits(ai.service)["tokens"]
        ):
            raise PythonFailure("model_access_invalid", 422, "Choose finite Function model call and token budgets.")
        if profiles:
            checked_access(ai, legacy)
        elif not tasks:
            raise PythonFailure("model_access_invalid", 422, "Choose chat profiles or task permissions.")
        return {**legacy, "tasks": tasks}
    if (
        not isinstance(value, dict)
        or set(value) != {"profiles", "calls", "tokens"}
        or not isinstance(value["profiles"], list)
        or not 1 <= len(value["profiles"]) <= 8
        or any(not isinstance(p, str) for p in value["profiles"])
        or len(set(value["profiles"])) != len(value["profiles"])
        or type(value["calls"]) is not int
        or not 1 <= value["calls"] <= workload_limits(ai.service)["function_calls"]
        or type(value["tokens"]) is not int
        or not 1 <= value["tokens"] <= workload_limits(ai.service)["tokens"]
    ):
        raise PythonFailure(
            "model_access_invalid", 422, "Choose chat profiles, 1–64 calls and a finite token budget up to 262144."
        )
    for profile in value["profiles"]:
        if profile != "auto" and ai.profile(profile)["kind"] != "chat":
            raise PythonFailure(
                "model_access_invalid", 422, "Function model access requires chat profiles, not embeddings."
            )
    return deepcopy(value)


class ModelCalls:
    def __init__(self, python):
        self.python, self.service = python, python.service
        self.scopes = {}
        self.recovery_stop = Event()
        self.recovery_thread = None

    def plan(self, saved, arguments=None):
        """Resolve existing approved access without creating a runtime scope."""
        from .model_task_calls import pin_access
        from .task_catalog import ready_candidates
        from .validation import digest
        from .chat_settings import capture_configuration

        allowed = checked_access(self.service.local_ai, saved["model_access"])
        # Only this reviewed official recipe declares this exact input branch.
        # Arbitrary owner code never gains inferred or widened permissions.
        if (
            saved.get("generated_by", {}).get("name") == "splime-official"
            and saved["generated_by"].get("recipe_id") == "meeting-notes"
            and isinstance((arguments or {}).get("transcript"), dict)
            and arguments["transcript"].get("segments")
        ):
            allowed["tasks"] = {}
        access = pin_access(self.service, allowed)
        ready, _ = ready_candidates(self.service)
        available = {p["id"]: p for p in ready}
        profiles = []
        stages = [
            ("chat", p, {"calls": access["calls"], "tokens": access["tokens"]}) for p in access.get("profiles", [])
        ]
        stages += [
            (task, p, {k: v for k, v in rule.items() if k != "profiles"})
            for task, rule in access.get("tasks", {}).items()
            for p in rule["profiles"]
        ]
        for task, entity, limits in stages:
            if entity not in available or task not in available[entity].get("ready_tasks", available[entity]["tasks"]):
                raise PythonFailure(
                    "task_model_not_ready",
                    409,
                    "The selected "
                    + task
                    + " profile "
                    + entity
                    + " is unavailable. Set up and check that exact model, or explicitly review a different selection.",
                )
            p = available[entity]
            placement = self.service.placements.resolve(p)
            if placement is None:
                raise PythonFailure(
                    "placement_consent_required",
                    403,
                    "Review the placement of " + p["title"] + " before running this Function.",
                )
            profiles.append(
                {
                    "task": task,
                    "id": entity,
                    "title": p["title"],
                    "revision": p["revision"],
                    "placement": placement["placement"],
                    "placement_id": placement["id"],
                    "limits": limits,
                }
            )
        configuration = {p: capture_configuration(self.service, p) for p in access.get("profiles", [])}
        value = {
            "function_id": saved["id"],
            "source_digest": saved["source_digest"],
            "access": access,
            "profiles": profiles,
            "configuration": configuration,
        }
        return {**value, "digest": digest(value)}

    def prepare(self, saved, entity, directory, *, bound_access=None):
        if not saved.get("model_access"):
            return None
        root = directory / "model-control"
        root.mkdir(mode=0o700)
        cap = secrets.token_urlsafe(32)
        from .model_task_calls import pin_access

        access = (
            deepcopy(bound_access)
            if bound_access is not None
            else pin_access(self.service, checked_access(self.service.local_ai, saved["model_access"]))
        )
        from .chat_settings import capture_configuration

        configurations = {p: capture_configuration(self.service, p) for p in access.get("profiles", [])}
        self.scopes[entity] = {
            "access": access,
            "chat_configurations": configurations,
            "solution_id": saved["id"],
            "digest": saved["execution_digest"],
            "cap_hash": hashlib.sha256(cap.encode()).hexdigest(),
            "directory": root,
            "operations": {},
            "inbox_scan": None,
            "closed": False,
            "expires_at": time.time() + 86400,
        }
        return {
            "token_limit": access["tokens"],
            "directory": str(root),
            "capability": cap,
            "chat_profile": access.get("chat_profile"),
            "chat_profiles": {
                p: {
                    "profile_id": p,
                    "configuration": c,
                    "max_prompt_bytes": workload_limits(self.service)["request_bytes"] // 2,
                    "max_output_tokens": workload_limits(self.service)["output_tokens"],
                }
                for p, c in configurations.items()
            },
        }

    def _guard(self, entity):
        scope = self.scopes[entity]
        p = self.python
        with p.lock:
            if (
                scope["closed"]
                or p.closing
                or getattr(self.service, "_closing", False)
                or time.time() >= scope["expires_at"]
            ):
                raise PythonFailure("task_model_revoked", 403, "The calling Function has ended or was cancelled.")
            task = p._get("tasks", entity)
            if task["state"] in FINISHED | {"cancelling", "timed_out"} or (p.root / entity / "cancel").exists():
                raise PythonFailure("task_model_revoked", 403, "The calling Function has ended or was cancelled.")
            saved = p._get("solutions", scope["solution_id"])
            if saved["state"] != "approved" or saved["execution_digest"] != scope["digest"]:
                raise PythonFailure("task_model_revoked", 403, "Function model access was revoked or changed.")
            if task.get("mcp_connection_id"):
                try:
                    connection = self.service.registry_mcp.connection(task["mcp_connection_id"])
                except (PersonalError, LocalFailure) as exc:
                    raise PythonFailure(
                        "task_model_revoked", 403, "The originating MCP connection is no longer available."
                    ) from exc
                if saved["function_ref"] not in connection["exports"]:
                    raise PythonFailure("task_model_revoked", 403, "The originating Function export was revoked.")
            return task

    def _response(self, entity, op, value):
        write_private(self.scopes[entity]["directory"] / op / "response.json", value)

    def _change(self, entity, op, **changes):
        p = self.python
        with p.lock:
            task = p._get("tasks", entity)
            call = next(c for c in task["model_calls"] if c["operation_id"] == op)
            call.update(changes)
            p._put("tasks", task)
            return deepcopy(call)

    @staticmethod
    def _close_inbox(scope):
        scan = scope.pop("inbox_scan", None)
        if scan is not None:
            scan.close()

    def _inbox(self, scope, quantum):
        # Keep a lazy position across pumps. Restarting every bounded scan at
        # the directory prefix can starve a new request behind known folders.
        scan = scope.get("inbox_scan")
        if scan is None:
            scan = scope["inbox_scan"] = os.scandir(scope["directory"])
        for _ in range(quantum):
            try:
                entry = next(scan)
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
            except StopIteration:
                self._close_inbox(scope)
                return
            except OSError:
                self._close_inbox(scope)
                raise
            yield Path(entry.path)

    def _read_cancel(self, entity, op):
        scope = self.scopes[entity]
        control = scope["operations"].get(op)
        if control is None or control.get("end_confirmed") or control.get("cancelled"):
            return
        folder = scope["directory"] / op
        if folder.is_symlink() or not folder.is_dir():
            return
        cancel = folder / "cancel.json"
        if not cancel.is_file():
            return
        try:
            value = private_json(cancel, limit=1024)
        except (OSError, ValueError):
            return
        if isinstance(value, dict) and self._cap(scope, value.get("capability")):
            self._cancel(entity, op)

    def pump(self, entity):
        if entity not in self.scopes:
            return
        scope = self.scopes[entity]
        p = self.python
        with p.lock:
            task = p._get("tasks", entity)
            if p.closing or task["state"] == "cancelling" or (p.root / entity / "cancel").exists():
                scope["closed"] = True
            maximum = scope["access"]["calls"] + sum(
                rule.get("max_calls", 0) for rule in scope["access"].get("tasks", {}).values()
            )
            accepted = task.get("model_calls", [])
            # Accepted calls are bounded by approved access. Check their cancel
            # files directly so an unrelated inbox prefix cannot delay Stop.
            for call in accepted:
                self._read_cancel(entity, call["operation_id"])
            # A known accepted prefix and one approved discovery quantum fit in
            # this pump. Denied/malformed operations never enlarge its work.
            for folder in self._inbox(scope, maximum + len(accepted)):
                if folder.is_symlink() or not folder.is_dir():
                    continue
                try:
                    valid = str(UUID(folder.name)) == folder.name
                except ValueError:
                    valid = False
                if not valid:
                    continue
                op = folder.name
                if op in scope["operations"]:
                    self._read_cancel(entity, op)
                    continue
                try:
                    request = private_json(
                        folder / "request.json", limit=workload_limits(self.service)["request_bytes"]
                    )
                except FileNotFoundError:
                    continue
                except (OSError, ValueError):
                    scope["operations"][op] = {"thread": None, "cancelled": False}
                    self._response(
                        entity,
                        op,
                        {
                            "id": op,
                            "state": "failed",
                            "request_end_confirmed": True,
                            "end_confirmed": True,
                            "error": "Invalid or oversized task model request.",
                        },
                    )
                    continue
                scope["operations"][op] = {"thread": None, "cancelled": False}
                try:
                    self._guard(entity)
                    if (
                        not isinstance(request, dict)
                        or set(request) != {"operation_id", "capability", "value", "main_thread"}
                        or request["operation_id"] != op
                        or not self._cap(scope, request["capability"])
                        or type(request["main_thread"]) is not bool
                    ):
                        raise PythonFailure("task_model_scope", 403, "Invalid task model capability.")
                    if not isinstance(request["value"], dict):
                        raise PythonFailure("invalid_schema", 400, "Provide a model request object.")
                    if "task" in request["value"]:
                        from .model_task_calls import accept, run

                        value, limits, reserved = accept(self, entity, op, request, task)
                        thread = Thread(
                            target=run,
                            args=(self, entity, op, value, limits, reserved),
                            daemon=True,
                            name="function-task-" + op,
                        )
                        scope["operations"][op]["thread"] = thread
                        thread.start()
                        continue
                    if not scope["access"]["profiles"]:
                        raise PythonFailure(
                            "task_model_scope", 403, "This Function has task permissions but no approved chat profiles."
                        )
                    value = deepcopy(request["value"])
                    if value.get("profile_id") in (None, "auto"):
                        value["profile_id"] = scope["access"].get("chat_profile", scope["access"]["profiles"][0])
                    if value["profile_id"] not in scope["access"]["profiles"]:
                        raise PythonFailure(
                            "task_model_scope", 403, "This profile is outside approved Function model access."
                        )
                    # Validate before publishing an accepted operation. This never loads a model.
                    self.service.local_ai.generate_value(value)
                    if task["model_usage"]["calls"] >= scope["access"]["calls"]:
                        raise PythonFailure("task_model_calls", 429, "The Function model call budget was exhausted.")
                    task["model_usage"]["calls"] += 1
                    task["model_calls"].append(
                        {
                            "operation_id": op,
                            "profile_id": value["profile_id"],
                            "state": "queued",
                            "created_at": time.time(),
                            "main_thread": request["main_thread"],
                            "request_end_confirmed": False,
                            "generation_id": None,
                            "reserved_tokens": 0,
                            "billed_tokens": 0,
                        }
                    )
                    p._put("tasks", task)
                    thread = Thread(
                        target=self._run, args=(entity, op, value), daemon=True, name="function-model-" + op
                    )
                    scope["operations"][op]["thread"] = thread
                    thread.start()
                except (PythonFailure, TypeError, ValueError, KeyError) as exc:
                    scope["operations"][op]["end_confirmed"] = True
                    if getattr(exc, "limit_reason", None):
                        task = p._get("tasks", entity)
                        task["limit_reason"] = exc.limit_reason
                        p._put("tasks", task)
                    self._response(
                        entity,
                        op,
                        {
                            "id": op,
                            "state": "failed",
                            "request_end_confirmed": True,
                            "end_confirmed": True,
                            "error": getattr(exc, "public_message", "Invalid task model request."),
                            "error_code": getattr(exc, "code", "task_model_invalid"),
                            "limit_reason": getattr(exc, "limit_reason", None),
                        },
                    )
            if scope["closed"]:
                self._close_inbox(scope)

    @staticmethod
    def _cap(scope, cap):
        return (
            isinstance(cap, str)
            and len(cap) <= 128
            and secrets.compare_digest(hashlib.sha256(cap.encode()).hexdigest(), scope["cap_hash"])
        )

    def _cancel(self, entity, op):
        control = self.scopes[entity]["operations"][op]
        if control.get("end_confirmed") or control.get("cancelled"):
            return
        control["cancelled"] = True
        if control.get("generation_id"):
            self.service.local_ai.cancel(control["generation_id"])
        if control.get("task_model_id"):
            self.service.task_models.cancel(control["task_model_id"])

    def revoke(self, entity):
        scope = self.scopes.get(entity)
        if not scope:
            return
        with self.python.lock:
            scope["closed"] = True
            self._close_inbox(scope)
            for op in scope["operations"]:
                self._cancel(entity, op)

    def _aborted(self, entity, op):
        try:
            self._guard(entity)
        except PythonFailure:
            return True
        return self.scopes[entity]["operations"][op]["cancelled"]

    def _phase(self, entity, op, state, reason=None):
        call = self._change(entity, op, state=state, queue_reason=reason)
        self._response(entity, op, {"id": op, "state": state, "queue_reason": reason, "request_end_confirmed": False})

    def _run(self, entity, op, value):
        from .agents import StopAgent
        from .model_catalog import ModelError
        from .local_ai import count_prompt
        from .token_limits import capacity, budget_reason
        import http.client

        p = self.python
        scope = self.scopes[entity]
        ai = None
        generation = None
        bound = 0
        agent_charged = False
        agent_id = None
        failure = None
        actual = 0
        proven = False
        limit = None
        function_reserved = False
        try:
            task = self._guard(entity)
            agent_id = task.get("agent_run_id")
            payload = self.service.local_ai.generate_value(value)
            ai = self.service.local_ai.runtime_for(value["profile_id"])
            waits = self.service.agents._check(agent_id).get("wait_timeouts", {}) if agent_id else {}
            queue_seconds = waits.get("queue_seconds", 1800)
            queue_deadline = time.monotonic() + queue_seconds
            while not ai.request_lock.acquire(timeout=0.05):
                if time.monotonic() >= queue_deadline:
                    raise PythonFailure("task_model_queue_timeout", 409, "The Function model queue wait timed out.")
                if self._aborted(entity, op):
                    raise PythonFailure("task_model_revoked", 403, "The calling Function was cancelled.")
                self._phase(entity, op, "queued", ai._queue_reason("a model slot"))
            try:
                self._guard(entity)
                ai.load(
                    {
                        "profile_id": value["profile_id"],
                        "configuration": scope["chat_configurations"][value["profile_id"]],
                    },
                    aborted=lambda: self._aborted(entity, op),
                    queue_seconds=max(0.1, queue_deadline - time.monotonic()),
                    on_admitted=lambda: self._phase(entity, op, "loading"),
                    on_resource_wait=lambda reason: self._phase(entity, op, "queued", reason),
                )
                self._guard(entity)
                self._phase(entity, op, "generating")
                input_bound = count_prompt(ai, payload)
                agent_remaining = None
                if agent_id:
                    agent = self.service.agents._check(agent_id)
                    agent_remaining = (
                        agent["budgets"]["tokens"] - agent["usage"]["tokens"] - agent["allocation"]["tokens"]
                    )
                with p.lock:
                    task = self._guard(entity)
                    remaining = scope["access"]["tokens"] - task["model_usage"]["tokens"]
                    maximum, limit = capacity(
                        input_bound, ai.loaded["context_tokens"], payload["max_tokens"], agent_remaining, remaining
                    )
                    if agent_id and limit["kind"] == "agent_budget":
                        parent_reason = budget_reason(agent)
                        limit = {**parent_reason, **limit, "message": parent_reason["message"]}
                    limit["output_limit_owner"] = "function"
                    if maximum < 1:
                        error = PythonFailure(
                            "task_model_tokens" if limit["kind"] != "context_limit" else "context_length_exceeded",
                            429,
                            limit["message"],
                        )
                        error.limit_reason = limit
                        raise error
                    bound = input_bound + maximum
                    task["model_usage"]["tokens"] += bound
                    p._put("tasks", task)
                    function_reserved = True
                    self._change(entity, op, reserved_tokens=bound, input_bound=input_bound, output_limit=maximum)
                # The Agent owns its existing budget. Never acquire its lock inside the resource fence.
                if agent_id:
                    self.service.agents._reserve_model(
                        agent_id,
                        entity + ":" + op,
                        bound,
                        source="function",
                        input_bound=input_bound,
                        output_limit=maximum,
                    )
                    agent_charged = True
                payload.update(max_tokens=maximum, session_id="function-" + entity, cache=False)

                def accepted(record):
                    self._change(entity, op, generation_id=record["id"])
                    scope["operations"][op]["generation_id"] = record["id"]

                with p.lock:
                    self._guard(entity)
                    if self._aborted(entity, op):
                        raise PythonFailure(
                            "task_model_revoked", 403, "The model request was cancelled before dispatch."
                        )
                    generation = ai.chat(
                        payload,
                        request_label="Function " + task["name"],
                        on_accepted=accepted,
                        guard=lambda: self._guard(entity),
                        queue_seconds=queue_seconds,
                        configuration=scope["chat_configurations"][value["profile_id"]],
                    )
            finally:
                ai.request_lock.release()
            while True:
                generation = ai.generation(generation["id"])
                if generation.get("finish_reason") == "length" or generation.get("error_code") == "model_output_limit":
                    generation = {
                        **generation,
                        "limit_reason": limit,
                        **({"error": limit["message"]} if generation["state"] == "failed" else {}),
                    }
                if self._aborted(entity, op) and generation["state"] not in FINISHED:
                    ai.cancel(generation["id"])
                scope["operations"][op]["end_confirmed"] = bool(generation["request_end_confirmed"])
                self._change(
                    entity,
                    op,
                    state=generation["state"],
                    queue_reason=generation.get("queue_reason"),
                    input_tokens=generation["input_tokens"],
                    output_tokens=generation["output_tokens"],
                    limit_reason=generation.get("limit_reason"),
                    request_end_confirmed=bool(generation["request_end_confirmed"]),
                )
                self._response(entity, op, generation)
                if generation["state"] in FINISHED:
                    break
                time.sleep(0.03)
            proven = bool(generation["request_end_confirmed"])
            known = proven and generation.get("usage_confirmed")
            actual = (
                0
                if proven and generation.get("native_dispatch_started") is False
                else generation["input_tokens"] + generation["output_tokens"]
                if known
                else bound
            )
            if generation.get("finish_reason") == "length" or generation.get("error_code") == "model_output_limit":
                self._change(entity, op, limit_reason=limit)
                with p.lock:
                    task = p._get("tasks", entity)
                    task["limit_reason"] = limit
                    p._put("tasks", task)
            if actual > bound:
                raise PythonFailure("task_model_usage", 500, "Runtime usage exceeded the Function reservation.")
        except (
            PythonFailure,
            StopAgent,
            PersonalError,
            ModelError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            sqlite3.Error,
            http.client.HTTPException,
        ) as exc:
            failure = {
                "error": getattr(exc, "public_message", None) or getattr(exc, "message", None) or str(exc),
                "error_code": getattr(exc, "code", "function_model_failed"),
            }
            if getattr(exc, "limit_reason", None):
                failure["limit_reason"] = exc.limit_reason
            if generation is None:
                call = next(c for c in p._get("tasks", entity)["model_calls"] if c["operation_id"] == op)
                if call.get("generation_id"):
                    generation = ai.generation(call["generation_id"])
            if generation is None:
                proven = True
                actual = 0
            else:
                ai.cancel(generation["id"])
                deadline = time.monotonic() + 7
                while time.monotonic() < deadline:
                    generation = ai.generation(generation["id"])
                    if generation["state"] in FINISHED:
                        break
                    time.sleep(0.03)
                proven = bool(generation.get("request_end_confirmed"))
                actual = (
                    0
                    if proven and generation.get("native_dispatch_started") is False
                    else generation["input_tokens"] + generation["output_tokens"]
                    if proven and generation.get("usage_confirmed")
                    else bound
                )
        finally:
            # Unknown native END retains the full token hold. A request never accepted by chat has no native effect.
            charged = actual if proven else bound
            if agent_charged:
                self.service.agents._settle_model(
                    agent_id, entity + ":" + op, generation, undispatched=generation is None
                )
                self.service.agents._event(
                    agent_id,
                    "function_model",
                    task_id=entity,
                    operation_id=op,
                    profile_id=value["profile_id"],
                    generation_id=generation["id"] if generation else None,
                    input_tokens=generation.get("input_tokens", 0) if generation else 0,
                    output_tokens=generation.get("output_tokens", 0) if generation else 0,
                    billed_tokens=charged,
                    end_confirmed=proven,
                    usage_confirmed=bool((generation or {}).get("usage_confirmed")),
                    limit_reason=(failure or {}).get("limit_reason")
                    or (limit if (generation or {}).get("finish_reason") == "length" else None),
                    error=(failure or {}).get("error") or (generation or {}).get("error"),
                )
            with p.lock:
                task = p._get("tasks", entity)
                if function_reserved:
                    task["model_usage"]["tokens"] -= bound - charged
                if (failure or {}).get("limit_reason"):
                    task["limit_reason"] = failure["limit_reason"]
                p._put("tasks", task)
                cancelled = scope["operations"][op]["cancelled"]
                state = (
                    ("cancelled" if cancelled else "failed") if failure else (generation or {}).get("state", "failed")
                )
                if not proven:
                    state = "unknown"
                changes = {
                    "state": state,
                    "request_end_confirmed": proven,
                    "billed_tokens": charged,
                    "settled": proven,
                    "usage_confirmed": bool(
                        proven
                        and (
                            (generation or {}).get("usage_confirmed")
                            or generation is None
                            or (generation or {}).get("native_dispatch_started") is False
                        )
                    ),
                    "input_tokens": (generation or {}).get("input_tokens", 0),
                    "output_tokens": (generation or {}).get("output_tokens", 0),
                }
                if failure:
                    changes.update(failure)
                self._change(entity, op, **changes)
                response = {
                    **(generation or {}),
                    "id": op,
                    "state": state,
                    "request_end_confirmed": proven,
                    **(failure or {}),
                }
                self._response(entity, op, response)

    def waiting(self, entity):
        if entity not in self.scopes:
            return None
        task = self.python._get("tasks", entity)
        active = [c for c in task.get("model_calls", []) if c["state"] not in FINISHED]
        main = [c for c in active if c.get("main_thread")]
        queued = bool(main) and all(c["state"] == "queued" for c in active)
        reason = next((c.get("queue_reason") for c in main if c.get("queue_reason")), None) if queued else None
        # Only this owner writes the supervisor clock projection; user results cannot assert it.
        write_private(
            self.python.root / entity / "model-wait.json",
            {"queued": queued, "queue_reason": reason, "sampled_at": time.time()},
        )
        return reason if queued else None

    def drain(self, entity, *, seconds=8):
        self.revoke(entity)
        scope = self.scopes.get(entity)
        if not scope:
            return True
        deadline = time.monotonic() + seconds
        for control in scope["operations"].values():
            thread = control["thread"]
            if thread:
                thread.join(max(0, deadline - time.monotonic()))
        task = self.python._get("tasks", entity)
        ended = self.end_confirmed(task)
        self.python._put("tasks", task)
        return ended

    def end_confirmed(self, task):
        """Reconcile only a recorded native request or its exact process END."""
        ai = getattr(self.service, "local_ai", None)
        for call in task.get("model_calls", []):
            if call.get("request_end_confirmed"):
                continue
            if call.get("task_model_id"):
                service = getattr(self.service, "task_models", None)
                if service:
                    current = service.status(call["task_model_id"])
                    if current["end_confirmed"]:
                        call.update(state=current["state"], request_end_confirmed=True)
                continue
            if not call.get("generation_id"):
                if task.get("python_exit_confirmed"):
                    call.update(state="interrupted", request_end_confirmed=True)
                continue
            if ai is None:
                continue
            g = ai.generation(call["generation_id"])
            runtime = ai.runtime_for(call["profile_id"])
            process_end = (
                runtime.last_runtime.get("exit_confirmed")
                and g.get("process_identity")
                and runtime.last_runtime.get("process_identity") == g["process_identity"]
            )
            undispatched = g["state"] == "interrupted" and not g.get("native_dispatch_started")
            if g.get("request_end_confirmed") or process_end or undispatched:
                call.update(request_end_confirmed=True, state=g["state"] if g["state"] != "unknown" else "interrupted")
        return all(c.get("request_end_confirmed") for c in task.get("model_calls", []))

    def reconcile_recovered(self):
        pending = False
        with self.python.lock:
            for task in self.python.list("tasks"):
                if not task.get("model_calls") or not task.get("python_exit_confirmed") or task["state"] != "unknown":
                    continue
                if self.end_confirmed(task):
                    task.update(
                        state="interrupted",
                        exit_confirmed=True,
                        result=None,
                        recovery={
                            "reason": "model_requests_ended",
                            "action": "Python and model END are confirmed. The interrupted Function was not replayed.",
                        },
                    )
                    self.python._put("tasks", task)
                else:
                    pending = True
        return pending

    def recover(self):
        if not self.reconcile_recovered():
            return

        def settle():
            deadline = time.monotonic() + 10
            while not self.recovery_stop.wait(0.1) and time.monotonic() < deadline:
                if not self.reconcile_recovered():
                    return

        self.recovery_thread = Thread(target=settle, daemon=True, name="function-model-recovery")
        self.recovery_thread.start()

    def close(self):
        self.recovery_stop.set()
        if self.recovery_thread:
            self.recovery_thread.join(2)
        with self.python.lock:
            for scope in self.scopes.values():
                self._close_inbox(scope)
        self.reconcile_recovered()
