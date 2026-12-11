"""One serial bounded Task08 controller over07 and the existing Core dispatch bridge."""

from __future__ import annotations
from pathlib import Path
from contextvars import ContextVar, copy_context
from threading import Event, Thread, RLock
from typing import Any
import base64
import hashlib
import io
import json
import sys
import time
import sqlite3
import os
import fcntl

from .database import decode, encode
from .dispatch import DispatchEngine
from .domain import TERMINAL
from .errors import ErrorCode, PersonalError
from .model_catalog import ModelError
from .task_tools import (
    YAML,
    RESULT_SCHEMA,
    PROMPT,
    VALIDATOR,
    VALIDATOR_BODY,
    PHASE_LIMITS,
    numbers,
    expected,
    work,
    tool_authorization,
)
from .validation import canonical, digest, integer, new_id, text_bytes, utc_now, timestamp, validate

LIMITS = {"max_actions": 12, "max_tokens": 8192, "max_active_ms": 600000, "wall_seconds": 86400}
RUNTIME_TERMINAL = {"completed", "failed", "cancelled", "unavailable", "paused", "unknown"}


class TaskExecutor:
    def __init__(self, service: Any):
        self.service = service
        self.store = service.store
        self.host = service.host
        self.registry = service.registry.store
        self.inference = service.inference
        self.stop = Event()
        self.thread = None
        self.lock = RLock()
        self._current_task11 = ContextVar("current_task11", default=None)
        self._operations11 = {}
        self._workers11 = {}
        self._trial11 = None
        self.scan_error = None
        self.fault = lambda _: None
        from spl.daemon.host_resources import safe_file

        self._controller11 = safe_file(self.store.home / "task-controller11.lock")
        try:
            fcntl.flock(self._controller11, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(self._controller11)
            self._controller11 = -1
            raise PersonalError(ErrorCode.HOST_AUTHORITY_CONFLICT) from exc
        try:
            builtin = self._builtin()
            self.profile_digest = builtin["profile"]
            self.profile = self.store.profile(self.profile_digest, authorized=False)
            self.bridge = DispatchEngine(self.store, self.registry, self.profile_digest, host=self.host)
            self._recover()
        except BaseException:
            os.close(self._controller11)
            self._controller11 = -1
            raise

    def _builtin(self) -> dict[str, Any]:
        key = digest({"yaml": YAML, "python": sys.executable, "protocol": "task08-v1"})
        with self.store.transaction() as c:
            r = c.execute("SELECT body FROM task08_builtins WHERE key=?", (key,)).fetchone()
        if r:
            return decode(r[0])
        env = "personal08-" + key[:16]
        self.registry.register_env(env, sys.executable)
        core = self.registry.register_object("personal08_data", "personal08_data", env, yaml_text=YAML)
        profile = self.store.configure_profile(
            self.registry.get_object_version(core["version_id"]), result_schema=RESULT_SCHEMA
        )
        self.store.put_metadata("validator", {**VALIDATOR_BODY, "digest": VALIDATOR})
        value = {"core": core["version_id"], "profile": profile, "validator": VALIDATOR, "implementation": "task08-v1"}
        with self.store.transaction() as c:
            c.execute("INSERT INTO task08_builtins VALUES(?,?)", (key, encode(value)))
        return value

    def start(self) -> None:
        if self.thread is not None:
            return
        self.thread = Thread(target=self._loop, name="personal-task08", daemon=True)
        self.thread.start()

    @property
    def current_task(self):
        return self._current_task11.get()

    @property
    def current_operation(self):
        return self._operations11.get(self.current_task)

    @current_operation.setter
    def current_operation(self, value):
        if self.current_task is not None:
            self._operations11[self.current_task] = value

    def bind_exact_trial11(self, proof):
        from spl.daemon.qualification11 import trial, current

        with trial(self.host, proof):
            body = current(self.host)
            with self.store.transaction() as c:
                if any(c.execute("SELECT 1 FROM tasks WHERE id=?", (tid,)).fetchone() is None for tid in body["tasks"]):
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
        self._trial11 = dict(proof)

    def _run_task11(self, task_id):
        token = self._current_task11.set(task_id)
        try:
            self._step(task_id)
        except Exception as exc:
            from .context_paths import diagnostic

            details = diagnostic(exc)
            primary = details.get("primary") or {}
            refusal = primary.get("admission_refusal") or primary.get("resource_refusal") or {}
            self.scan_error = (
                "io_end_unknown"
                if details.get("physical_io_end_unknown")
                else str(refusal.get("reason", primary.get("code", type(exc).__name__)))
            )
            self._failure(task_id, self.scan_error, details)
        finally:
            self._operations11.pop(task_id, None)
            self._current_task11.reset(token)

    def _loop(self) -> None:
        while not self.stop.wait(0.1):
            try:
                self.host.reconcile()
                self._workers11 = {k: t for k, t in self._workers11.items() if t.is_alive()}
                with self.store.transaction() as c:
                    ids = [
                        r[0]
                        for r in c.execute(
                            "SELECT w.task_id FROM task08_work w JOIN tasks t ON t.id=w.task_id WHERE w.started=1 AND t.state IN('queued','running','waiting_resources','cancel_requested') ORDER BY t.created_at LIMIT 32"
                        )
                    ]
                for task_id in ids:
                    if self.stop.is_set():
                        break
                    if task_id in self._workers11:
                        continue
                    from .restore15 import archived

                    if archived(self.store.home, "task", task_id):
                        continue
                    # A no-GO cancellation is control work, not another compute
                    # slot. Do not starve its existing END/no-effect proof behind
                    # unrelated selected workers. Active workers cancel themselves.
                    if self.store.task(task_id)["state"] == "cancel_requested" or self._cancel_intent(task_id):
                        self._run_task11(task_id)
                        continue
                    if self._trial11:
                        from spl.daemon.qualification11 import trial, current

                        with trial(self.host, self._trial11):
                            body = current(self.host)
                            if task_id in body["tasks"]:
                                if len(self._workers11) >= 3:
                                    continue
                                context = copy_context()
                                t = Thread(
                                    target=lambda tid=task_id, ctx=context: ctx.run(self._run_task11, tid),
                                    name="personal-task11-" + task_id,
                                    daemon=True,
                                )
                                self._workers11[task_id] = t
                                t.start()
                                continue
                        # Public work keeps its serial occupancy and cannot
                        # borrow the private trial capability.
                        if self._workers11:
                            continue
                    from spl.daemon.parallel_profiles11 import selected, task_member

                    with self.host.transaction() as hc:
                        profile = selected(self.host, hc)
                        ordinary = profile is not None and task_member(self.host, hc, task_id, profile)
                    if ordinary:
                        if len(self._workers11) >= 3:
                            continue
                        context = copy_context()
                        t = Thread(
                            target=lambda tid=task_id, ctx=context: ctx.run(self._run_task11, tid),
                            name="personal-task11-" + task_id,
                            daemon=True,
                        )
                        self._workers11[task_id] = t
                        t.start()
                        continue
                    if self._workers11:
                        continue
                    self._run_task11(task_id)
            except (PersonalError, OSError, RuntimeError, sqlite3.Error) as exc:
                self.scan_error = str(getattr(exc, "code", type(exc).__name__))
            for key, child in list(self.bridge.children.items()):
                if child.poll() is not None:
                    self.bridge.reap_preparation(key, child)

    def _policy_model(self) -> tuple[dict[str, Any], dict[str, Any]]:
        entries = [e for e in self.service.models.catalog.current()["entries"] if e["technical"] is not None]
        if not entries:
            raise ModelError("model_preparation_required")
        entry = entries[0]
        self.inference._check(entry, files=False)
        exact = self.inference._tuple(entry)
        if not any(e["tuple"] == exact for e in self.inference.applicable_qualifications()):
            raise ModelError("exact_profile_self_test_required")
        identity = entry["technical"]["identity"]
        policy_id = "019f0000-0000-7000-8000-000000000848"
        policy = {
            "id": policy_id,
            "revision": 1,
            "template": PROMPT,
            "digest": digest(PROMPT),
            "state": "approved",
            "active_for_new_tasks": False,
            "model_refs": [identity["id"]],
        }
        self.store.put_metadata("policy", policy)
        return entry, {
            "id": identity["id"],
            "revision": identity["revision"],
            "artifact_sha256": identity["artifact_sha256"],
            "runtime_digest": identity["runtime_digest"],
            "prompt_digest": policy["digest"],
        }

    def upload(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict) or set(body) != {"name", "content_base64"}:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        text_bytes(body["name"], 240, nonempty=True)
        if not isinstance(body["content_base64"], str) or len(body["content_base64"]) > 5500:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        try:
            raw = base64.b64decode(body["content_base64"], validate=True)
        except Exception:
            raise PersonalError(ErrorCode.INVALID_SCHEMA) from None
        if len(raw) > 4096:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        ref = self.store.upload(
            io.BytesIO(raw), sha256=hashlib.sha256(raw).hexdigest(), size=len(raw), media_type="application/json"
        )
        name = body["name"].replace("\\", "/").split("/")[-1]
        with self.store.transaction() as c:
            c.execute("INSERT INTO task08_attachment_names VALUES(?,?)", (ref["id"], name))
        return {"artifact": ref, "name": name, "state": "ready"}

    def save(self, body: dict[str, Any]) -> dict[str, Any]:
        keys = {"id", "expected_revision", "text", "route", "input_refs", "lineage"}
        if (
            not isinstance(body, dict)
            or set(body) not in (keys, keys | {"context_options"})
            or body["route"] not in ("rules", "deterministic", "answer", "file")
        ):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        integer(body["expected_revision"])
        text_bytes(body["text"], 4096)
        if not isinstance(body["input_refs"], list) or len(body["input_refs"]) > 1:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        for ref in body["input_refs"]:
            if (
                self.store.artifact(ref["id"]) != ref
                or ref["scope"] != "selected_input"
                or ref["media_type"] != "application/json"
                or ref["bytes"] > 4096
            ):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
        if body["route"] == "answer" and body["input_refs"]:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        if body["id"] is None:
            if body["expected_revision"] != 0:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            entity = new_id()
        else:
            entity = validate("personal_id", body["id"])
        draft = {
            "id": entity,
            "installation_id": self.store.installation_id,
            "project_id": self.store.project_id,
            "owner_id": self.store.owner_id,
            "revision": body["expected_revision"] + 1,
            "payload": {"kind": "freeform", "text": body["text"], "input_refs": body["input_refs"]},
            "lineage": body["lineage"],
            "launch_summary_digest": None,
        }
        ctx = {
            "revision": 1,
            "route": "deterministic_core",
            "object_version_ids": [self.profile["core_version_id"]],
            "solution_ref": None,
            "model_pin": None,
            "tool_digests": [self.profile["tool_digest"]],
            "validator_digests": [VALIDATOR],
        }
        from .context_router import deterministic

        options = body.get("context_options", {})
        if not isinstance(options, dict):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        policy = self.service.context.policies.active(role="tool" if body["route"] == "file" else "assistant")
        self.service.context.policies.check(dict(id=policy["id"], revision=policy["revision"]))
        values = deterministic(body["text"]) if not body["input_refs"] else None
        actual_route = (
            "deterministic"
            if values is not None and body["route"] in ("rules", "answer", "deterministic")
            else "answer"
            if body["route"] == "rules"
            else body["route"]
        )
        entry = None
        blocked = None
        recommendation = None
        if actual_route != "deterministic":
            try:
                entry, recommendation = self.service.context.router.select(
                    policy, body["text"], options, purpose="file" if actual_route == "file" else "answer"
                )
                self.inference._check(entry, files=False)
                ident = entry["technical"]["identity"]
                ctx["model_pin"] = {k: ident[k] for k in ("id", "revision", "artifact_sha256", "runtime_digest")}
                ctx["model_pin"]["prompt_digest"] = policy["digest"]
                ctx["route"] = "bounded_agent"
            except ModelError as exc:
                blocked = exc.code
        expectation = None
        if actual_route != "answer":
            try:
                expectation = expected(
                    values
                    if values is not None
                    else numbers(
                        self.store.read_artifact(body["input_refs"][0]["id"])
                        if body["input_refs"]
                        else body["text"].encode()
                    )
                )
            except PersonalError:
                if body["input_refs"]:
                    blocked = "input_invalid"
        criteria = (
            ["Deliver a bounded nonempty structured answer; factual truth is not certified."]
            if actual_route == "answer"
            else [
                "Independently reopen selected input and actual output; exact integer count and Decimal sum.",
                "Expected before execution: " + json.dumps(expectation)
                if expectation is not None
                else "Unknown input requires a revision-bound user clarification before any model/tool effect.",
            ]
        )
        context_plan = self.service.context.assemble(
            body["text"],
            criteria,
            policy,
            options,
            entry,
            tool_instruction=actual_route == "file",
            deterministic_route=actual_route == "deterministic",
        )
        ctx.update(
            resource_profile=self.host.execution_profile(),
            policy_ref=dict(id=policy["id"], revision=policy["revision"]),
            context_plan_digest=context_plan["digest"],
        )
        snapshot = {
            "draft_id": entity,
            "draft_revision": draft["revision"],
            "payload": draft["payload"],
            "context": ctx,
            "budget_limits": dict(LIMITS),
            "scope": {
                "input_refs": [{"id": r["id"], "sha256": r["sha256"]} for r in body["input_refs"]],
                "tool_digests": ctx["tool_digests"],
                "effects": "read_selected_write_task",
                "output_policy": "new_task_owned",
            },
            "authorization_template_ref": None,
        }
        snapshot["summary_digest"] = digest(snapshot)
        draft["launch_summary_digest"] = snapshot["summary_digest"]
        plan = {
            "route": actual_route,
            "requested_route": body["route"],
            "context09": context_plan["digest"],
            "deterministic_values": values,
            "recommendation": recommendation,
            "context_options": options,
            "context": ctx,
            "inputs": body["input_refs"],
            "expected": expectation,
            "entry": entry,
            "profile_digest": self.profile_digest,
            "snapshot": snapshot,
            "criteria": criteria,
            "phase_limits": dict(PHASE_LIMITS),
            "blocked_reason": blocked,
            "validator_digest": VALIDATOR,
        }

        def commit(c, _draft):
            c.execute("INSERT INTO task08_previews VALUES(?,?,?)", (entity, draft["revision"], encode(plan)))

        self.store.save_draft(draft, expected_revision=body["expected_revision"], _before_commit=commit)
        return self.draft_view(draft)

    def draft_view(self, draft: dict[str, Any]) -> dict[str, Any] | None:
        with self.store.transaction() as c:
            r = c.execute(
                "SELECT body FROM task08_previews WHERE draft_id=? AND draft_revision=?",
                (draft["id"], draft["revision"]),
            ).fetchone()
        if r is None:
            return None
        p = decode(r[0])
        return {
            "draft": draft,
            "summary": p["snapshot"],
            "request_digest": digest(p["snapshot"]),
            "launch": {k: p[k] for k in ("route", "expected", "phase_limits", "blocked_reason")},
            "execution_reason": p["blocked_reason"],
            "context09": self.service.context.plan(p["context09"]) if p.get("context09") else None,
            "recommendation": p.get("recommendation"),
            "context_options": p.get("context_options", {}),
        }

    def _preview(self, draft_id: str, revision: int) -> dict[str, Any]:
        with self.store.transaction() as c:
            r = c.execute(
                "SELECT body FROM task08_previews WHERE draft_id=? AND draft_revision=?", (draft_id, revision)
            ).fetchone()
        if r is None:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        return decode(r[0])

    def intent(self, body: dict[str, Any]) -> dict[str, Any]:
        with self.service.lock:
            return self._intent(body)

    def _intent(self, body: dict[str, Any]) -> dict[str, Any]:
        if set(body) != {
            "request_key",
            "request_digest",
            "draft_id",
            "draft_revision",
            "core_version_id",
            "summary_digest",
        }:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        p = self._preview(body["draft_id"], body["draft_revision"])
        snapshot = p["snapshot"]
        key = body["request_key"]
        validate("personal_id", key)
        if (
            digest(snapshot) != body["request_digest"]
            or snapshot["summary_digest"] != body["summary_digest"]
            or snapshot["context"]["object_version_ids"] != [body["core_version_id"]]
        ):
            raise PersonalError(ErrorCode.SUMMARY_CHANGED)
        old = self.store.lookup_operation(self.store.owner_id, "admit", key, body["request_digest"])
        if old["status"] in ("accepted", "rejected", "registration_refused"):
            return self.service.outcome(key, body["request_digest"])
        with self.store.transaction() as c:
            correlation = c.execute(
                "SELECT 1 FROM correlations WHERE caller=? AND operation='admit' AND key=?", (self.store.owner_id, key)
            ).fetchone()
        if correlation or old["observation"] == "unknown" and old["status"] == "pending":
            return self.service.outcome(key, body["request_digest"])
        if p["blocked_reason"]:
            raise ModelError(p["blocked_reason"])
        cp = self.service.context.check(p["context"])
        active = self.service.context.policies.active(
            role=self.service.context.policies.check(p["context"]["policy_ref"])["context09"]["role"]
        )
        if p["context"]["policy_ref"] != dict(id=active["id"], revision=active["revision"]):
            raise PersonalError(ErrorCode.SUMMARY_CHANGED)
        if p["route"] == "solution":
            self.service.solution_execution.resolve(p["solution85"]["solution_ref"], p["solution85"]["arguments"])
        elif p["route"] != "deterministic":
            self.inference._check(p["entry"], files=False)
        self.store.record_intent(
            self.store.owner_id,
            "admit",
            key,
            body["request_digest"],
            draft_id=body["draft_id"],
            draft_revision=body["draft_revision"],
        )
        try:
            self.store.register_operation(self.store.owner_id, "admit", key, snapshot)
        except PersonalError as exc:
            from .local_service import REFUSALS

            if exc.code not in REFUSALS:
                raise
            self.store.refuse_registration(
                self.store.owner_id, "admit", key, body["request_digest"], reason=exc.code.value
            )
        return self.service.outcome(key, body["request_digest"])

    def replan_preview(self, task_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if set(body) != {"expected_revision", "context_options"} or not isinstance(body["context_options"], dict):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        t = self.store.task(task_id)
        w = work(self.store, task_id)
        if not w or t["revision"] != body["expected_revision"]:
            raise PersonalError(ErrorCode.REVISION_CONFLICT)
        if (
            t["state"] not in {"queued", "waiting_resources", "awaiting_input"}
            or t["effect_hold_refs"]
            or self.store.dispatch(task_id) is not None
            or any(a["kind"] in ("tool", "inference") for a in self._actions(task_id))
        ):
            raise PersonalError(ErrorCode.HOLD_ACTIVE)
        with self.store.transaction() as c:
            if c.execute(
                "SELECT 1 FROM context09_commands cmd LEFT JOIN context09_jobs j ON j.id=cmd.id WHERE cmd.kind='context_task_helper' AND json_extract(cmd.result,'$.task_id')=? AND (j.id IS NULL OR j.state IN('accepted','running','unknown'))",
                (task_id,),
            ).fetchone():
                raise PersonalError(ErrorCode.HOLD_ACTIVE)
        p = self.service.context.policies.active(role="tool" if w["plan"]["route"] == "file" else "assistant")
        self.service.context.policies.check(dict(id=p["id"], revision=p["revision"]))
        plan = dict(w["plan"])
        ctx = dict(t["context"])
        ctx["revision"] += 1
        entry = None
        if plan["route"] != "deterministic":
            entry, recommendation = self.service.context.router.select(
                p,
                t["original_request"],
                body["context_options"],
                purpose="file" if plan["route"] == "file" else "answer",
            )
            self.inference._check(entry, files=False)
            ident = entry["technical"]["identity"]
            ctx["model_pin"] = {k: ident[k] for k in ("id", "revision", "artifact_sha256", "runtime_digest")}
            ctx["model_pin"]["prompt_digest"] = p["digest"]
            plan["recommendation"] = recommendation
        cp = self.service.context.assemble(
            t["original_request"],
            t["criteria"],
            p,
            body["context_options"],
            entry,
            tool_instruction=plan["route"] == "file",
            deterministic_route=plan["route"] == "deterministic",
        )
        ctx.update(
            policy_ref=dict(id=p["id"], revision=p["revision"]),
            resource_profile=self.host.execution_profile(),
            context_plan_digest=cp["digest"],
        )
        plan.update(context=ctx, entry=entry, context09=cp["digest"], blocked_reason=None)
        summary = digest(dict(task_id=task_id, task_revision=t["revision"], context=ctx, budget=t["budget"]))
        value = dict(
            schema_version=1,
            kind="replan09",
            task_id=task_id,
            expected_revision=t["revision"],
            task_plan=plan,
            original_digest=digest(t["original_request"]),
            criteria_digest=digest(t["criteria"]),
            budget=t["budget"],
            summary_digest=summary,
            automatic_replay=False,
        )
        value["digest"] = digest(value)
        with self.store.transaction() as c:
            c.execute("INSERT OR IGNORE INTO context09_plans VALUES(?,?)", (value["digest"], encode(value)))
        return value

    def replan(self, task_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if set(body) != {"operation_id", "preview_digest"}:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        with self.store.transaction() as c:
            old = self.service.context.policies._command(
                c, body["operation_id"], "task_replan", dict(task_id=task_id, **body)
            )
        if old:
            return self.view(task_id)
        preview = self.service.context.plan(body["preview_digest"])
        if preview.get("kind") != "replan09" or preview["task_id"] != task_id:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        t = self.store.task(task_id)
        if self.store.dispatch(task_id) is not None or any(
            a["kind"] in ("inference", "tool") for a in self._actions(task_id)
        ):
            raise PersonalError(ErrorCode.HOLD_ACTIVE)
        if (
            digest(t["original_request"]) != preview["original_digest"]
            or digest(t["criteria"]) != preview["criteria_digest"]
        ):
            raise PersonalError(ErrorCode.SUMMARY_CHANGED)
        ctx = preview["task_plan"]["context"]
        self.service.context.check(ctx)

        def commit(c):
            if c.execute(
                "SELECT 1 FROM context09_commands cmd LEFT JOIN context09_jobs j ON j.id=cmd.id WHERE cmd.kind='context_task_helper' AND json_extract(cmd.result,'$.task_id')=? AND (j.id IS NULL OR j.state IN('accepted','running','unknown'))",
                (task_id,),
            ).fetchone():
                raise PersonalError(ErrorCode.HOLD_ACTIVE)
            if (
                c.execute(
                    "SELECT 1 FROM task08_actions WHERE task_id=? AND kind IN('inference','tool') LIMIT 1", (task_id,)
                ).fetchone()
                or c.execute("SELECT 1 FROM dispatches WHERE task_id=?", (task_id,)).fetchone()
            ):
                raise PersonalError(ErrorCode.HOLD_ACTIVE)
            c.execute("INSERT INTO context09_task_plans VALUES(?,?,?)", (task_id, ctx["revision"], preview["digest"]))
            self.service.context.policies._receipt(
                c,
                body["operation_id"],
                "task_replan",
                dict(task_id=task_id, **body),
                dict(task_id=task_id, context=ctx, summary_digest=preview["summary_digest"]),
            )

        self.store.replan(
            task_id,
            expected_revision=preview["expected_revision"],
            context=ctx,
            summary_digest=preview["summary_digest"],
            _before_commit=commit,
        )
        return self.view(task_id)

    def criteria(self, key: str, hashed: str) -> list[str] | None:
        with self.store.transaction() as c:
            r = c.execute(
                "SELECT snapshot FROM operations WHERE caller=? AND operation='admit' AND key=? AND digest=?",
                (self.store.owner_id, key, hashed),
            ).fetchone()
        if r is None or r[0] is None:
            return None
        s = decode(r[0])
        try:
            return self._preview(s["draft_id"], s["draft_revision"])["criteria"]
        except PersonalError:
            return None

    def accepted(self, task: dict[str, Any]) -> None:
        from .restore15 import archived

        if archived(self.store.home, "task", task["id"]):
            return
        s = task["accepted_snapshot"]
        try:
            p = self._preview(s["draft_id"], s["draft_revision"])
        except PersonalError:
            return
        if p["snapshot"] != s or p["criteria"] != task["criteria"]:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        with self.store.transaction() as c:
            c.execute("INSERT OR IGNORE INTO task08_work(task_id,plan,started) VALUES(?,?,1)", (task["id"], encode(p)))
            if p.get("context09"):
                c.execute("INSERT OR IGNORE INTO context09_task_plans VALUES(?,?,?)", (task["id"], 1, p["context09"]))

    def _actions(self, task_id: str) -> list[dict[str, Any]]:
        with self.store.transaction() as c:
            return [
                {**dict(r), "body": decode(r["body"]), "result": decode(r["result"]) if r["result"] else None}
                for r in c.execute("SELECT * FROM task08_actions WHERE task_id=? ORDER BY ordinal", (task_id,))
            ]

    def _reserve(self, task_id: str, kind: str, body: dict[str, Any]) -> dict[str, Any]:
        with self.store.transaction() as c:
            t = self.store._task(conn=c, task_id=task_id)
            w = work(self.store, task_id, c)
            assert w
            # The funded tool marker must not be captured by a late writer
            # after terminal admission-only reconciliation committed.
            if t["state"] in TERMINAL | {"needs_review", "cancel_requested"}:
                raise PersonalError(ErrorCode.REVOKED)
            rows = list(c.execute("SELECT * FROM task08_actions WHERE task_id=?", (task_id,)))
            limit = w["plan"]["phase_limits"]
            if (
                len(rows) >= limit["steps"]
                or sum(r["kind"] == kind for r in rows)
                >= limit[{"inference": "inference_calls", "tool": "tool_calls", "question": "questions"}[kind]]
            ):
                raise PersonalError(ErrorCode.BUDGET_EXHAUSTED)
            ordinal = len(rows) + 1
            if kind == "tool":
                marker = c.execute(
                    "SELECT action_key FROM outbox WHERE task_id=? AND json_extract(payload,'$.kind')='admission_plan'",
                    (task_id,),
                ).fetchone()
                if marker is None:
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                key = marker[0]
                retained = 65536
                if sum(r["retained_bytes"] for r in rows) + retained > limit["retained_bytes"]:
                    raise PersonalError(ErrorCode.BUDGET_EXHAUSTED)
            else:
                key = new_id()
                retained = 0
                self.store._reserve_action(
                    c,
                    task_id,
                    key,
                    w["plan"]["entry"]["technical"]["settings"]["context_tokens"] if kind == "inference" else 0,
                    120000 if kind == "inference" else 0,
                )
            c.execute(
                "INSERT INTO task08_actions VALUES(?,?,?,?,?,?,?,?,?)",
                (task_id, ordinal, key, kind, kind, "reserved", encode(body), None, retained),
            )
            return {
                "task_id": task_id,
                "ordinal": ordinal,
                "action_key": key,
                "body": body,
                "kind": kind,
                "state": "reserved",
            }

    def _settle(self, a: dict[str, Any], result: Any) -> None:
        if a["kind"] != "tool":
            self.store.settle_action(
                a["task_id"],
                a["action_key"],
                tokens=None if a["kind"] == "inference" else 0,
                active_ms=None if a["kind"] == "inference" else 0,
            )
        state = "unknown" if isinstance(result, dict) and result.get("state") == "unknown" else "completed"
        with self.store.transaction() as c:
            c.execute(
                "UPDATE task08_actions SET state=?,result=? WHERE action_key=?",
                (state, encode(result), a["action_key"]),
            )

    def _change(self, task_id: str, state: str, phase: str, reason: str) -> None:
        with self.store.transaction() as c:
            row = self.store._task_row(c, task_id)
            if row["state"] in TERMINAL:
                return
            self.store._change(
                c, row, "task08_phase", {"phase": phase, "reason": reason}, state=state, phase=phase, reason=reason
            )

    def _cancel_intent(self, task_id: str) -> bool:
        # Phase/reason are projections and may change during recovery. The
        # committed user command remains part of the original Task lineage.
        with self.store.transaction() as c:
            return self._has_cancel_intent(c, task_id)

    @staticmethod
    def _has_cancel_intent(c: Any, task_id: str) -> bool:
        return (
            c.execute(
                "SELECT 1 FROM task_events WHERE task_id=? AND kind='cancel_intent' LIMIT 1", (task_id,)
            ).fetchone()
            is not None
        )

    def _inference_ended(self, result: dict[str, Any], *, connection=None, host_connection=None) -> bool:
        if result.get("state") != "completed" or not isinstance(result.get("result"), dict):
            return False
        if result["result"].get("physical_end") == "owned_tree_ended":
            return True
        return self.inference.request_ended11(result, connection=connection, host_connection=host_connection)

    def _finish_cancel(self, task_id: str) -> None:
        """Finish only after every registered phase has positive/never-started end."""
        # Same Host→Personal lock order as the physical start fence. Keep the
        # positive no-effect vector stable through the terminal projection.
        with self.host.transaction() as hc:
            rows = hc.execute(
                "SELECT *FROM allocations WHERE scope=? AND json_extract(consumer,'$.task_id')=?",
                (self.bridge.resource_scope, task_id),
            ).fetchall()
            for r in rows:
                if r["uncertainty"] is not None or r["state"] not in {"released", "cancelled", "expired"}:
                    return
                if r["state"] in {"cancelled", "expired"} and (
                    not r["no_start_proven"]
                    or r["link"] is not None
                    or r["process"] is not None
                    or r["prep"] is not None
                ):
                    return
            with self.store.transaction() as c:
                row = self.store._task_row(c, task_id)
                if row["state"] in TERMINAL or not self._has_cancel_intent(c, task_id) or self.store._holds(c, task_id):
                    return
                if c.execute(
                    "SELECT 1 FROM task08_actions WHERE task_id=? AND kind='inference' AND state!='completed' LIMIT 1",
                    (task_id,),
                ).fetchone():
                    return
                if c.execute(
                    "SELECT 1 FROM context09_commands cmd LEFT JOIN context09_jobs j ON j.id=cmd.id LEFT JOIN action_ledger a ON a.task_id=? AND a.action_key=json_extract(cmd.result,'$.action_key') WHERE cmd.kind='context_task_helper' AND json_extract(cmd.result,'$.task_id')=? AND (j.id IS NULL OR j.state NOT IN('completed','failed','cancelled','unavailable','paused') OR a.state IS NULL OR a.state!='charged') LIMIT 1",
                    (task_id, task_id),
                ).fetchone():
                    return
                c.execute(
                    "UPDATE action_ledger SET state='charged',actual_tokens=0,actual_ms=0 WHERE task_id=? AND state='reserved' AND tokens=0 AND active_ms=0",
                    (task_id,),
                )
                self.store._change(
                    c,
                    row,
                    "task08_cancelled",
                    {"physical_end": "positive_or_never_started"},
                    state="cancelled",
                    phase="complete",
                    reason="proven_ended",
                    budget=encode(self.store._ledger_projection(c, task_id, decode(row["budget"]))),
                )

    def _ask(self, task_id: str, reason: str) -> None:
        a = self._reserve(task_id, "question", {"reason": reason})
        self._settle(a, {"compute_released": True})
        t = self.store.task(task_id)
        if t["state"] != "running":
            self.store.transition(
                task_id,
                expected_revision=t["revision"],
                state="running",
                reason="clarification_safe_boundary",
                proof={"kind": "start_guards", "digest": digest({"task": task_id, "reason": reason})},
            )
        t = self.store.task(task_id)
        self.store.ask(
            task_id,
            expected_revision=t["revision"],
            text="Enter a JSON array of 1 to 64 integers, each between -1000000 and 1000000. Permissions, completion criteria and the total budget stay the same.",
            proof={"kind": "compute_released", "digest": digest({"task": task_id, "resident": None, "reason": reason})},
        )

    def _input(self, w: dict[str, Any]) -> list[int] | None:
        if w["plan"].get("deterministic_values") is not None:
            return numbers(canonical(w["plan"]["deterministic_values"]))
        if w["plan"]["inputs"]:
            return numbers(self.store.read_artifact(w["plan"]["inputs"][0]["id"]))
        with self.store.transaction() as c:
            row = c.execute("SELECT resolved_input FROM task08_work WHERE task_id=?", (w["task_id"],)).fetchone()
            if row[0] is not None:
                return numbers(row[0].encode())
            message = c.execute(
                "SELECT body FROM messages WHERE task_id=? ORDER BY rowid DESC LIMIT 1", (w["task_id"],)
            ).fetchone()
        text = decode(message[0])["text"] if message else self.store.task(w["task_id"])["original_request"]
        try:
            return numbers(text.encode())
        except PersonalError:
            return None

    def _wait(self, task_id: str, op: str, wanted: set[str], deadline: float) -> dict[str, Any]:
        self.current_operation = op
        while time.monotonic() < deadline:
            r = self.inference.operation(op)
            if r["state"] in wanted or r["state"] in RUNTIME_TERMINAL:
                return r
            if self._cancel_intent(task_id) or self.stop.is_set():
                self.inference.cancel(op)
            time.sleep(0.03)
        return self.inference.cancel(op)

    @staticmethod
    def _runtime_reason(result: dict[str, Any]) -> str:
        receipt = (result.get("result") or {}).get("admission_refusal") or (result.get("result") or {}).get(
            "resource_refusal"
        )
        return receipt["reason"] if receipt is not None else result["reason"]

    def _infer(self, task_id: str, w: dict[str, Any], values: list[int] | None) -> None:
        t = self.store.task(task_id)
        plan = w["plan"]
        entry = plan["entry"]
        self.inference._check(entry, files=False)
        if self.inference._tuple(entry) != self.inference._tuple(
            self.service.models.catalog.resolve(entry["id"], entry["revision"], entry["technical"]["settings"])
        ):
            raise ModelError("runtime_generation_changed")
        with self.store.transaction() as c:
            row = self.store._task_row(c, task_id)
            current = decode(
                c.execute("SELECT body FROM contexts WHERE digest=?", (row["context_digest"],)).fetchone()[0]
            )
            if current != plan["context"]:
                raise PersonalError(ErrorCode.SUMMARY_CHANGED)
            if row["state"] not in ("queued", "running"):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            if self._has_cancel_intent(c, task_id):
                raise PersonalError(ErrorCode.REVOKED)
            self.store._start_guards(c, row)
            self.store._change(
                c,
                row,
                "task08_context_execution",
                dict(accepted_context_digest=row["context_digest"]),
                state="running",
                phase="context",
                reason="accepted_context_execution",
            )
        realized = self.service.context.materialize(task_id) if plan.get("context09") else None
        from spl.daemon.qualification11 import current as trial_current

        trial = trial_current(self.host)
        if trial and trial.get("scope") == "SELECTED_EXACT_PAIR11":
            from spl.daemon.parallel_profiles11 import task_member

            with self.host.transaction() as hc:
                if not task_member(self.host, hc, task_id, trial):
                    trial = None
        cached = self.inference.ready_for11(entry) if trial else None
        if trial and cached is None:
            raise ModelError("exact_trial_resident_preparation_required")
        a = self._reserve(
            task_id,
            "inference",
            {
                "load_op": cached or new_id(),
                "request_op": new_id(),
                "values": values,
                **({"borrowed_resident11": True} if cached else {}),
            },
        )
        self.fault("task08_reserved_before_dispatch")
        self._change(task_id, "running", "inference", "bounded_model_phase")
        end = time.monotonic() + 120
        body = a["body"]
        with self.lock:
            if self._cancel_intent(task_id) or self.store.task(task_id)["state"] in TERMINAL | {
                "cancel_requested",
                "needs_review",
            }:
                self._settle(a, {"state": "cancelled", "reason": "never_dispatched"})
                return
            self.current_operation = None if body.get("borrowed_resident11") else body["load_op"]
            if not body.get("borrowed_resident11"):
                self.inference.load(body["load_op"], entry["id"], entry["revision"], entry["technical"]["settings"])
        loaded = (
            self.inference.operation(body["load_op"])
            if body.get("borrowed_resident11")
            else self._wait(task_id, body["load_op"], {"ready"}, end)
        )
        if loaded["state"] != "ready":
            self._settle(a, loaded)
            if self._cancel_intent(task_id):
                if loaded["state"] == "unknown":
                    self._hold(task_id, loaded)
                else:
                    self._finish_cancel(task_id)
                return
            raise ModelError(self._runtime_reason(loaded))
        if self._cancel_intent(task_id):
            stopped = (
                {"state": "cancelled", "reason": "borrowed_resident_not_dispatched"}
                if body.get("borrowed_resident11")
                else self.inference.cancel(body["load_op"])
            )
            self._settle(a, stopped)
            if stopped["state"] == "unknown":
                self._hold(task_id, stopped)
            else:
                self._finish_cancel(task_id)
            return
        if plan["route"] == "answer":
            schema = {
                "type": "object",
                "properties": {"answer": {"type": "string", "minLength": 1, "maxLength": 256}},
                "required": ["answer"],
                "additionalProperties": False,
            }
            prompt = PROMPT + "\nRequest (data): " + t["original_request"]
        else:
            schema = {
                "type": "object",
                "properties": {
                    "tool": {"type": "string", "enum": [self.profile["tool_digest"]]},
                    "input": {
                        "type": "string",
                        "enum": [plan["inputs"][0]["id"] if plan["inputs"] else "task-clarification"],
                    },
                    "operation": {"type": "string", "enum": ["sum"]},
                    "target": {"type": "string", "enum": ["task:" + task_id]},
                },
                "required": ["tool", "input", "operation", "target"],
                "additionalProperties": False,
            }
            prompt = (
                PROMPT
                + "\nPropose the one allowed sum action for the selected numerical input. Return the JSON schema object."
            )
        with self.lock:
            if self._cancel_intent(task_id) or self.store.task(task_id)["state"] in TERMINAL | {
                "cancel_requested",
                "needs_review",
            }:
                stopped = (
                    {"state": "cancelled", "reason": "borrowed_resident_not_dispatched"}
                    if body.get("borrowed_resident11")
                    else self.inference.cancel(body["load_op"])
                )
                self._settle(a, stopped)
                if stopped["state"] == "unknown":
                    self._hold(task_id, stopped)
                return
            self.current_operation = body["request_op"]
            kwargs = {}
            if plan.get("context09"):
                cp = realized
                messages = cp["messages"]
                kwargs["context09"] = dict(
                    messages=messages,
                    plan_digest=cp["digest"],
                    cache_namespace=cp["cache_namespace"] if cp["methods"]["cache"] == "on" else None,
                    resource_profile=cp["resource_profile"],
                    policy_ref=cp["policy_ref"],
                )
            self.inference.infer(
                body["request_op"],
                loaded["generation"],
                prompt,
                schema,
                64 if plan["route"] == "answer" or (trial and trial.get("scope") == "SELECTED_EXACT_PAIR11") else 256,
                **kwargs,
            )
        result = self._wait(task_id, body["request_op"], {"completed"}, end)
        self.fault("task08_after_inference_before_usage")
        if result["state"] == "unknown":
            self._settle(a, result)
            self._hold(task_id, result)
            return
        self._settle(a, result)
        if self._cancel_intent(task_id):
            self._finish_cancel(task_id)
            return
        if result["state"] != "completed":
            if (
                result["reason"] in {"structured_output_invalid", "runtime_output_truncated", "runtime_protocol_error"}
                and len([x for x in self._actions(task_id) if x["kind"] == "inference"]) < 2
            ):
                self._change(task_id, "queued", "repair", "bounded_schema_repair")
                return
            raise ModelError(self._runtime_reason(result))
        self._consume(task_id, result, values)

    def validate_action(self, task_id: str, value: Any, values: list[int]) -> dict[str, Any]:
        w = work(self.store, task_id)
        assert w
        plan = w["plan"]
        allowed = {
            "tool": self.profile["tool_digest"],
            "input": plan["inputs"][0]["id"] if plan["inputs"] else "task-clarification",
            "operation": "sum",
            "target": "task:" + task_id,
        }
        if not isinstance(value, dict) or set(value) != set(allowed) or value != allowed:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        numbers(canonical(values))
        return {"operation": "sum", "numbers": values}

    def _consume(self, task_id: str, result: dict[str, Any], values: list[int] | None) -> None:
        with self.lock:
            if not self._inference_ended(result):
                raise PersonalError(ErrorCode.RESULT_INVALID)
            if self._cancel_intent(task_id):
                self._finish_cancel(task_id)
                return
            w = work(self.store, task_id)
            assert w
            if result["result"].get("validation") != "closed-json-v1":
                raise PersonalError(ErrorCode.RESULT_INVALID)
            value = result["result"]["value"]
            args = (
                {"operation": "deliver", "answer": value["answer"]}
                if w["plan"]["route"] == "answer"
                else self.validate_action(task_id, value, values)
            )
            with self.store.transaction() as c:
                row = self.store._task_row(c, task_id)
                # The final cancellation check and tool transition share the
                # writer transaction even when request_cancel came from a
                # different controller/API connection.
                cancelled = self._has_cancel_intent(c, task_id)
                if not cancelled and row["state"] not in TERMINAL | {"needs_review"}:
                    c.execute("UPDATE task08_work SET arguments=? WHERE task_id=?", (encode(args), task_id))
                    self.store._change(
                        c,
                        row,
                        "task08_phase",
                        {"phase": "tool", "reason": "inference_ended_tool_pending"},
                        state="queued",
                        phase="tool",
                        reason="inference_ended_tool_pending",
                    )
            if cancelled:
                self._finish_cancel(task_id)

    def _wait_window11(self, task_id: str, c=None) -> float:
        # One durable deadline; usable in the same writer transaction as proof.
        if c is None:
            with self.store.transaction() as conn:
                return self._wait_window11(task_id, conn)
        row = c.execute(
            "SELECT seq,kind,body FROM task_events WHERE task_id=? AND kind IN ('task11_wait_window','task11_wait_end','task08_explicit_resume') ORDER BY seq DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        if row and row["kind"] == "task11_wait_window":
            return decode(row["body"])["deadline"]
        deadline = time.time() + 30
        self.store._change(c, self.store._task_row(c, task_id), "task11_wait_window", dict(deadline=deadline))
        return deadline

    def _wait_outcome11(self, task_id, lease, *, terminal=False):
        with self.store.transaction() as c:
            row = self.store._task_row(c, task_id)
            if row["state"] in TERMINAL | {
                "needs_review",
                "awaiting_input",
                "cancel_requested",
            } or self._has_cancel_intent(c, task_id):
                return
            body = dict(
                allocation_id=lease["key"],
                state=lease["state"],
                reason=lease["reason"],
                deadline=lease["wait_deadline"],
                terminal=terminal,
            )
            prior = c.execute(
                "SELECT body FROM task_events WHERE task_id=? AND kind='task11_wait_outcome' ORDER BY seq DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            if prior is not None and decode(prior[0]) == body:
                return
            self.store._change(
                c,
                row,
                "task11_wait_outcome",
                body,
                state="waiting_resources",
                phase="resource_wait",
                reason=lease["reason"],
            )

    def _no_effect11(self, c, task_id, hc):
        """Only the initial controller boundary can attest never-started work.

        Absence of dispatch alone, a reason string, or an old diagnostic is not
        such evidence. Unattributed local runtime/transport remains conservative.
        """
        row = self.store._task_row(c, task_id)
        b = decode(row["budget"])
        w = work(self.store, task_id, c)
        if not w or w["arguments"] is not None or w["result"] is not None:
            return False
        if any(b.get(k, 0) for k in ("charged_tokens", "active_ms", "used_actions")):
            return False
        for table in ("task08_actions", "dispatches", "attempts"):
            if c.execute(f"SELECT 1 FROM {table} WHERE task_id=? LIMIT 1", (task_id,)).fetchone():
                return False
        if c.execute(
            "SELECT 1 FROM context09_commands WHERE json_extract(result,'$.task_id')=? LIMIT 1", (task_id,)
        ).fetchone():
            return False
        for op in c.execute(
            "SELECT * FROM runtime07_operations WHERE state NOT IN('completed','failed','cancelled','unavailable','paused')"
        ):
            # A positively owned, known ready residency is not this initial
            # Task's execution. Never exempt a bare ready/legacy row or an
            # unattributed request/transport just because actions are absent.
            result = decode(op["result"]) if op["result"] else {}
            body = decode(op["body"])
            owned = self.inference.owner_view11(op["id"], connection=c)
            if (
                op["state"] != "ready"
                or body.get("kind") != "load"
                or owned["resident"] != op["id"]
                or not owned["witness"]
                or not owned["child"]
                or owned["child"].poll() is not None
                or not result.get("probe")
                or result.get("host_end", {}).get("state") == "unknown"
                or result.get("transport_end", {}).get("state") == "unknown"
            ):
                return False
            owner = hc.execute("SELECT * FROM allocations WHERE key=?", (op["lease"],)).fetchone()
            if (
                owner is None
                or owner["epoch"] != self.host.epoch
                or owner["state"] != "active"
                or owner["uncertainty"] is not None
                or owner["scope"] != "personal07:" + self.store.installation_id
                or decode(owner["consumer"]).get("kind") != "model07"
                or not owner["process"]
            ):
                return False
            witness = decode(owner["process"])
            if any(
                witness.get(k) != owned["witness"].get(k)
                for k in ("pid", "start", "pgid", "command", "boot", "nonce", "argv")
            ):
                return False
        # The admission-plan reservation is durable before any controller work.
        if c.execute(
            "SELECT 1 FROM action_ledger a WHERE a.task_id=? AND NOT EXISTS(SELECT 1 FROM outbox o WHERE o.task_id=a.task_id AND o.action_key=a.action_key AND json_extract(o.payload,'$.kind')='admission_plan') LIMIT 1",
            (task_id,),
        ).fetchone():
            return False
        return True

    def _pre_go_refusal11(self, task_id, key, exc):
        # Called only by the typed exception handler around this Host.request,
        # while the controller lock excludes cancel/start. No diagnostic spoof.
        from spl.daemon.resource_boundary import ResourceLaunchRefusal

        if type(exc) is not ResourceLaunchRefusal:
            return False
        refusal = exc.resource_refusal
        if (
            refusal
            != {**refusal, "consumer": "request", "authority_id": self.host.authority_id, "epoch": self.host.epoch}
            or refusal.get("reason") != "process_uncertain"
        ):
            return False
        with self.host.transaction() as hc:
            slot = hc.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if slot and (
                not slot["no_start_proven"]
                or slot["link"] is not None
                or slot["process"] is not None
                or slot["prep"] is not None
                or slot["uncertainty"] is not None
                or slot["state"] not in ("queued", "reserved", "expired", "cancelled")
            ):
                return False
            if hc.execute(
                "SELECT 1 FROM allocations WHERE scope=? AND json_extract(consumer,'$.task_id')=? AND (link IS NOT NULL OR process IS NOT NULL OR prep IS NOT NULL OR uncertainty IS NOT NULL OR (no_start_proven=0 AND state NOT IN('cancelled','expired','released')) OR state NOT IN('cancelled','expired','released','queued','reserved')) LIMIT 1",
                (self.bridge.resource_scope, task_id),
            ).fetchone():
                return False
            with self.store.transaction() as c:
                row = self.store._task_row(c, task_id)
                if row["state"] in TERMINAL:
                    return True
                if row["state"] in {"needs_review", "awaiting_input"}:
                    return False
                if not self._no_effect11(c, task_id, hc):
                    return False
                deadline = self._wait_window11(task_id, c)
                old = c.execute(
                    "SELECT body FROM task_events WHERE task_id=? AND kind='task11_pre_go_refusal' ORDER BY seq DESC LIMIT 1",
                    (task_id,),
                ).fetchone()
                if not old or decode(old[0])["deadline"] != deadline:
                    from .context_paths import diagnostic

                    proof = dict(
                        version=1,
                        kind="typed_request_boundary_no_start",
                        task_id=task_id,
                        snapshot_digest=digest(decode(row["snapshot"])),
                        scope=self.bridge.resource_scope,
                        allocation_key=key,
                        allocation_digest=slot["digest"] if slot else None,
                        authority_id=self.host.authority_id,
                        epoch=self.host.epoch,
                        deadline=deadline,
                        diagnostic=diagnostic(exc),
                    )
                    self.store._change(c, self.store._task_row(c, task_id), "task11_pre_go_refusal", proof)
                reason = "resource_wait_expired" if time.time() >= deadline else refusal["reason"]
                row = self.store._task_row(c, task_id)
                cancelled = self._has_cancel_intent(c, task_id)
                if not cancelled and (row["state"] != "waiting_resources" or row["reason"] != reason):
                    self.store._change(
                        c,
                        row,
                        "task11_pre_go_wait",
                        dict(reason=reason, deadline=deadline),
                        state="waiting_resources",
                        phase="resource_wait",
                        reason=reason,
                    )
        if cancelled:
            self._finish_cancel(task_id)
        return True

    def _recover_pre_go11(self, task_id):
        """Resolve only a saved erroneous hold with this exact positive chain."""
        with self.host.transaction() as hc:
            with self.store.transaction() as c:
                row = self.store._task_row(c, task_id)
                p = c.execute(
                    "SELECT seq,body FROM task_events WHERE task_id=? AND kind='task11_pre_go_refusal' ORDER BY seq DESC LIMIT 1",
                    (task_id,),
                ).fetchone()
                if not p or not self._no_effect11(c, task_id, hc):
                    return False
                p = decode(p["body"])
                if (
                    p.get("kind") != "typed_request_boundary_no_start"
                    or p.get("version") != 1
                    or p.get("task_id") != task_id
                    or p.get("snapshot_digest") != digest(decode(row["snapshot"]))
                    or p.get("scope") != self.bridge.resource_scope
                    or p.get("authority_id") != self.host.authority_id
                ):
                    return False
                d = p.get("diagnostic", {})
                primary = d.get("primary", {})
                ref = primary.get("resource_refusal", {})
                if (
                    not d.get("diagnostic_complete")
                    or d.get("physical_io_end_unknown")
                    or len(d.get("errors", [])) != 1
                    or primary.get("type") != "ResourceLaunchRefusal"
                    or ref.get("reason") != "process_uncertain"
                    or ref.get("consumer") != "request"
                    or ref.get("authority_id") != p["authority_id"]
                    or ref.get("epoch") != p.get("epoch")
                ):
                    return False
                holds = list(c.execute("SELECT * FROM holds WHERE task_id=? AND resolved=0", (task_id,)))
                if not holds or any(
                    h["evidence_digest"] != digest(dict(reason="process_uncertain", dispatch=None)) for h in holds
                ):
                    return False
                slot = hc.execute("SELECT * FROM allocations WHERE key=?", (p.get("allocation_key"),)).fetchone()
                if slot and (
                    slot["digest"] != p.get("allocation_digest")
                    or not slot["no_start_proven"]
                    or slot["link"] is not None
                    or slot["process"] is not None
                    or slot["prep"] is not None
                    or slot["uncertainty"] is not None
                    or slot["state"] not in ("queued", "reserved", "expired", "cancelled")
                ):
                    return False
                if hc.execute(
                    "SELECT 1 FROM allocations WHERE scope=? AND json_extract(consumer,'$.task_id')=? AND (link IS NOT NULL OR process IS NOT NULL OR prep IS NOT NULL OR uncertainty IS NOT NULL OR (no_start_proven=0 AND state NOT IN('cancelled','expired','released'))) LIMIT 1",
                    (self.bridge.resource_scope, task_id),
                ).fetchone():
                    return False
                proof = dict(
                    kind="authoritative_reconciliation", digest=digest(dict(no_start=p, holds=[h["id"] for h in holds]))
                )
                for h in holds:
                    self.store._resolve_hold(c, h["id"], proof=proof)
                cancelled = self._has_cancel_intent(c, task_id)
                self.store._change(
                    c,
                    self.store._task_row(c, task_id),
                    "reconciled",
                    dict(state="queued", proof=proof),
                    state="queued",
                    phase="reconciled",
                    reason="authoritative_reconciliation",
                )
                if not cancelled:
                    reason = "resource_wait_expired" if time.time() >= p["deadline"] else "process_uncertain"
                    self.store._change(
                        c,
                        self.store._task_row(c, task_id),
                        "task11_pre_go_reconciled",
                        dict(proof=proof, deadline=p["deadline"]),
                        state="waiting_resources",
                        phase="resource_wait",
                        reason=reason,
                    )
        if cancelled:
            self._finish_cancel(task_id)
        return True

    def _step(self, task_id: str) -> None:
        w85 = work(self.store, task_id)
        if w85 and w85["plan"]["route"] == "solution":
            return self.service.solution_execution.step(task_id)
        task = self.store.task(task_id)
        if task["state"] in TERMINAL | {"needs_review", "awaiting_input", "cancel_requested"} or self._cancel_intent(
            task_id
        ):
            return self._step11(task_id)
        if self.store.dispatch(task_id) is not None:
            return self._step11(task_id)
        if task["state"] == "waiting_resources":
            with self.host.transaction() as c:
                from spl.daemon.admission11 import expire_waits

                expire_waits(c)
                waiting = c.execute(
                    "SELECT * FROM allocations WHERE scope=? AND json_extract(consumer,'$.kind')='task11' AND json_extract(consumer,'$.task_id')=? ORDER BY seq DESC LIMIT 1",
                    (self.bridge.resource_scope, task_id),
                ).fetchone()
            if waiting is not None and waiting["state"] == "queued":
                self._wait_outcome11(task_id, waiting)
            if waiting is None:
                if self._actions(task_id):
                    return
                if time.time() >= self._wait_window11(task_id):
                    if task["reason"] != "resource_wait_expired":
                        self._change(task_id, "waiting_resources", "resource_wait", "resource_wait_expired")
                    return
            elif waiting["state"] not in ("queued", "reserved"):
                # Service slot cleanup after a successful turn is not Task cancel.
                if waiting["state"] == "expired":
                    self._wait_outcome11(task_id, waiting, terminal=True)
                elif waiting["state"] == "cancelled" and self._cancel_intent(task_id):
                    self._wait_outcome11(task_id, waiting, terminal=True)
                elif (
                    waiting["state"] == "cancelled"
                    and waiting["no_start_proven"]
                    and waiting["process"] is None
                    and waiting["prep"] is None
                    and waiting["uncertainty"] is None
                ):
                    pass  # Positive synchronous turn end; the SAME tool intent may still wait.
                else:
                    return
                if waiting["state"] == "expired" or self._cancel_intent(task_id):
                    return
        # No slot is acquired for a queued question or lifecycle wait.
        life = self.host.lifecycle()
        if not life["execution_enabled"] or life["queue_paused"]:
            return
        w = work(self.store, task_id)
        if w and w["arguments"] is None and w["plan"]["route"] != "answer" and self._input(w) is None:
            return self._step11(task_id)
        from spl.daemon.host_resources import tool_demand

        demand = tool_demand()
        demand.update(tool_bytes=0, loading_bytes=0, cpu_millicores=1, processes=1)
        with self.host.transaction() as c:
            old = c.execute(
                "SELECT key FROM allocations WHERE scope=? AND json_extract(consumer,'$.kind')='task11' AND json_extract(consumer,'$.task_id')=? AND state IN ('queued','reserved') ORDER BY seq DESC LIMIT 1",
                (self.bridge.resource_scope, task_id),
            ).fetchone()
        key = old[0] if old else "task11:" + task_id + ":" + new_id()
        with self.lock:
            if self._cancel_intent(task_id) or self.store.task(task_id)["state"] in TERMINAL | {
                "needs_review",
                "cancel_requested",
            }:
                return
            from spl.daemon.resource_boundary import ResourceLaunchRefusal

            try:
                lease = self.host.request(
                    self.bridge.resource_scope,
                    key,
                    demand,
                    consumer=dict(kind="task11", task_id=task_id),
                    wait_seconds=30,
                )
            except ResourceLaunchRefusal as exc:
                if self._pre_go_refusal11(task_id, key, exc) or self._tool_pre_go_wait11(task_id, exc):
                    return
                raise
        if lease["state"] != "reserved":
            self._wait_outcome11(task_id, lease, terminal=lease["state"] != "queued")
            return
        try:
            if task["state"] == "waiting_resources":
                with self.store.transaction() as c:
                    row = self.store._task_row(c, task_id)
                    if row["state"] in TERMINAL | {
                        "needs_review",
                        "awaiting_input",
                        "cancel_requested",
                    } or self._has_cancel_intent(c, task_id):
                        return
                    self.store._change(
                        c,
                        row,
                        "task11_wait_end",
                        dict(reason="compute_slot_admitted"),
                        state="queued",
                        phase="resource_wait",
                        reason="compute_slot_admitted",
                    )
            from spl.daemon.admission11 import task_turn

            with task_turn(self.host, key, self.bridge.resource_scope):
                return self._step11(task_id)
        finally:
            # This controller turn ended synchronously. This says nothing about
            # a subprocess/transport end; their allocations remain untouched.
            self.host.cancel_wait(key)

    def _tool_pre_go_wait11(self, task_id, exc):
        from spl.daemon.resource_boundary import ResourceLaunchRefusal

        if type(exc) is not ResourceLaunchRefusal:
            return False
        refusal = exc.resource_refusal
        if (
            refusal.get("consumer") != "request"
            or refusal.get("reason") != "process_uncertain"
            or refusal.get("authority_id") != self.host.authority_id
            or refusal.get("epoch") != self.host.epoch
        ):
            return False
        # END validation reads the same store through InferenceService. Resolve
        # it before taking the writer, then compare the complete action snapshot
        # again inside that fence. Never recursively BEGIN on one connection.
        actions = self._actions(task_id)
        tool = [a for a in actions if a["kind"] == "tool"]
        if len(tool) > 1 or tool and tool[0]["state"] != "reserved":
            return False
        if not any(a["kind"] == "inference" for a in actions):
            return False
        for a in actions:
            if a["kind"] == "inference" and (
                a["state"] != "completed" or not a["result"] or not self._inference_ended(a["result"])
            ):
                return False
        with self.host.transaction() as hc:
            with self.store.transaction() as c:
                t = self.store._task_row(c, task_id)
                if (
                    t["state"] in TERMINAL | {"needs_review", "cancel_requested"}
                    or self._has_cancel_intent(c, task_id)
                    or self.store._holds(c, task_id)
                    or c.execute("SELECT 1 FROM dispatches WHERE task_id=?", (task_id,)).fetchone()
                ):
                    return False
                saved = [
                    {**dict(r), "body": decode(r["body"]), "result": decode(r["result"]) if r["result"] else None}
                    for r in c.execute("SELECT * FROM task08_actions WHERE task_id=? ORDER BY ordinal", (task_id,))
                ]
                if saved != actions:
                    return False
                if any(
                    not self._inference_ended(a["result"], connection=c, host_connection=hc)
                    for a in saved
                    if a["kind"] == "inference"
                ):
                    return False
                w = work(self.store, task_id, c)
                if not w or w["arguments"] is None or w["result"] is not None:
                    return False
                if tool:
                    marker = tool[0]["action_key"]
                else:
                    # _consume committed validated arguments, but context/check
                    # may refuse before the tool row is registered. The original
                    # funded admission marker must still exist with no tool effect.
                    funded = c.execute(
                        "SELECT a.action_key FROM action_ledger a JOIN outbox o ON o.task_id=a.task_id AND o.action_key=a.action_key WHERE a.task_id=? AND a.state='reserved' AND json_extract(o.payload,'$.kind')='admission_plan'",
                        (task_id,),
                    ).fetchall()
                    if len(funded) != 1:
                        return False
                    marker = funded[0][0]
                rows = hc.execute(
                    "SELECT * FROM allocations WHERE scope=? AND json_extract(consumer,'$.task_id')=?",
                    (self.bridge.resource_scope, task_id),
                ).fetchall()
                if any(
                    not r["no_start_proven"]
                    or r["link"] is not None
                    or r["process"] is not None
                    or r["prep"] is not None
                    or r["uncertainty"] is not None
                    or r["state"] not in {"queued", "reserved", "expired", "cancelled", "released"}
                    for r in rows
                ):
                    return False
                proof = dict(
                    kind="typed_pre_tool_request_refusal_no_dispatch11",
                    action=marker,
                    arguments_digest=digest(w["arguments"]),
                    tool_registered=bool(tool),
                    reason=refusal,
                    prior_completed_inference=[a["body"]["request_op"] for a in actions if a["kind"] == "inference"],
                )
                self.store._change(
                    c,
                    t,
                    "task11_pre_tool_wait",
                    proof,
                    state="waiting_resources",
                    phase="resource_wait",
                    reason="process_uncertain",
                )
        return True

    def _step11(self, task_id: str) -> None:
        t = self.store.task(task_id)
        w = work(self.store, task_id)
        assert w
        if t["state"] in TERMINAL | {"needs_review", "awaiting_input"}:
            return
        if t["state"] == "cancel_requested" or self._cancel_intent(task_id):
            self.cancel(task_id, t["revision"])
            return
        dispatch = self.store.dispatch(task_id)
        if t["state"] == "waiting_resources" and dispatch is None:
            return
        if dispatch:
            self.bridge.reconcile(task_id)
            dispatch = self.store.dispatch(task_id)
            if dispatch["result"]:
                with self.store.transaction() as c:
                    c.execute("UPDATE task08_work SET result=? WHERE task_id=?", (encode(dispatch["result"]), task_id))
                    c.execute(
                        "UPDATE task08_actions SET state='completed',result=?,retained_bytes=? WHERE task_id=? AND kind='tool'",
                        (encode(dispatch["result"]), dispatch["result"].get("artifact", {}).get("bytes", 0), task_id),
                    )
                if dispatch["result"]["status"] == "retryable":
                    self._failure(task_id, "tool_failed_known_no_automatic_effect_retry")
                return
            self.bridge.deliver(task_id)
            return
        life = self.host.lifecycle()
        self.store.set_execution_gates(enabled=life["execution_enabled"], paused=life["queue_paused"])
        if not life["execution_enabled"] or life["queue_paused"]:
            return
        if w["plan"].get("context09"):
            from spl.daemon.resource_boundary import ResourceLaunchRefusal

            try:
                self.service.context.check(t["context"])
            except ResourceLaunchRefusal as exc:
                if self._tool_pre_go_wait11(task_id, exc):
                    return
                raise
        if w["arguments"] is None:
            values = None
            if w["plan"]["route"] != "answer":
                try:
                    values = self._input(w)
                except PersonalError:
                    values = None
                if values is None:
                    self._ask(task_id, "unknown_input")
                    return
                with self.store.transaction() as c:
                    c.execute("UPDATE task08_work SET resolved_input=? WHERE task_id=?", (encode(values), task_id))
            complete = [
                a
                for a in self._actions(task_id)
                if a["kind"] == "inference"
                and a["state"] == "completed"
                and a["result"]
                and a["result"].get("state") == "completed"
            ]
            if complete:
                self._consume(task_id, complete[-1]["result"], complete[-1]["body"]["values"])
                return
            if w["plan"]["route"] != "deterministic":
                self._infer(task_id, w, values)
                return
            with self.store.transaction() as c:
                c.execute(
                    "UPDATE task08_work SET arguments=? WHERE task_id=?",
                    (encode({"operation": "sum", "numbers": values}), task_id),
                )
            w = work(self.store, task_id)
        with self.store.transaction() as c:
            tool_authorization(self.store, c, self.store._task_row(c, task_id), self.profile_digest)
        if not any(a["kind"] == "tool" for a in self._actions(task_id)):
            self._reserve(task_id, "tool", {"profile_digest": self.profile_digest, "target": "task:" + task_id})
        self.fault("task08_before_tool_dispatch")
        t = self.store.task(task_id)
        try:
            with self.lock:
                if self._cancel_intent(task_id):
                    self._finish_cancel(task_id)
                    return
                t = self.store.task(task_id)
                if t["state"] in TERMINAL | {"needs_review"}:
                    return
                self.bridge.execute(
                    task_id,
                    {
                        "expected_revision": t["revision"],
                        "capability_version": 2,
                        "profile_digest": self.profile_digest,
                    },
                )
        except Exception as exc:
            if self._tool_pre_go_wait11(task_id, exc):
                return
            raise
        if self.store.dispatch(task_id) is None:
            waiting = self.host.personal_candidate(self.bridge.resource_scope, task_id)
            if waiting and waiting["state"] in {"queued", "expired"}:
                self._change(task_id, "waiting_resources", "resource_wait", waiting["reason"])

    def _hold(self, task_id: str, reason: Any) -> None:
        t = self.store.task(task_id)
        if t["state"] in {"queued", "waiting_resources"}:
            self._change(task_id, "running", "recovery", "dispatch_outcome_unknown")
            t = self.store.task(task_id)
        if t["state"] not in TERMINAL | {"needs_review"}:
            self.store.add_hold(task_id, expected_revision=t["revision"], evidence_digest=digest(reason))

    def _failure(self, task_id: str, reason: str, details: dict | None = None) -> None:
        if details is not None:
            with self.store.transaction() as c:
                row = self.store._task_row(c, task_id)
                # A worker may report an error after concurrent cancellation
                # committed. Keep terminal history immutable in this writer.
                if row["state"] in TERMINAL:
                    return
                old = c.execute(
                    "SELECT body FROM task_events WHERE task_id=? AND kind='task08_failure_diagnostic' ORDER BY seq DESC LIMIT 1",
                    (task_id,),
                ).fetchone()
                if old is None or decode(old[0]) != details:
                    self.store._change(c, row, "task08_failure_diagnostic", details)
        t = self.store.task(task_id)
        if t["state"] in TERMINAL | {"needs_review", "awaiting_input"}:
            return
        if reason in {"process_uncertain", "process_end_unknown", "io_end_unknown", "task_controller_end_unknown"}:
            self._hold(task_id, {"reason": reason, "dispatch": self.store.dispatch(task_id)})
            return
        w85 = work(self.store, task_id)
        if w85 and w85["plan"]["route"] == "solution":
            failure = dict(reason=reason, solution_attempt85=True)
            with self.store.transaction() as c:
                try:
                    failure["no_attempt"] = self.service.solution_execution.no_attempt_proof(task_id, c)
                except Exception:
                    pass  # A failed proof keeps the conservative hold.
                self.store._change(c, self.store._task_row(c, task_id), "solution85_controller_failure", failure)
            self._hold(task_id, failure)
            return
        dispatch = self.store.dispatch(task_id)
        if dispatch and dispatch["result"] is None:
            self._hold(task_id, {"reason": reason, "attempt": dispatch["attempt_id"]})
            return
        resource_reason = reason.startswith(
            ("configured_", "group_", "configuration_required:", "serial_")
        ) or reason in {
            "resource_wait",
            "queue_paused",
            "execution_disabled",
            "external_memory_headroom",
            "disk_reserve",
            "fairness_head_wait",
            "resource_wait_expired",
            "telemetry_stale",
            "telemetry_unknown",
            "admitted_capacity",
            "policy_drain_pending",
            "context_component_disabled",
        }
        if resource_reason and dispatch is None:
            if not self._actions(task_id):
                self._wait_window11(task_id)
            for action in self._actions(task_id):
                if action["kind"] != "inference" or action["state"] == "completed":
                    continue
                for op in (
                    [action["body"]["request_op"]]
                    if action["body"].get("borrowed_resident11")
                    else (action["body"]["request_op"], action["body"]["load_op"])
                ):
                    try:
                        result = self.inference.operation(op)
                    except ModelError:
                        continue
                    if result["state"] not in RUNTIME_TERMINAL or result["state"] == "unknown":
                        self._hold(task_id, dict(reason=reason, operation=result))
                        return
                    self._settle(action, result)
                    break
            if t["state"] != "waiting_resources" or t.get("reason") != reason:
                self._change(task_id, "waiting_resources", "resource_wait", reason)
            return
        pending = [a for a in self._actions(task_id) if a["kind"] == "inference" and a["state"] != "completed"]
        if pending:
            for a in pending:
                self.store.settle_action(task_id, a["action_key"], tokens=None, active_ms=None)
            self._hold(task_id, {"reason": reason, "pending": [a["action_key"] for a in pending]})
            return
        if self._cancel_intent(task_id):
            self._finish_cancel(task_id)
            return
        if (
            reason == "context_component_disabled"
            or reason.startswith("configured_")
            or reason
            in {
                "resource_wait",
                "queue_paused",
                "execution_disabled",
                "external_memory_headroom",
                "disk_reserve",
                "fairness_head_wait",
                "resource_wait_expired",
                "telemetry_stale",
                "telemetry_unknown",
                "admitted_capacity",
            }
        ):
            self._change(task_id, "waiting_resources", "resource_wait", reason)
            return
        self._change(task_id, "failed", "complete", reason)

    def resume(self, task_id: str, revision: int) -> dict[str, Any]:
        from .restore15 import require_new

        require_new(self.store.home, "task", task_id)
        with self.store.transaction() as c:
            row = self.store._task_row(c, task_id)
            self.store._cas(row, revision)
            if (
                row["state"] != "waiting_resources"
                or self.store._holds(c, task_id)
                or c.execute("SELECT 1 FROM dispatches WHERE task_id=?", (task_id,)).fetchone()
            ):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            pinned = c.execute("SELECT plan FROM task08_work WHERE task_id=?", (task_id,)).fetchone()
            if (
                pinned is None
                or decode(pinned[0])["profile_digest"] != self.profile_digest
                or decode(row["snapshot"])["context"]["object_version_ids"] != [self.profile["core_version_id"]]
            ):
                raise PersonalError(ErrorCode.PIN_MISSING)
            self.store._start_guards(c, row)
            self.store._change(
                c, row, "task08_explicit_resume", {}, state="queued", phase="resume", reason="explicit_resource_resume"
            )
        return self.view(task_id)

    def _recover(self) -> None:
        from .restore15 import archived

        # LocalService owns this home's exclusive controller binding. A new
        # controller has no live old turn; canonical terminal/input Tasks also
        # cannot compute. Retire only logical no-process task11 rows. Physical
        # tool/model leases and effect holds are never settled by this fact.
        self.host.pending(self.bridge.resource_scope)
        with self.host.transaction() as c:
            slots = [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM allocations WHERE scope=? AND json_extract(consumer,'$.kind')='task11' AND state IN ('queued','reserved')",
                    (self.bridge.resource_scope,),
                )
            ]
        for slot in slots:
            tid = decode(slot["consumer"])["task_id"]
            from .restore15 import archived

            if archived(self.store.home, "task", tid):
                continue
            try:
                task = self.store.task(tid)
            except PersonalError:
                continue
            no_turn = self._controller11 >= 0 and (self.thread is None or not self.thread.is_alive())
            if task["state"] == "waiting_resources" and slot["state"] == "queued":
                continue
            if task["state"] in TERMINAL | {"awaiting_input"} or no_turn:
                self.host.cancel_wait(slot["key"])
        with self.store.transaction() as c:
            ids = [
                r[0]
                for r in c.execute(
                    "SELECT id FROM tasks WHERE EXISTS(SELECT 1 FROM task08_previews p WHERE p.draft_id=json_extract(tasks.snapshot,'$.draft_id') AND p.draft_revision=json_extract(tasks.snapshot,'$.draft_revision'))"
                )
            ]
        for task_id in ids:
            if archived(self.store.home, "task", task_id):
                continue
            t = self.store.task(task_id)
            self.accepted(t)
            if t["state"] in TERMINAL:
                self._retire_unstarted_tool11(task_id)
            if t["state"] in TERMINAL | {"needs_review", "awaiting_input"}:
                continue
            if t["state"] == "waiting_resources":
                with self.host.transaction() as c:
                    wait = c.execute(
                        "SELECT * FROM allocations WHERE scope=? AND json_extract(consumer,'$.kind')='task11' AND json_extract(consumer,'$.task_id')=? ORDER BY seq DESC LIMIT 1",
                        (self.bridge.resource_scope, task_id),
                    ).fetchone()
                if wait and wait["state"] == "expired":
                    self._wait_outcome11(task_id, wait, terminal=True)
            for a in self._actions(task_id):
                if a["kind"] != "inference" or a["state"] == "completed":
                    continue
                try:
                    r = self.inference.operation(a["body"]["request_op"])
                except ModelError:
                    r = None
                self.store.settle_action(task_id, a["action_key"], tokens=None, active_ms=None)
                if r and self._inference_ended(r):
                    self._settle(a, r)
                    self._consume(task_id, r, a["body"]["values"])
                else:
                    self._hold(
                        task_id,
                        {
                            "reason": "interrupted_inference_requires_reconciliation",
                            "operation": r,
                            "action": a["action_key"],
                        },
                    )
            w85 = work(self.store, task_id)
            if self._cancel_intent(task_id) and not (w85 and w85["plan"]["route"] == "solution"):
                self._finish_cancel(task_id)

    def reconcile(self, task_id: str, *, allow_recovery: bool = False) -> dict[str, Any]:
        with self.lock:
            return self._reconcile(task_id, allow_recovery=allow_recovery)

    def reconcile_terminal_admission96(self, request: dict[str, Any]) -> dict[str, Any]:
        """Settle only an unused zero admission marker after trusted END."""
        from .terminal_admission96 import TerminalAdmission96

        with self.lock:
            return TerminalAdmission96(self).run(request)

    def _reconcile(self, task_id: str, *, allow_recovery: bool = False) -> dict[str, Any]:
        from .restore15 import archived

        if archived(self.store.home, "task", task_id):
            return self.view(task_id)
        w = work(self.store, task_id)
        if w is None:
            return self.bridge.reconcile(task_id, allow_recovery=allow_recovery)
        if w["plan"]["route"] == "solution":
            return self.service.solution_execution.reconcile(task_id)
        if self.store.dispatch(task_id):
            self.bridge.reconcile(task_id, allow_recovery=allow_recovery)
        elif allow_recovery and self.store.task(task_id)["state"] == "needs_review":
            if self._recover_pre_go11(task_id):
                return self.view(task_id)
            self.inference.reconcile()
            pending = [a for a in self._actions(task_id) if a["kind"] == "inference" and a["state"] != "completed"]
            outcomes = []
            for a in pending:
                request = True
                try:
                    r = self.inference.operation(a["body"]["request_op"])
                except ModelError as exc:
                    if exc.code != "runtime_operation_missing":
                        raise
                    request = False
                    if a["body"].get("borrowed_resident11"):
                        r = {"state": "cancelled", "reason": "borrowed_request_never_registered"}
                    else:
                        try:
                            r = self.inference.operation(a["body"]["load_op"])
                        except ModelError as exc:
                            if exc.code != "runtime_operation_missing":
                                raise
                            r = {"state": "cancelled", "reason": "command_never_registered"}
                if r["state"] not in RUNTIME_TERMINAL or r["state"] == "unknown":
                    return self.view(task_id)
                if request and r["state"] == "completed" and not self._inference_ended(r):
                    return self.view(task_id)
                outcomes.append((a, r))
            if outcomes:
                proof = {
                    "kind": "authoritative_reconciliation",
                    "digest": digest([{"action": a["action_key"], "outcome": r} for a, r in outcomes]),
                }
                for h in self.store.task(task_id)["effect_hold_refs"]:
                    self.store.resolve_hold(h, proof=proof)
                t = self.store.task(task_id)
                cancelled = self._cancel_intent(task_id)
                completed = (
                    all(
                        self._inference_ended(r) and r.get("result", {}).get("validation") == "closed-json-v1"
                        for _, r in outcomes
                    )
                    and not cancelled
                )
                self.store.reconcile_task(
                    task_id,
                    expected_revision=t["revision"],
                    state="cancelled" if cancelled else "queued" if completed else "failed",
                    proof=proof,
                )
                for a, r in outcomes:
                    self._settle(a, r)
                    if completed:
                        self._consume(task_id, r, a["body"]["values"])
        return self.view(task_id)

    def execute(self, task_id: str, body: dict[str, Any], *, retry: bool = False) -> dict[str, Any]:
        from .restore15 import require_new

        require_new(self.store.home, "task", task_id)
        if self.stop.is_set():
            raise ModelError("task_controller_closing")
        if self.service.context.accounting.for_task(task_id):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        if work(self.store, task_id) is None:
            return self.bridge.execute(task_id, body, retry=retry)
        raise PersonalError(ErrorCode.SCOPE_DENIED)  # Accepted08 intent already owns its one bounded controller.

    def cancel(self, task_id: str, expected_revision: int) -> dict[str, Any]:
        with self.lock:
            return self._cancel(task_id, expected_revision)

    def _retire_unstarted_tool11(self, task_id):
        # Canonical cancellation/terminal history plus an exact no-dispatch,
        # never-prepared Host row can retire only this logical reservation.
        t = self.store.task(task_id)
        if t["state"] not in TERMINAL and not self._cancel_intent(task_id):
            return
        if self.store.dispatch(task_id) is not None:
            return
        with self.host.transaction() as c:
            keys = [
                r[0]
                for r in c.execute(
                    "SELECT key FROM allocations WHERE scope=? AND json_extract(consumer,'$.task_id')=? AND json_extract(consumer,'$.kind') IS NOT 'task11' AND state IN('queued','reserved','expired') AND no_start_proven=1 AND link IS NULL AND prep IS NULL AND process IS NULL AND uncertainty IS NULL",
                    (self.bridge.resource_scope, task_id),
                )
            ]
        # cancel_wait rechecks the physical no-start vector under its Host writer;
        # immutable key/consumer cannot be repurposed between these operations.
        for key in keys:
            self.host.cancel_wait(key)

    def _cancel(self, task_id: str, expected_revision: int) -> dict[str, Any]:
        from .restore15 import require_new

        require_new(self.store.home, "task", task_id)
        w85 = work(self.store, task_id)
        if w85 and w85["plan"]["route"] == "solution":
            return self.service.solution_execution.cancel(task_id, expected_revision)
        if self.service.context.accounting.for_task(task_id):
            return self.service.context.accounting.cancel(task_id, expected_revision)
        if work(self.store, task_id) is None:
            return self.bridge.cancel(task_id, expected_revision)
        t = self.store.request_cancel(task_id, expected_revision=expected_revision)
        self._retire_unstarted_tool11(task_id)
        with self.host.transaction() as c:
            waits = [
                r[0]
                for r in c.execute(
                    "SELECT key FROM allocations WHERE scope=? AND json_extract(consumer,'$.kind')='task11' AND json_extract(consumer,'$.task_id')=? AND state='queued'",
                    (self.bridge.resource_scope, task_id),
                )
            ]
        for key in waits:
            self.host.cancel_wait(key)
        if t["state"] in TERMINAL:
            return self.view(task_id)
        if self.store.dispatch(task_id):
            return self.bridge.cancel(task_id, t["revision"])
        if t["effect_hold_refs"]:
            self._change(task_id, "needs_review", "review", "cancel_requested_unknown")
            return self.view(task_id)
        if self._operations11.get(task_id):
            r = self.inference.cancel(self._operations11[task_id])
            if r["state"] == "unknown":
                self._hold(task_id, r)
                self._change(task_id, "needs_review", "review", "cancel_requested_unknown")
                return self.view(task_id)
        for a in self._actions(task_id):
            if a["kind"] != "inference" or a["state"] == "completed":
                continue
            op = a["body"]["request_op"]
            try:
                r = self.inference.operation(op)
            except ModelError as exc:
                if exc.code != "runtime_operation_missing":
                    raise
                if a["body"].get("borrowed_resident11"):
                    r = {"state": "cancelled", "reason": "borrowed_request_never_registered"}
                else:
                    op = a["body"]["load_op"]
                    try:
                        r = self.inference.operation(op)
                    except ModelError as exc:
                        if exc.code != "runtime_operation_missing":
                            raise
                        r = {"state": "cancelled", "reason": "command_never_registered"}
            if r["state"] not in RUNTIME_TERMINAL:
                r = self.inference.cancel(op)
            if (
                r["state"] == "unknown"
                or r["state"] not in RUNTIME_TERMINAL
                or (op == a["body"]["request_op"] and r["state"] == "completed" and not self._inference_ended(r))
            ):
                self._settle(a, {"state": "unknown", "reason": "cancel_end_unproven", "operation": r})
                self._hold(task_id, r)
                return self.view(task_id)
            self._settle(a, r)
        self._finish_cancel(task_id)
        return self.view(task_id)

    def answer(self, task_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if (
            set(body) != {"expected_revision", "question_id", "question_revision", "operation_key", "text"}
            or work(self.store, task_id) is None
        ):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        self.store.answer(task_id, **body)
        return self.view(task_id)

    def lineage(self, task_id: str) -> dict[str, Any]:
        t = self.store.task(task_id)
        w = work(self.store, task_id)
        if w is None or t["state"] not in TERMINAL:
            raise PersonalError(ErrorCode.REVISION_CONFLICT)
        return self.save(
            {
                "id": None,
                "expected_revision": 0,
                "text": t["original_request"],
                "route": w["plan"]["route"],
                "input_refs": w["plan"]["inputs"],
                "lineage": task_id,
            }
        )

    def view(self, task_id: str) -> dict[str, Any]:
        if self.service.context.accounting.for_task(task_id):
            return self.service.context.accounting.view(task_id)
        w = work(self.store, task_id)
        if w is None:
            return self.bridge.view(task_id)
        t = self.store.task(task_id)
        d = self.store.dispatch(task_id)
        result = d["result"] if d else w["result"]
        if result and result.get("status") == "succeeded":
            from .task_tools import validate_artifact

            validate_artifact(self.store, task_id, result["value"], result["artifact"])
        with self.store.transaction() as c:
            q = c.execute(
                "SELECT id,revision,text FROM questions WHERE task_id=? AND lifecycle='open'", (task_id,)
            ).fetchone()
            failure = c.execute(
                "SELECT body FROM task_events WHERE task_id=? AND kind='task08_failure_diagnostic' ORDER BY seq DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            pre_go = c.execute(
                "SELECT body FROM task_events WHERE task_id=? AND kind='task11_pre_go_refusal' ORDER BY seq DESC LIMIT 1",
                (task_id,),
            ).fetchone()
        actions = (
            [] if t["state"] in TERMINAL else ["reconcile"] + ([] if t["state"] == "cancel_requested" else ["cancel"])
        )
        if t["state"] == "waiting_resources" and d is None and not t["effect_hold_refs"]:
            actions.append("resume")
        from .restore15 import archived

        if archived(self.store.home, "task", task_id):
            actions = []
        extra = {}
        if w["plan"]["route"] == "solution":
            binding = w["plan"]["solution85"]
            extra["solution_input"] = {k: binding[k] for k in ("solution_ref", "arguments", "expected_output")}
            with self.store.transaction() as c:
                execution = c.execute("SELECT body FROM solution12_executions WHERE task_id=?", (task_id,)).fetchone()
            if execution:
                try:
                    attempt = self.service.qualification_attempts.get(decode(execution[0])["attempt_id"])
                    extra["solution_attempt"] = attempt["observation"]
                except PersonalError as exc:
                    if exc.code != ErrorCode.MISSING_ENTITY:
                        raise
        return {
            "task": t,
            "execution_reason": t["reason"],
            "execution": {
                "capability_version": 2,
                "profile_digest": w["plan"]["profile_digest"],
                "qualified_task": True,
                "state": t["state"],
                "reason": t["reason"],
                "allowed_actions": actions,
                "attempt_id": d["attempt_id"] if d else None,
                "run_id": d["run_id"] if d else None,
                "result": result,
                "question": dict(q) if q else None,
                "phase_usage": self._actions(task_id),
                "phase_limits": w["plan"]["phase_limits"],
                "route": w["plan"]["route"],
                "failure_details": decode(failure[0])
                if failure
                else decode(pre_go[0])["diagnostic"]
                if pre_go
                else None,
                "context09": self.service.context.task_view(task_id)
                if t["context"].get("context_plan_digest")
                else None,
                **extra,
            },
        }

    def close(self) -> None:
        from .shutdown86 import remaining, scope

        with scope(time.monotonic() + 16):
            return self._close86()

    def _close86(self):
        from .shutdown86 import remaining

        self.stop.set()
        errors = []
        for op in list(self._operations11.values()):
            if op:
                try:
                    self.inference.cancel(op)
                except BaseException as exc:
                    errors.append(exc)
        if self.thread:
            self.thread.join(remaining(8))
            if self.thread.is_alive():
                errors.append(ModelError("task_controller_end_unknown"))
        until = time.monotonic() + remaining(8)
        for thread in list(self._workers11.values()):
            thread.join(max(0, until - time.monotonic()))
            if thread.is_alive():
                errors.append(ModelError("task_controller_end_unknown"))
        if not errors:
            try:
                self.bridge.close()
            except BaseException as exc:
                errors.append(exc)
        # Keep home exclusivity when a controller may still act.
        if not errors and self._controller11 >= 0:
            os.close(self._controller11)
            self._controller11 = -1
        if errors:
            error = ModelError("task_controller_end_unknown")
            error.cleanup_errors = [str(e) for e in errors]
            raise error
