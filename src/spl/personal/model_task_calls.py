"""Task contracts within a Function's existing revocable model capability."""

from copy import deepcopy
import time

from .local_python.service import PythonFailure
from .task_contracts import validate_request
from .task_catalog import recommendations


def checked_tasks(ai, tasks):
    if type(tasks) is not dict or len(tasks) > 12:
        raise PythonFailure("model_access_invalid", 422, "Choose at most twelve bounded task permissions.")
    from .task_contracts import contracts

    result = {}
    for task, rule in tasks.items():
        if (
            task not in contracts()
            or task in {"chat", "text.embed"}
            or type(rule) is not dict
            or set(rule)
            - {
                "profiles",
                "max_calls",
                "max_tokens",
                "max_audio_seconds",
                "max_pages",
                "max_images",
                "max_pixels",
                "max_characters",
                "max_documents",
            }
        ):
            raise PythonFailure(
                "model_access_invalid", 422, "Choose a supported task with exact profiles and finite limits."
            )
        profiles = rule.get("profiles")
        calls = rule.get("max_calls")
        if (
            not isinstance(profiles, list)
            or not 1 <= len(profiles) <= 8
            or len(set(profiles)) != len(profiles)
            or type(calls) is not int
            or not 1 <= calls <= 64
        ):
            raise PythonFailure("model_access_invalid", 422, "Each task requires profiles and 1–64 calls.")
        for profile in profiles:
            if not isinstance(profile, str) or profile != "auto" and task not in ai.profile(profile)["tasks"]:
                raise PythonFailure("model_access_invalid", 422, "Every task profile must implement that task.")
        ceilings = {
            "max_tokens": 262144,
            "max_audio_seconds": 86400,
            "max_pages": 10000,
            "max_images": 1000,
            "max_pixels": 1_000_000_000,
            "max_characters": 1_000_000,
            "max_documents": 256,
        }
        for key, ceiling in ceilings.items():
            if key in rule and (type(rule[key]) is not int or not 1 <= rule[key] <= ceiling):
                raise PythonFailure("model_access_invalid", 422, "Task limits must be positive bounded integers.")
        required = (
            ["max_audio_seconds"]
            if task in {"asr.transcribe", "audio.diarize"}
            else ["max_pages"]
            if task == "ocr.document"
            else ["max_images"]
            if task == "vision.describe"
            else ["max_documents", "max_characters"]
            if task == "text.rerank"
            else ["max_characters"]
            if task == "tts.speak"
            else ["max_images", "max_pixels"]
            if task.startswith("image.")
            else []
        )
        for key in required:
            if key not in rule:
                raise PythonFailure("model_access_invalid", 422, "Set " + key + " for " + task + ".")
        result[task] = deepcopy(rule)
    return result


def pin_access(service, access):
    value = deepcopy(access)
    from .task_catalog import ready_candidates

    profiles, memory = ready_candidates(service)
    selected = recommendations(
        profiles,
        memory,
        ready_only=True,
        commercial_only=service.experience.preferences().get("commercial_only", False),
    )
    approved = value.get("profiles", [])
    if approved:
        eligible = [p for p in profiles if "auto" in approved or p["id"] in approved]
        chat = recommendations(
            eligible,
            memory,
            ready_only=True,
            commercial_only=service.experience.preferences().get("commercial_only", False),
        ).get("chat")
        if "auto" in approved and chat is None:
            raise PythonFailure(
                "task_model_missing", 409, "Set up a Ready approved chat model before starting this Function."
            )
        value["profiles"] = list(dict.fromkeys(chat if p == "auto" else p for p in approved))
        value["chat_profile"] = chat or value["profiles"][0]
    for task, rule in value.get("tasks", {}).items():
        if "auto" in rule["profiles"]:
            profile = selected.get(task)
            if profile is None:
                raise PythonFailure(
                    "task_model_missing", 409, "Set up a Ready model for " + task + " before starting this Function."
                )
            rule["profiles"] = list(dict.fromkeys(profile if p == "auto" else p for p in rule["profiles"]))
    return value


def accept(broker, entity, op, request, task):
    scope = broker.scopes[entity]
    value = validate_request(deepcopy(request["value"]))
    kind = value["task"]
    rule = scope["access"].get("tasks", {}).get(kind)
    if rule is None:
        raise PythonFailure("task_scope_denied", 403, "This task is outside approved Function model access.")
    if kind == "text.rerank" and not {"max_documents", "max_characters"} <= set(rule):
        raise PythonFailure(
            "task_scope_denied",
            403,
            "Review document and character allowances in a new Function version before enabling reranking.",
        )
    profile = value.get("profile", "auto")
    if profile == "auto":
        profile = rule["profiles"][0]
    if profile not in rule["profiles"]:
        raise PythonFailure("task_scope_denied", 403, "This profile is outside approved Function task access.")
    value["profile"] = profile
    value["operation_id"] = op
    from .task_models import TaskModels

    for ref in TaskModels._refs(value["input"]) if kind not in {"tts.speak", "image.generate", "text.rerank"} else []:
        broker.service.media.resolve(ref, ("function", entity))
    kinds = [kind]
    companion = None
    if kind == "asr.transcribe" and value.get("options", {}).get("diarize"):
        speaker_rule = scope["access"].get("tasks", {}).get("audio.diarize")
        if not speaker_rule:
            raise PythonFailure(
                "task_scope_denied", 403, "Speaker alignment also requires approved audio.diarize access."
            )
        companion = {"profile": speaker_rule["profiles"][0]}
        kinds.append("audio.diarize")
    if task["model_usage"]["calls"] + len(kinds) > scope["access"]["calls"]:
        raise PythonFailure("task_limit_exceeded", 429, "The Function model call budget is exhausted.")
    reserved = {}
    limits = {}
    for current in kinds:
        current_rule = scope["access"]["tasks"][current]
        usage = task.setdefault("task_model_usage", {}).setdefault(
            current, {"calls": 0, "audio_seconds": 0, "pages": 0, "images": 0, "tokens": 0}
        )
        if usage["calls"] >= current_rule["max_calls"]:
            raise PythonFailure("task_limit_exceeded", 429, "The Function task call budget is exhausted.")
        bounds = {
            key: current_rule[key] - usage.get(key[4:], 0)
            for key in ("max_audio_seconds", "max_pages", "max_images", "max_pixels", "max_characters", "max_documents")
            if key in current_rule
        }
        if any(v <= 0 for v in bounds.values()):
            raise PythonFailure("task_limit_exceeded", 429, "The Function task media budget is exhausted.")
        reserved[current] = {key[4:]: amount for key, amount in bounds.items()}
        if current == kind:
            limits = bounds
        else:
            companion["limits"] = bounds
    token_bound = 0
    if kind in {"vision.describe", "ocr.document", "text.rerank"}:
        token_bound = min(
            scope["access"]["tokens"] - task["model_usage"]["tokens"],
            rule.get("max_tokens", scope["access"]["tokens"]) - task["task_model_usage"][kind].get("tokens", 0),
        )
        agent_id = task.get("agent_run_id")
        limit_kind = "function_budget"
        if agent_id:
            agent = broker.service.agents._check(agent_id)
            agent_remaining = agent["budgets"]["tokens"] - agent["usage"]["tokens"] - agent["allocation"]["tokens"]
            if agent_remaining < token_bound:
                limit_kind = "agent_budget"
            token_bound = min(token_bound, agent_remaining)
        if token_bound < 1:
            from .token_limits import reason

            error = PythonFailure("task_limit_exceeded", 429, "The token budget is exhausted.")
            error.limit_reason = reason(limit_kind)
            raise error
        limits["_token_budget_kind"] = limit_kind
        limits["max_total_tokens"] = token_bound
        reserved[kind]["tokens"] = token_bound
    for current, amounts in reserved.items():
        usage = task["task_model_usage"][current]
        for key, amount in amounts.items():
            usage[key] = usage.get(key, 0) + amount
        usage["calls"] += 1
    task["model_usage"]["calls"] += len(kinds)
    task["model_usage"]["tokens"] += token_bound
    limits["_companion"] = companion
    task["model_calls"].append(
        {
            "operation_id": op,
            "profile_id": profile,
            "task": kind,
            "state": "queued",
            "created_at": time.time(),
            "main_thread": request["main_thread"],
            "request_end_confirmed": False,
            "generation_id": None,
            "task_model_id": None,
            "reserved_media": reserved,
            "reserved_tokens": token_bound,
        }
    )
    broker.python._put("tasks", task)
    return value, limits, reserved


def run(broker, entity, op, value, limits, reserved):
    from .agents import StopAgent

    control = broker.scopes[entity]["operations"][op]
    current = None
    failure = None
    agent_charged = False
    limits = deepcopy(limits)
    companion = limits.pop("_companion", None)
    bound = limits.get("max_total_tokens", 0)
    agent_id = None
    try:
        parent = broker._guard(entity)
        agent_id = parent.get("agent_run_id")
        if agent_id and bound:
            broker.service.agents._reserve_model(agent_id, entity + ":" + op, bound, source="function_task")
            agent_charged = True
        current = broker.service.task_models.run(
            value,
            scope=("function", entity),
            source="Function",
            guard=lambda: broker._guard(entity),
            limits=limits,
            companion=companion,
        )
        control["task_model_id"] = current["id"]
        broker._change(entity, op, task_model_id=current["id"])
        while True:
            current = broker.service.task_models.status(current["id"])
            if broker._aborted(entity, op) and not current.get("end_confirmed"):
                broker.service.task_models.cancel(current["id"])
            broker._change(
                entity,
                op,
                state=current["state"],
                request_end_confirmed=current["end_confirmed"],
                queue_reason=current.get("queue_reason"),
            )
            if not current.get("end_confirmed"):
                broker._response(entity, op, {**current, "id": op})
            if current.get("end_confirmed") or current["state"] == "unknown":
                break
            time.sleep(0.05)
    except (PythonFailure, OSError, ValueError, KeyError, StopAgent) as error:
        failure = {
            "error": getattr(error, "public_message", getattr(error, "message", "The scoped task could not finish.")),
            "error_code": getattr(error, "code", getattr(error, "state", "runtime_unavailable")),
        }
        if getattr(error, "limit_reason", None):
            failure["limit_reason"] = error.limit_reason
    finally:
        proven = current is None or current.get("end_confirmed", False)
        control["end_confirmed"] = proven
        if proven:
            actual = (current or {}).get("usage", {})
            child = (
                broker.service.task_models.status(current["companion_task_id"])
                if current and current.get("companion_task_id")
                else None
            )
            with broker.python.lock:
                task = broker.python._get("tasks", entity)
                for kind, amounts in reserved.items():
                    used = actual if kind == value["task"] else (child or {}).get("usage", {})
                    for key, amount in amounts.items():
                        task["task_model_usage"][kind][key] -= amount - (
                            used.get(key, 0) if key == "tokens" else min(amount, used.get(key, 0))
                        )
                task["model_usage"]["tokens"] += actual.get("tokens", 0) - bound
                broker.python._put("tasks", task)
        actual = (current or {}).get("usage", {})
        known = proven and (current is None or actual.get("tokens", 0) == 0 or actual.get("usage_confirmed", False))
        record = {
            "request_end_confirmed": proven,
            "usage_confirmed": known,
            "conservative_tokens": actual.get("tokens", bound),
            "input_tokens": actual.get("input_tokens", actual.get("tokens", 0)),
            "output_tokens": actual.get("output_tokens", 0),
        }
        if agent_charged:
            broker.service.agents._settle_model(agent_id, entity + ":" + op, record, undispatched=current is None)
        if proven and actual.get("tokens", 0) > bound and bound:
            failure = {
                "error": "Runtime usage exceeded the Function task token reservation. No result was returned to the calling Function.",
                "error_code": "task_model_usage",
            }
        state = (current or {}).get("state", "failed") if proven else "unknown"
        if failure:
            state = "failed" if proven else "unknown"
        if current and proven and not failure:
            try:
                broker._guard(entity)
                from .task_data import function_result

                current = function_result(broker.service, current, entity)
            except (PythonFailure, StopAgent) as error:
                failure = {
                    "error": getattr(
                        error,
                        "public_message",
                        getattr(error, "message", "The scoped task ended after its access was revoked."),
                    ),
                    "error_code": getattr(error, "code", getattr(error, "state", "task_scope_denied")),
                }
                state = "failed"
        detail = (failure or {}).get("limit_reason") or (current or {}).get("limit_reason")
        if detail and detail["kind"] == "agent_budget" and agent_id:
            from .token_limits import budget_reason

            with broker.service.agents.lock:
                parent_reason = budget_reason(broker.service.agents._read(agent_id))
            detail = {**parent_reason, **detail, "message": parent_reason["message"]}
            if current:
                broker.service.task_models._update(current["id"], limit_reason=detail)
        if detail:
            with broker.python.lock:
                task = broker.python._get("tasks", entity)
                task["limit_reason"] = detail
                broker.python._put("tasks", task)
        broker._change(
            entity,
            op,
            state=state,
            request_end_confirmed=proven,
            billed_tokens=actual.get("tokens", 0) if known else bound,
            usage_confirmed=known,
            input_tokens=record["input_tokens"],
            output_tokens=record["output_tokens"],
            limit_reason=detail,
            settled=proven,
        )
        broker._response(
            entity,
            op,
            {
                **(current or {}),
                "id": op,
                "state": state,
                "end_confirmed": proven,
                "request_end_confirmed": proven,
                **(failure or {}),
            },
        )
