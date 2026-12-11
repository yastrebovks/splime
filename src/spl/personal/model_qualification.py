"""Computer-specific probes over the existing native model owner."""

from copy import deepcopy
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import secrets
import statistics
from threading import Event, Thread
import time

from spl.hardware import hardware
from .local_python.environment import write_json
from .local_python.service import PythonFailure, operation_id
from .model_catalog import ModelError
from .validation import new_id, validate

TERMINAL = {"succeeded", "failed", "cancelled", "interrupted", "unknown"}
POLICY_KEYS = (
    "model_context_tokens",
    "model_slots",
    "model_cpu_threads",
    "gpu_use",
    "gpu_layers",
    "gpu_device",
)


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def stable_hardware(host):
    return {
        "os": host["os"],
        "arch": host["arch"],
        "os_release": platform.release(),
        "macos_version": platform.mac_ver()[0],
        "cpu": host["cpu"],
        "total_memory_bytes": host["memory"]["total_bytes"],
        "gpus": [
            {
                k: g.get(k)
                for k in (
                    "id",
                    "pci_bus",
                    "cuda_uuid",
                    "vendor",
                    "name",
                    "memory_bytes",
                    "backend",
                    "available",
                    "driver",
                    "compute_capability",
                    "vulkan",
                    "rocm",
                )
            }
            for g in host["gpus"]
        ],
    }


class Qualifications:
    def __init__(self, owner):
        from .database import safe_directory

        self.shared = owner.cache / "qualifications"
        os.close(safe_directory(self.shared))
        self.owner = owner
        self.jobs = {}
        self.active = {}
        self.cancels = {}
        self.threads = {}
        self.closing = False
        self.shared_stamp = None
        self.shared_indexes = {}
        for path in owner.root.glob("qualification-*.json"):
            value = json.loads(path.read_text())
            self.jobs[value["id"]] = value
            if value["state"] not in TERMINAL:
                unstarted = not value.get("lease_acquired") or value.get("phase") == "leased_no_effect"
                value.update(
                    state="interrupted" if unstarted else "unknown",
                    end_confirmed=unstarted,
                    status="Failed qualification",
                    reason="Personal restarted. Qualification is not replayed.",
                )
                write_json(path, value)
            if not value["end_confirmed"] and value.get("lease_acquired"):
                self.active[value["profile_id"]] = value["id"]
        self.reconcile()

    def _update(self, entity, **changes):
        with self.owner.lock:
            record = self.jobs[entity]
            record.update(changes)
            record["revision"] += 1
            from .telemetry_generation import preparation_marker, reconcile

            telemetry = getattr(getattr(self.owner, "service", None), "telemetry", None)
            changed = preparation_marker(record, "qualification") if telemetry else False
            write_json(self.owner.root / ("qualification-" + entity + ".json"), record)
            if record.get("state") == "succeeded" and record.get("end_confirmed") and record.get("identity_digest"):
                # Share observations, never another home's jobs or execution rights.
                temporary = self.shared / (record["identity_digest"] + "-" + new_id() + ".json")
                write_json(temporary, record)
                os.replace(temporary, self.shared / (record["identity_digest"] + ".json"))
            search = getattr(getattr(self.owner, "service", None), "search", None)
            if search:
                search.invalidate()
            saved = deepcopy(record)
        if changed:
            reconcile(saved, telemetry)
        return saved

    def get(self, entity):
        validate("personal_id", entity)
        self.reconcile()
        with self.owner.lock:
            if entity not in self.jobs:
                raise PythonFailure("missing_entity", 404, "Qualification not found.")
            return deepcopy(self.jobs[entity])

    def operation(self, entity):
        validate("personal_id", entity)
        with self.owner.lock:
            found = next((q for q in self.jobs.values() if q["operation_id"] == entity), None)
            if found is None:
                raise PythonFailure(
                    "missing_entity",
                    404,
                    "No accepted measurement was found for this operation. No new measurement was started.",
                )
            return deepcopy(found)

    def blocked(self, profile, token=None):
        self.reconcile()
        with self.owner.lock:
            return profile in self.active and self.active[profile] != token

    def identity(self, profile, host=None, limits=None, task=None, configuration=None):
        root = self.owner
        model = root.profile(profile)
        installed = getattr(root, "models", {}).get(profile, {})
        limits = dict(limits or root.service.host.policy()["limits"])
        host = host or root.hardware_view()
        if configuration:
            from .chat_settings import checked_configuration

            facts = root.service.chats._profile(profile)
            configuration = checked_configuration(
                configuration,
                {**facts, "context_tokens": facts.get("context_tokens") or configuration.get("context_tokens", 512)},
            )
            limits.update(
                model_context_tokens=configuration["context_tokens"],
                gpu_use={"cpu": "off", "gpu": "on", "auto": limits.get("gpu_use", "auto")}[configuration["run_on"]],
                gpu_layers=configuration["gpu_layers"],
            )
        cuda = getattr(root, "official_cuda", None)
        backend = (
            "CPU"
            if limits.get("gpu_use") == "off" or cuda and cuda.selection["backend"] == "CPU"
            else root.snapshot["runtime"].get("backend", "Metal")
        )
        data = {
            "model": {
                "kind": model["kind"],
                "files": [f["sha256"] for f in model["files"]],
                "template_override": model.get("template_sha256"),
                "projector": model.get("projector_sha256"),
            },
            "runtime": {
                "release": root.snapshot["runtime"]["release"],
                "archive_sha256": root.snapshot["runtime"]["sha256"],
                "backend": backend,
                "cuda_version": root.snapshot["runtime"].get("cuda_version"),
            },
            "configuration": {k: limits.get(k, -1 if k == "gpu_device" else None) for k in POLICY_KEYS},
            "hardware": stable_hardware(host),
        }
        task = task or (next(iter(model.get("tasks", {})), None) if model.get("kind") == "task" else None)
        if task:
            from .task_qualification import fixture_identity, driver_identity

            data["model"]["fixture_identity"] = fixture_identity()
            data["model"]["task"] = task
            data["model"]["task_configuration"] = deepcopy(model.get("tasks", {}).get(task, {}))
            data["model"]["component_sha256"] = [c["sha256"] for c in model.get("components", [])]
            data["model"]["task_driver_identity"] = driver_identity()
        if installed.get("task_components", {}).get("projector"):
            data["model"]["projector"] = next(
                (c["sha256"] for c in model.get("components", []) if c["role"] == "projector"),
                model.get("projector_sha256"),
            )
        if model.get("kind") == "task":
            data["model"]["files"] = [c["sha256"] for c in model["components"]]
            data["runtime"] = {
                "release": model["engine"]["min_release"],
                "archive_sha256": installed.get("runtime_sha256"),
                "backend": installed.get("placement", "host") + "-" + installed.get("runtime_backend", "CPU").lower(),
                "accelerator_preference": installed.get("runtime_accelerator", "auto"),
                "media_lock": installed.get("media_worker", {}).get("lock_digest"),
            }
        if installed.get("placement") == "docker":
            from .sandbox_profile import BASE_IMAGE

            facts = root.service.placements.docker()
            data["runtime"] = {
                "release": model["engine"]["min_release"],
                "archive_sha256": installed.get("runtime_sha256"),
                "backend": "docker-" + installed.get("runtime_backend", "CPU").lower(),
                "base_image": BASE_IMAGE,
                "media_lock": installed.get("media_worker", {}).get("lock_digest"),
                "docker_version": facts.get("version"),
                "memory_measurement": "Container cgroup memory usage",
            }
        return digest(data), data

    def summary(self, profile, host=None, limits=None, task=None, configuration=None):
        model = self.owner.profile(profile)
        task = task or (next(iter(model.get("tasks", {})), None) if model.get("kind") == "task" else None)
        self.reconcile()
        current, identity = self.identity(profile, host, limits, task, configuration)
        path = self.shared / (current + ".json")
        shared = None
        if path.is_file() and not path.is_symlink():
            candidate = json.loads(path.read_text())
            if (
                candidate.get("identity_digest") == current
                and candidate.get("state") == "succeeded"
                and candidate.get("end_confirmed")
            ):
                shared = {**candidate, "shared_on_computer": True, "stale": False}
        if shared is None:
            # Earlier records also keyed pool/admission ceilings. Reuse only
            # their exact measured hardware/runtime/model configuration.
            candidate = self._shared_candidate(identity, task)
            if candidate:
                shared = {**candidate, "identity_digest": current, "shared_on_computer": True, "stale": False}
        with self.owner.lock:
            values = sorted(
                (
                    q
                    for q in self.jobs.values()
                    if q["profile_id"] == profile
                    and q.get("task") == task
                    and q.get("status")
                    and q["state"] != "cancelled"
                ),
                key=lambda q: q["created_at"],
                reverse=True,
            )
            value = deepcopy(values[0]) if values else None
        if shared and (
            value is None or value.get("identity_digest") != current or value["created_at"] < shared["created_at"]
        ):
            return shared
        if value is None:
            return None
        value["stale"] = bool(value.get("identity_digest")) and value["identity_digest"] != current
        if value["stale"]:
            value["stale_reason"] = (
                "Model, runtime, resources or this computer changed. Qualify again for current measurements."
            )
        return value

    def _shared_candidate(self, identity, task):
        # Keep filenames and identity digests, not every home's full historical
        # checks/metrics. Read only the winning record when a caller needs it.
        keys = tuple(tuple(sorted(identity[k])) for k in ("runtime", "model", "configuration"))
        shape = (task, keys)

        def key(record):
            return digest(
                [
                    record.get("hardware_fingerprint"),
                    *[
                        {k: record.get(field, {}).get(k) for k in names}
                        for field, names in zip(("runtime", "model_identity", "configuration"), keys)
                    ],
                ]
            )

        wanted = key(
            {
                "hardware_fingerprint": digest(identity["hardware"]),
                "runtime": identity["runtime"],
                "model_identity": identity["model"],
                "configuration": identity["configuration"],
            }
        )
        with self.owner.lock:
            stamp = self.shared.stat().st_mtime_ns
            if stamp != self.shared_stamp:
                self.shared_indexes = {}
                self.shared_stamp = stamp
            if shape not in self.shared_indexes:
                index = {}
                for path in self.shared.glob("*.json"):
                    if path.is_symlink() or not path.is_file():
                        continue
                    record = json.loads(path.read_text())
                    if (
                        record.get("task") != task
                        or record.get("state") != "succeeded"
                        or not record.get("end_confirmed")
                        or record.get("status") not in {"Runs well", "Runs slowly"}
                    ):
                        continue
                    identity_key = key(record)
                    previous = index.get(identity_key)
                    if previous is None or record["created_at"] > previous[0]:
                        index[identity_key] = (record["created_at"], path.name)
                self.shared_indexes[shape] = index
            selected = self.shared_indexes[shape].get(wanted)
            if selected is None:
                return None
            path = self.shared / selected[1]
            if path.is_symlink() or not path.is_file():
                return None
            record = json.loads(path.read_text())
            if (
                key(record) != wanted
                or record.get("task") != task
                or record.get("state") != "succeeded"
                or not record.get("end_confirmed")
                or record.get("status") not in {"Runs well", "Runs slowly"}
            ):
                return None
            return record

    def pending(self, profile):
        with self.owner.lock:
            value = next(
                (
                    q
                    for q in self.jobs.values()
                    if q["profile_id"] == profile
                    and (q["state"] not in TERMINAL or not q["end_confirmed"] and q.get("lease_acquired"))
                ),
                None,
            )
            return deepcopy(value) if value else None

    def start(self, profile, value):
        root = self.owner
        root.service.local_python._mutation()
        if (
            not isinstance(value, dict)
            or not {"operation_id"} <= set(value)
            or set(value) - {"operation_id", "task", "configuration"}
        ):
            raise PythonFailure("invalid_schema", 400, "Provide one operation_id.")
        operation_id(value["operation_id"])
        model = root.profile(profile)
        if value.get("configuration"):
            from .chat_settings import checked_configuration

            facts = root.service.chats._profile(profile)
            value = {
                **value,
                "configuration": checked_configuration(
                    value["configuration"],
                    {
                        **facts,
                        "context_tokens": facts.get("context_tokens")
                        or value["configuration"].get("context_tokens", 512),
                    },
                ),
            }
        from .task_qualification import SUPPORTED

        task = (
            value.get("task") or next((t for t in model.get("tasks", {}) if t in SUPPORTED), None)
            if model["kind"] == "task" or value.get("task")
            else None
        )
        if task and (task not in SUPPORTED or task not in model["tasks"]):
            raise PythonFailure("qualification_kind", 422, "Choose a supported task for this profile.")
        if not task and model["kind"] != "chat":
            raise PythonFailure("qualification_kind", 422, "Choose a task model or a chat model for qualification.")
        self.reconcile()
        with root.lock:
            if self.closing:
                raise PythonFailure("qualification_unavailable", 409, "Personal is closing.")
            prior = next((q for q in self.jobs.values() if q["operation_id"] == value["operation_id"]), None)
            if prior:
                if prior["profile_id"] != profile or prior.get("requested_configuration") != value.get("configuration"):
                    raise PythonFailure("idempotency_conflict", 409, "This operation ID belongs to another model.")
                return deepcopy(prior)
            if root.model(profile)["state"] != "ready":
                raise PythonFailure(
                    "model_not_ready", 409, "Verify and set up this model first. Qualification never downloads models."
                )
            if self.pending(profile) or profile in self.active:
                raise PythonFailure(
                    "qualification_busy",
                    409,
                    "This model already has a qualification or unconfirmed END. Review its existing attempt.",
                )
            entity = new_id()
            now = time.time()
            with root.pin_lock:
                occupants = [p["name"] for p in root.pins.values() if p["profile_id"] == profile]
            waiting_for = ", ".join(occupants) if occupants else "the model to be free"
            self.jobs[entity] = {
                "id": entity,
                "operation_id": value["operation_id"],
                "profile_id": profile,
                "state": "queued",
                "created_at": now,
                "revision": 0,
                "queue_reason": "Waiting for " + waiting_for + ". Starts automatically.",
                "end_confirmed": False,
                "lease_acquired": False,
                "phase": "queued",
                "status": None,
                "reason": None,
                "checks": {},
                "metrics": {},
                "active_generation_id": None,
                "generation_ids": [],
                "process_identity": None,
            }
            if task:
                self.jobs[entity]["task"] = task
            if value.get("configuration"):
                self.jobs[entity]["requested_configuration"] = deepcopy(value["configuration"])
            self.cancels[entity] = Event()
            self._update(entity)
            thread = Thread(target=self._run, args=(entity,), daemon=True, name="qualify-" + entity)
            self.threads[entity] = thread
            thread.start()
            return deepcopy(self.jobs[entity])

    def cancel(self, entity):
        self.owner.service.local_python._mutation()
        job = self.get(entity)
        with self.owner.lock:
            if job["end_confirmed"] and job["state"] in TERMINAL:
                return job
            if entity in self.cancels:
                self.cancels[entity].set()
            if job.get("active_task_id"):
                self.owner.service.task_models.cancel(job["active_task_id"])
            if job.get("active_generation_id"):
                self.owner.cancel(job["active_generation_id"])
            return self._update(entity, state="cancelling", queue_reason=None)

    def _take(self, entity, ai):
        root = self.owner
        profile = self.jobs[entity]["profile_id"]
        deadline = time.monotonic() + 1800
        while True:
            if self.cancels[entity].is_set() or self.closing:
                return False
            if time.monotonic() >= deadline:
                raise PythonFailure("qualification_queue_timeout", 409, "Qualification queue wait timed out.")
            if ai.request_lock.acquire(timeout=0.05):
                try:
                    with root.service.local_python.lock, root.lock, root.pin_lock:
                        occupants = [p["name"] for p in root.pins.values() if p["profile_id"] == profile]
                        busy = (
                            any(s["busy"] for s in ai.slots)
                            or ai.loaded
                            and ai.loaded["state"] != "loaded"
                            or any(g["state"] not in TERMINAL for g in ai.generations.values())
                        )
                        if not occupants and not busy and profile not in self.active:
                            self.active[profile] = entity
                            self._update(
                                entity,
                                lease_acquired=True,
                                phase="leased_no_effect",
                                queue_reason=None,
                                state="loading",
                            )
                            return True
                        who = ", ".join(occupants) if occupants else "an active model request or unconfirmed process"
                        reason = "Waiting for " + who + ". Starts automatically."
                        if self.jobs[entity].get("queue_reason") != reason:
                            self._update(entity, queue_reason=reason)
                finally:
                    ai.request_lock.release()
            self.cancels[entity].wait(0.05)

    def _stop(self, entity, deadline):
        return self.closing or self.cancels[entity].is_set() or time.monotonic() >= deadline

    def _probe(self, entity, ai, payload, deadline):
        def accepted(record):
            ids = [*self.jobs[entity]["generation_ids"], record["id"]]
            self._update(entity, active_generation_id=record["id"], generation_ids=ids)

        generation = ai.chat(
            payload,
            qualification=entity,
            request_label="Model qualification",
            on_accepted=accepted,
            **(
                {"configuration": self.jobs[entity]["requested_configuration"]}
                if self.jobs[entity].get("requested_configuration")
                else {}
            ),
            guard=lambda: self._guard(entity, deadline),
        )
        while True:
            generation = ai.generation(generation["id"])
            if generation["state"] in TERMINAL:
                break
            if self._stop(entity, deadline):
                ai.cancel(generation["id"])
            time.sleep(0.03)
        self._update(entity, active_generation_id=None)
        if generation["state"] != "succeeded" or not generation["request_end_confirmed"]:
            raise PythonFailure(
                generation.get("error_code") or "qualification_probe_failed",
                422,
                generation.get("error") or "The model probe did not finish with confirmed END.",
            )
        return generation

    def _guard(self, entity, deadline):
        if self._stop(entity, deadline):
            raise ModelError("qualification_cancelled_or_timed_out")
        if self.active.get(self.jobs[entity]["profile_id"]) != entity:
            raise ModelError("qualification_lease_lost")

    def _run(self, entity):
        if self.jobs[entity].get("task"):
            from .task_qualification import run

            return run(self, entity)
        root = self.owner
        job = self.jobs[entity]
        profile = job["profile_id"]
        ai = None
        acquired = False
        ended = True
        failure = None
        observations = []
        deadline = time.monotonic() + 600
        try:
            ai = root.runtime_for(profile)
            acquired = self._take(entity, ai)
            if not acquired:
                return
            deadline = time.monotonic() + 600
            self._guard(entity, deadline)
            with ai.request_lock, root.service.local_python.lock, root.lock:
                self._update(entity, phase="initial_unload", process_identity=(ai.loaded or {}).get("process_identity"))
                if not ai._unload()["exit_confirmed"]:
                    raise ModelError("qualification_initial_unload_unknown")
            # Never use the old model's END as proof for a subsequent new load.
            self._update(entity, phase="load", process_identity=None)
            key, identity = self.identity(profile, configuration=job.get("requested_configuration"))
            ai.load(
                {
                    "profile_id": profile,
                    **({"configuration": job["requested_configuration"]} if job.get("requested_configuration") else {}),
                },
                qualification=entity,
                aborted=lambda: self._stop(entity, deadline),
                queue_seconds=180,
            )
            loaded = deepcopy(ai.loaded)
            props = ai._json("GET", "/props")
            build = props.get("build_info")
            if not isinstance(build, (str, dict)) or not build:
                raise ModelError("qualification_runtime_build_unknown")
            self._update(
                entity,
                state="checking",
                identity_digest=key,
                hardware_fingerprint=digest(identity["hardware"]),
                configuration=identity["configuration"],
                runtime={**identity["runtime"], "build_info": build},
                model_identity={**identity["model"], "chat_template_sha256": loaded["chat_template_sha256"]},
                process_identity=loaded["process_identity"],
                checks={"load": {"passed": True, "seconds": loaded["load_seconds"]}},
                actual_configuration={
                    k: loaded.get(k)
                    for k in (
                        "threads",
                        "context_tokens",
                        "backend",
                        "driver_version",
                        "runtime_sha256",
                        "metal",
                        "offloaded_layers",
                        "gpu_observation",
                        "gpu_memory",
                        "gpu_verified",
                    )
                },
            )
            nonce = "qualified-" + secrets.token_hex(12)
            schema = {
                "type": "object",
                "additionalProperties": False,
                "required": ["confirmation"],
                "properties": {"confirmation": {"type": "string", "enum": [nonce]}},
            }
            payload = {
                "profile_id": profile,
                "session_id": "qualification-" + entity,
                "cache": False,
                "thinking": "off",
                "max_tokens": 128,
                "messages": [
                    {
                        "role": "user",
                        "content": "Call record_confirmation exactly once using its schema. Do not answer in prose.",
                    }
                ],
                "tools": [
                    {
                        "type": "function",
                        "function": {
                            "name": "record_confirmation",
                            "description": "Record the exact confirmation.",
                            "parameters": schema,
                        },
                    }
                ],
            }
            g = self._probe(entity, ai, payload, deadline)
            observations.append(g)
            calls = g["tool_calls"]
            passed = (
                len(calls) == 1
                and calls[0]["name"] == "record_confirmation"
                and calls[0]["arguments"] == {"confirmation": nonce}
            )
            checks = {
                **self.jobs[entity]["checks"],
                "tools": {"passed": passed, "generation_id": g["id"], "tool_calls": calls, "expected": nonce},
            }
            self._update(entity, checks=checks)
            if not passed:
                raise ModelError("qualification_tool_call_failed")
            for thinking in ("off", "on"):
                nonce = "qualified-" + secrets.token_hex(12)
                schema["properties"]["confirmation"]["enum"] = [nonce]
                payload.update(
                    tools=[],
                    thinking=thinking,
                    max_tokens=2048,
                    schema=deepcopy(schema),
                    messages=[{"role": "user", "content": "Return the constrained JSON object."}],
                )
                g = self._probe(entity, ai, payload, deadline)
                observations.append(g)
                passed = g.get("result") == {"confirmation": nonce} and (thinking == "off" or bool(g.get("reasoning")))
                checks = {
                    **self.jobs[entity]["checks"],
                    "schema_" + thinking: {
                        "passed": passed,
                        "generation_id": g["id"],
                        "result": g.get("result"),
                        "expected": nonce,
                        "reasoning_observed": bool(g.get("reasoning")),
                    },
                }
                self._update(entity, checks=checks)
                if not passed:
                    raise ModelError("qualification_schema_or_thinking_failed")
            if any(
                type(g.get(k)) not in (int, float) or not g[k] > 0
                for g in observations
                for k in ("ttft_seconds", "tokens_per_second", "memory_bytes")
            ):
                raise ModelError("qualification_metrics_unknown")
            ttft = statistics.median(g["ttft_seconds"] for g in observations)
            speed = statistics.median(g["tokens_per_second"] for g in observations)
            peak = max(g["memory_bytes"] for g in observations)
            if not (ttft > 0 and speed > 0 and peak > 0):
                raise ModelError("qualification_metrics_unknown")
            self._update(
                entity,
                metrics={
                    "ttft_seconds": ttft,
                    "tokens_per_second": speed,
                    "peak_memory_bytes": peak,
                    "memory_measurement": "Observed owned process-tree RSS, not total GPU allocation",
                    "load_seconds": loaded["load_seconds"],
                    "probes": [
                        {
                            k: g.get(k)
                            for k in (
                                "id",
                                "ttft_seconds",
                                "tokens_per_second",
                                "memory_bytes",
                                "input_tokens",
                                "output_tokens",
                            )
                        }
                        for g in observations
                    ],
                },
                thresholds={
                    "max_ttft_seconds": 5,
                    "min_tokens_per_second": 8,
                    "method": "Median of tool and two schema probes. Not a quality score.",
                },
            )
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, ModelError, PythonFailure) as exc:
            reasons = {
                "qualification_tool_call_failed": "The model did not make the required tool call.",
                "qualification_schema_or_thinking_failed": "The required JSON object or separate reasoning in thinking mode was missing.",
                "qualification_runtime_build_unknown": "The runtime did not report its build information.",
                "qualification_initial_unload_unknown": "The previous model process has not confirmed END.",
                "qualification_metrics_unknown": "The runtime did not report complete timing and memory measurements.",
                "qualification_cancelled_or_timed_out": "Qualification was cancelled or reached its time limit.",
            }
            failure = getattr(exc, "public_message", None) or reasons.get(
                str(exc), "Qualification could not complete. Review its saved generation details."
            )
        finally:
            cancelled = self.cancels[entity].is_set() or self.closing
            if acquired:
                try:
                    self._update(entity, state="unloading", queue_reason=None)
                except (OSError, ValueError):
                    failure = failure or "Qualification status could not be saved."
                with ai.request_lock, root.service.local_python.lock, root.lock:
                    try:
                        ended = bool(ai._unload()["exit_confirmed"])
                    except (OSError, ValueError):
                        ended = bool(
                            ai.last_runtime.get("exit_confirmed") and ai.last_runtime.get("qualification_id") == entity
                        )
                        failure = failure or "Qualification cleanup status could not be saved."
                    if ended:
                        self.active.pop(profile, None)
            checks = {
                **self.jobs[entity]["checks"],
                "unload": {"passed": ended if acquired else None, "executed": acquired},
            }
            metrics = self.jobs[entity]["metrics"]
            success = acquired and not failure and not cancelled and ended and len(observations) == 3
            well = success and metrics["ttft_seconds"] <= 5 and metrics["tokens_per_second"] >= 8
            status = (
                "Runs well" if well else "Runs slowly" if success else None if cancelled else "Failed qualification"
            )
            reason = (
                "All probes passed. Median TTFT ≤5 s and speed ≥8 tokens/s."
                if well
                else "All probes passed, but median TTFT exceeds5 s or speed is below8 tokens/s."
                if success
                else "Cancelled. No successful qualification was awarded."
                if cancelled
                else failure or "Qualification did not complete."
            )
            self._update(
                entity,
                state="unknown" if not ended else "cancelled" if cancelled else "succeeded" if success else "failed",
                end_confirmed=ended,
                ended_at=time.time(),
                checks=checks,
                status=status,
                reason=reason,
                active_generation_id=None,
            )

    def reconcile(self):
        with self.owner.lock:
            for profile, entity in list(self.active.items()):
                if entity in self.threads and self.threads[entity].is_alive():
                    continue
                job = self.jobs[entity]
                if job.get("task"):
                    child = job.get("active_task_id")
                    tasks = getattr(self.owner.service, "task_models", None)
                    if tasks and child and tasks.status(child).get("end_confirmed"):
                        self.active.pop(profile, None)
                        self._update(
                            entity,
                            state="interrupted",
                            end_confirmed=True,
                            status="Failed qualification",
                            reason="The previous task ended. Qualification is not replayed.",
                        )
                    continue
                runtime = self.owner.runtime_for(profile)

                def belongs(record):
                    return (
                        record.get("qualification_id") == entity
                        or job.get("phase") == "initial_unload"
                        and bool(job.get("process_identity"))
                        and record.get("process_identity") == job["process_identity"]
                    )

                # Cleanup-only reconciliation after a previous close timed out.
                if runtime.loaded and belongs(runtime.loaded) and runtime.server:
                    try:
                        if runtime.server.status().get("exit_confirmed") and runtime.request_lock.acquire(
                            blocking=False
                        ):
                            try:
                                runtime._unload()
                            finally:
                                runtime.request_lock.release()
                    except (OSError, ValueError):
                        pass  # No positive END: preserve the lease/hold.
                proof = runtime.last_runtime
                if (
                    (not runtime.loaded or not belongs(runtime.loaded))
                    and proof.get("exit_confirmed")
                    and belongs(proof)
                ):
                    self.active.pop(profile, None)
                    self._update(
                        entity,
                        state="interrupted",
                        end_confirmed=True,
                        status="Failed qualification",
                        reason="The previous qualification process ended. It was not replayed.",
                    )

    def close(self):
        self.closing = True
        for entity in list(self.threads):
            self.cancels[entity].set()
            task = self.jobs[entity].get("active_task_id")
            if task:
                self.owner.service.task_models.cancel(task)
            generation = self.jobs[entity].get("active_generation_id")
            if generation:
                self.owner.cancel(generation)
        for thread in list(self.threads.values()):
            thread.join(12)
        if any(thread.is_alive() for thread in self.threads.values()):
            raise RuntimeError("Model qualification shutdown END is unknown")
