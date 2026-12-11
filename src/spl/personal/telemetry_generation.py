"""Durable content-free JSON bridge. Source write precedes idempotent SQLite ACK."""

from __future__ import annotations
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4
import hashlib
import json
import re

TERMINAL = {"succeeded", "failed", "cancelled", "unknown", "interrupted"}


def technical_facts(identity):
    """Normalize only the closed technical vocabulary, never custom labels."""
    facts = identity.get("technical_facts") or {}
    quant = facts.get("quantization")
    quants = {"F32", "F16", "BF16", "Q2_K", "Q3_K", "Q4_0", "Q4_K_M", "Q4_K_S", "Q5_K_M", "Q5_0", "Q6_K", "Q8_0"}
    architecture = facts.get("architecture") or facts.get("family")
    families = ("llama", "qwen", "mistral", "gemma", "flux", "whisper")
    return {
        "quantization": quant if quant in quants else "other" if quant else None,
        "architecture": next(
            (f for f in families if isinstance(architecture, str) and architecture.lower().startswith(f)),
            "other" if architecture else None,
        ),
    }


def task_model_snapshot(profile):
    from .generation_identity import resolved

    identity = resolved(profile)
    public = identity.get("origin") == "catalog"
    engine = identity.get("runtime_id")
    return {
        **technical_facts(identity),
        "scope": "public" if public else "private",
        "public_id": identity.get("profile_id") if public else None,
        "revision": str(identity["profile_revision"])
        if public and identity.get("profile_revision") is not None
        else None,
        "runtime": engine
        if engine in {"llama.cpp", "stable-diffusion.cpp", "whisper.cpp", "onnx"}
        else "other"
        if engine
        else None,
        "reason": None,
    }


def marker(generation, telemetry):
    if telemetry is None:
        return
    state = generation.get("state", "unknown")
    status = {"loading": "queued", "generating": "started", "cancelling": "running", "interrupted": "unknown"}.get(
        state, state
    )
    if status not in {"queued", "started", "running", "succeeded", "failed", "cancelled", "unknown", "expired"}:
        status = "unknown"
    confirmed = generation.get("request_end_confirmed", generation.get("exit_confirmed"))
    identity = generation.get("model_identity") or generation.get("resolved_model_identity") or {}
    private = identity.get("origin") != "catalog"
    engine = identity.get("engine") or {}
    runtime = engine.get("id")
    if runtime not in {"llama.cpp", "stable-diffusion.cpp", "whisper.cpp", "onnx"}:
        runtime = "other" if runtime else None
    backend = str(engine["backend"]).lower() if engine.get("backend") else None
    if backend not in {"cpu", "metal", "cuda", "vulkan", "rocm", "onnx"}:
        backend = "other" if backend else None
    config = generation.get("effective_configuration") or generation.get("requested_configuration") or {}
    # Unknown custom revisions never expose file names, URLs or content digests.
    model = {
        **technical_facts(identity),
        "scope": "private" if private else "public",
        "public_id": None if private else identity.get("profile_id"),
        "revision": None if private else identity.get("profile_revision"),
        "runtime": runtime,
        "runtime_build": engine.get("source_commit") or engine.get("runtime_sha256"),
        "backend": backend,
        "context_tokens": config.get("context_tokens"),
        "max_output_tokens": config.get("max_output_tokens", generation.get("max_tokens")),
        "thinking": config.get("thinking") if config.get("thinking") in {"on", "off"} else None,
        "offload_layers": generation.get("offloaded_layers")
        if type(generation.get("offloaded_layers")) is int and generation["offloaded_layers"] >= 0
        else None,
        "concurrency": generation.get("runtime_concurrency"),
        "placement": engine.get("placement") if engine.get("placement") in {"host", "docker", "remote"} else None,
        "sampling": {
            k: v
            for k, v in (generation.get("native_request_options") or {}).items()
            if k
            in {
                "temperature",
                "top_p",
                "top_k",
                "min_p",
                "repeat_penalty",
                "presence_penalty",
                "frequency_penalty",
                "seed",
            }
        },
        "reason": None if identity.get("status") == "recorded" else "not_reported",
    }
    if model["revision"] is not None:
        model["revision"] = str(model["revision"])
    usage_confirmed = bool(generation.get("usage_confirmed"))
    usage = {
        k: generation.get(k) if usage_confirmed else None
        for k in ("input_tokens", "output_tokens", "total_tokens", "cached_input_tokens", "reasoning_tokens")
    }
    if (
        usage_confirmed
        and usage["total_tokens"] is None
        and usage["input_tokens"] is not None
        and usage["output_tokens"] is not None
    ):
        usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]
    if usage_confirmed:
        usage["cached_input_tokens"] = generation.get("cache_tokens")
    usage.update(
        authority="runtime" if usage_confirmed else "unknown", reason=None if usage_confirmed else "not_reported"
    )
    requested = generation.get("resolved_model_identity") or {}
    requested_public = requested.get("origin") == "catalog"
    requested_model = {
        **technical_facts(requested),
        "scope": "public" if requested_public else "private" if requested else "unknown",
        "public_id": requested.get("profile_id") if requested_public else None,
        "revision": str(requested["profile_revision"])
        if requested_public and requested.get("profile_revision") is not None
        else None,
        "reason": None if requested else "not_reported",
    }
    requested_config = generation.get("requested_configuration") or {}
    requested_model.update(
        {key: requested_config.get(key) for key in ("context_tokens", "max_output_tokens", "thinking")}
    )
    if identity.get("status") != "recorded":
        model = {
            "scope": "unknown",
            "reason": "not_started" if not generation.get("native_dispatch_started") else "not_reported",
        }
    props = {
        "status": status,
        "role": "generation",
        "modality": "embedding"
        if generation.get("kind") == "embedding"
        else "rerank"
        if generation.get("kind") == "rerank"
        else "text",
        "end_confirmed": confirmed,
        "requested_model": requested_model,
        "actual_model": model,
        "usage": usage,
        "hardware_snapshot_id": getattr(telemetry, "latest_hardware_snapshot_id", None),
    }
    failure = generation.get("error_code")
    if state in TERMINAL and failure:
        props["code"] = (
            "admission"
            if failure
            in {
                "insufficient_resources",
                "memory_pressure",
                "model_memory_exceeded",
                "model_exceeds_docker_memory_limit",
                "gpu_unavailable",
                "resource_wait",
                "admission_denied",
            }
            else "context"
            if failure in {"context_full", "context_length_exceeded", "prompt_too_large"}
            else "output_limit"
            if failure == "response_limit"
            else "runtime"
        )
    if state in TERMINAL:
        props["timings"] = {
            k: generation.get(k) for k in ("queue_ms", "load_ms", "ttft_ms", "prefill_ms", "decode_ms", "total_ms")
        }
        native = generation.get("timings") or {}
        props["timings"].update(
            total_ms=(
                generation.get("elapsed_seconds") * 1000
                + (generation.get("queue_ms") or 0)
                + (generation.get("load_seconds") or 0) * 1000
            )
            if generation.get("elapsed_seconds") is not None
            else None,
            ttft_ms=generation.get("ttft_seconds") * 1000 if generation.get("ttft_seconds") is not None else None,
            load_ms=generation.get("load_seconds") * 1000 if generation.get("load_seconds") is not None else None,
            cold=generation.get("cold_start"),
            prefill_ms=native.get("prompt_ms"),
            decode_ms=native.get("predicted_ms"),
            authority="runtime" if native else "monotonic" if generation.get("ttft_seconds") is not None else "unknown",
            reason=None if native else "not_reported",
        )
        resources = generation.get("resource_snapshot") or {}
        peak = generation.get("memory_bytes")
        measured = generation.get("resource_measured_at") or generation.setdefault(
            "telemetry_resource_measured_at", datetime.now(timezone.utc).isoformat()
        )
        if isinstance(measured, (int, float)):
            measured = datetime.fromtimestamp(measured, timezone.utc).isoformat()
        props["resources"] = {
            **{k: resources.get(k) for k in ("estimated_memory_bytes", "reserved_memory_bytes", "budget_memory_bytes")},
            "observed_peak_memory_bytes": peak
            if type(peak) is int and peak > 0 and generation.get("native_dispatch_started")
            else None,
            "scope": "runtime",
            "source": "existing_admission_runtime",
            "measured_at": measured,
            "reason": None if resources else "not_reported",
        }
    # A state milestone, not one event per output fragment.
    signature = hashlib.sha256(json.dumps(props, sort_keys=True).encode()).hexdigest()
    markers = generation.setdefault("telemetry_markers_v1", [])
    if markers and markers[-1]["signature"] == signature:
        return
    if len(markers) >= 24:
        return  # bounded analytics milestones only, never model output
    occurred = datetime.now(timezone.utc).isoformat()
    owner = re.fullmatch(r"#(agent-run|task|chat)/([a-f0-9-]{36})", generation.get("source_url", ""))
    task_owner = re.fullmatch(r"#studio/[a-z_.]+\?run=([a-f0-9-]{36})", generation.get("source_url", ""))
    markers.append(
        {
            "owner_ref": {"kind": owner[1], "id": owner[2]}
            if owner
            else {"kind": "task_model", "id": task_owner[1]}
            if task_owner
            else None,
            "source": "qualification"
            if generation.get("telemetry_qualification")
            else "model_api"
            if generation.get("model_api_connection_id")
            else "personal",
            "id": str(uuid4()),
            "signature": signature,
            "event_type": "generation_transition",
            "subject": generation["id"],
            "model_key": identity.get("profile_id") or generation.get("profile_id"),
            "properties": props,
            "occurred_at": occurred,
        }
    )
    return True


def reconcile(generation, telemetry):
    if telemetry is None:
        return
    for item in generation.get("telemetry_markers_v1", []):
        with telemetry.store.transaction() as c:
            # Reconciliation is frequent and may replay a long saved history.
            # Check durable ACK before decoding any parent trace or snapshot.
            if c.execute("SELECT 1 FROM telemetry_markers WHERE marker=?", ("json:" + item["id"],)).fetchone():
                continue
            props = deepcopy(item["properties"])
            source = item.get("source", "personal")
            origin = None
            owner = item.get("owner_ref")
            if owner:
                props["parent_id"] = owner["id"]
                if owner["kind"] == "agent-run":
                    row = c.execute(
                        "SELECT json_extract(body,'$.hub_origin'),json_extract(body,'$.caller'),json_extract(body,'$.root_run_id') FROM agent_runs WHERE id=?",
                        (owner["id"],),
                    ).fetchone()
                    if row:
                        from .database import decode

                        origin = decode(row[0]) if row[0] else None
                        caller = decode(row[1]) if row[1] else {}
                        props["root_id"] = caller.get("run_id") if caller.get("kind") == "studio_preset" else row[2]
                        if caller.get("kind") == "studio_preset":
                            saved = c.execute(
                                "SELECT json_extract(body,'$.snapshot.hub_origin') FROM experience WHERE id=?",
                                ("studio-run/" + str(caller.get("run_id")),),
                            ).fetchone()
                            if saved and saved[0]:
                                origin = decode(saved[0])
                        source = (
                            caller.get("traffic_class")
                            if caller.get("traffic_class") in {"demo", "internal", "qualification"}
                            else "studio"
                            if caller.get("kind") == "studio_preset"
                            else source
                        )
                elif owner["kind"] == "chat":
                    source = "chat"
                elif owner["kind"] == "task_model":
                    row = c.execute("SELECT body FROM task_model_runs WHERE id=?", (owner["id"],)).fetchone()
                    if row:
                        from .database import decode

                        task = decode(row[0])
                        scope = task.get("input_scope", [])
                        props["root_id"] = (
                            scope[1] if len(scope) > 1 and scope[0] in {"agent", "preset", "chat"} else task["id"]
                        )
                        source = "chat" if scope and scope[0] == "chat" else "studio"
                elif owner["kind"] == "task":
                    row = c.execute("SELECT body FROM python_tasks WHERE id=?", (owner["id"],)).fetchone()
                    if row:
                        from .database import decode

                        task = decode(row[0])
                        props["root_id"] = task.get("root_run_id", task["id"])
                        caller = task.get("caller", {})
                        if caller.get("traffic_class") in {"demo", "internal", "qualification"}:
                            source = caller["traffic_class"]

            if origin and not origin.get("customized"):
                props.update(
                    recipe_release_id=origin.get("release_id"),
                    recipe_variant=origin.get("variant_id"),
                    recipe_configuration=origin.get("configuration"),
                )
            for key in ("requested_model", "actual_model"):
                model = props.get(key, {})
                if model.get("scope") == "private":
                    model["pseudonym"] = telemetry.pseudonym(c, "model:" + str(item.get("model_key")))
            telemetry.record(
                item["event_type"],
                item["subject"],
                props,
                conn=c,
                marker="json:" + item["id"],
                occurred_at=item.get("occurred_at"),
                source=source,
            )
            if not owner:
                telemetry.record(
                    "request_transition",
                    item["subject"],
                    {
                        "kind": "model",
                        "role": "root",
                        "status": props["status"],
                        "end_confirmed": props.get("end_confirmed"),
                    },
                    conn=c,
                    marker="json-request:" + item["id"],
                    occurred_at=item.get("occurred_at"),
                    source=source,
                )
            if props.get("code") == "admission":
                telemetry.record(
                    "admission_refused",
                    item["subject"],
                    {"role": "generation", "code": "admission"},
                    conn=c,
                    marker="json-admission:" + item["id"],
                    source=source,
                )


def preparation_marker(record, kind):
    state = record.get("state", "unknown")
    status = {
        "copying": "running",
        "preparing": "running",
        "downloading": "running",
        "loading": "running",
        "setting_up": "running",
        "verifying": "running",
        "ready": "succeeded",
        "complete": "succeeded",
        "completed": "succeeded",
        "imported": "succeeded",
        "interrupted": "unknown",
        "paused": "waiting",
        "needs_setup": "waiting",
    }.get(state, state)
    if status not in {
        "planned",
        "queued",
        "started",
        "running",
        "waiting",
        "succeeded",
        "failed",
        "cancelled",
        "expired",
        "rejected",
        "unknown",
        "skipped",
        "ready",
    }:
        return False
    props = {"kind": kind, "status": status}
    signature = kind + ":" + status
    markers = record.setdefault("telemetry_markers_v1", [])
    if markers and markers[-1]["signature"] == signature or len(markers) >= 24:
        return False
    markers.append(
        {
            "id": str(uuid4()),
            "signature": signature,
            "event_type": "preparation_transition",
            "subject": record.get("telemetry_operation_id") or record["id"],
            "source": "qualification" if kind == "qualification" else "personal",
            "properties": props,
        }
    )
    return True
