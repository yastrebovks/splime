"""Task entry point subordinate to Personal's one model/resource owner."""

from copy import deepcopy
from pathlib import Path
from threading import RLock, Event, Thread
import base64
import json
import os
import re
import shutil
import sys
import time
from .database import decode, encode, safe_directory
from .local_python.service import PythonFailure
from .local_python.environment import write_json
from .local_python.supervisor import OwnedProcess
from .model_pool import RecoveredProcess
from .model_catalog import ModelError
from .task_contracts import validate_request, validate_output, validate_media_input, contracts
from .task_catalog import recommendations
from .task_adapters import ADAPTERS, align_speakers, task_adapter
from .runtime_placements import host_environment
from .validation import new_id, digest
from .media import REF

TERMINAL = {"succeeded", "failed", "cancelled", "partial", "interrupted", "unknown"}


def docker_failure(outputs, journal, done):
    from .task_media_worker import MEDIA_ERRORS

    code = done.get("error_code") or "runtime_unavailable"
    error_path = Path(outputs) / "error.json"
    if error_path.is_file() and error_path.stat().st_size <= 2048:
        failure = json.loads(error_path.read_text())
        if failure.get("error_code") in {
            "runtime_killed",
            "task_limit_exceeded",
            "task_input_too_large",
            "runtime_invalid_output",
            *MEDIA_ERRORS,
        }:
            code = failure["error_code"]
        if (
            code == "task_pages_exceeded"
            and type(failure.get("page_count")) is int
            and 1 <= failure["page_count"] <= 10000
        ):
            total = failure["page_count"]
            return code, "Pages: this PDF has " + str(total) + (
                " page." if total == 1 else " pages."
            ) + " Choose an ascending range within 1–" + str(total) + "."
    evidence = json.loads(journal.read_text())
    if evidence.get("end_confirmed") and evidence.get("end_fact", {}).get("state", {}).get("OOMKilled") is True:
        code = "system_out_of_memory"
    message = (
        "Stopped by the system: out of memory. Use GPU, reduce context, choose a smaller model, or close other apps."
        if code == "system_out_of_memory"
        else "The runtime was killed; the cause is unconfirmed. Review Diagnostics before trying again."
        if code == "runtime_killed"
        else "The selected Docker runtime could not finish this task."
    )
    if code in MEDIA_ERRORS:
        return ("task_unsupported_input" if code == "task_audio_needs_pauses" else code), MEDIA_ERRORS[code]
    return code, message


class TaskModels:
    def __init__(self, service):
        self.service = service
        self.owner = service.local_ai
        self.lock = RLock()
        self.root = self.owner.root / "task-runs"
        os.close(safe_directory(self.root))
        self.sampled = {}
        self.threads = {}
        self.cancels = {}
        self.force_stops = set()
        self.processes = {}
        self.generations = {}
        self.guards = {}
        self.holds = {}
        self.wakeup = Event()
        self.closing = False
        from .linux_memory import MemoryPressure

        self.pressure = MemoryPressure()
        with service.store.transaction() as conn:
            rows = [
                decode(r[0])
                for r in conn.execute(
                    "SELECT body FROM task_model_runs WHERE coalesce(json_extract(body,'$.end_confirmed'),0)=0"
                )
            ]
        for row in rows:
            if row.get("end_confirmed"):
                continue
            proven = row.get("dispatched") is False
            if row.get("process_directory"):
                process = RecoveredProcess(row["process_directory"], row["process_identity"])
                proven = process.ended()
                if not proven:
                    self.processes[row["id"]] = process
            if row.get("docker_journal"):
                try:
                    from .task_docker import cleanup, DockerSourceError

                    proven = cleanup(row["docker_journal"]) and proven
                except (OSError, ValueError, DockerSourceError):
                    proven = False
            if row.get("generation_id"):
                try:
                    proven = bool(self.owner.generation(row["generation_id"]).get("request_end_confirmed")) and (
                        proven or not row.get("process_directory")
                    )
                except PythonFailure:
                    proven = False
            self._update(
                row["id"],
                state="interrupted" if proven else "unknown",
                end_confirmed=proven,
                error_code=None if proven else "task_end_unknown",
                error="Personal restarted. This task is not replayed.",
            )
            if (
                proven
                and row["task"]
                in {"tts.speak", "image.remove_background", "image.generate", "image.edit", "image.upscale"}
                and not row.get("result")
            ):
                self._settle_data_partial(row["id"])
            if row.get("companion_task_id") and not self._read(row["companion_task_id"]).get("end_confirmed"):
                proven = False
                self._update(row["id"], state="unknown", end_confirmed=False, error_code="task_end_unknown")
            if not proven:
                self.holds[row["id"]] = row.get("hold", {})
        self.recheck = Thread(target=self._recheck_ends, daemon=True, name="task-model-end")
        self.recheck.start()
        if self.holds:
            self.wakeup.set()

    def _recheck_ends(self):
        while not self.closing:
            pending = [entity for entity in tuple(self.holds) if self._read(entity)["state"] == "unknown"]
            self.wakeup.wait(0.5 if pending else None)
            self.wakeup.clear()
            if self.closing:
                return
            for entity in pending:
                if entity in self.threads and self.threads[entity].is_alive():
                    continue
                self.cancel(entity)

    def _read(self, entity, conn=None):
        if conn is None:
            with self.service.store.transaction() as conn:
                return self._read(entity, conn)
        row = conn.execute("SELECT body FROM task_model_runs WHERE id=?", (entity,)).fetchone()
        if not row:
            raise PythonFailure("missing_entity", 404, "The task was not found.")
        return decode(row[0])

    def _update(self, entity, **changes):
        with self.lock, self.service.store.transaction() as conn:
            row = self._read(entity, conn)
            row.update(changes)
            if row.get("end_confirmed"):
                row["phase"] = {
                    "succeeded": "Completed",
                    "cancelled": "Cancelled",
                    "partial": "Partial result",
                    "failed": "Failed",
                    "interrupted": "Interrupted · not replayed",
                }.get(row["state"], row["state"])
                row["queue_reason"] = None
                if row.get("input_preparation") and row["state"] == "succeeded":
                    row["phase"] = "Model input prepared · no inference"
            elif row.get("state") == "unknown":
                row["phase"] = "Status needs checking · waiting for runtime END"
            if row.get("timings", {}).get("total_ms") is not None:
                row["duration_seconds"] = row["timings"]["total_ms"] / 1000
            conn.execute("UPDATE task_model_runs SET body=? WHERE id=?", (encode(row), entity))
            return row

    def list(self):
        with self.service.store.transaction() as conn:
            return [
                decode(r[0])
                for r in conn.execute(
                    "SELECT body FROM task_model_runs WHERE coalesce(json_extract(body,'$.input_preparation'),0)=0 ORDER BY rowid DESC LIMIT 100"
                )
            ]

    def unfinished(self, profile=None):
        with self.service.store.transaction() as conn:
            rows = [
                decode(r[0])
                for r in conn.execute("SELECT body FROM task_model_runs WHERE json_extract(body,'$.end_confirmed')=0")
            ]
        return [r for r in rows if profile is None or r["profile_id"] == profile]

    def status(self, entity):
        row = self._read(entity)
        if not row.get("end_confirmed"):
            elapsed = max(0, (time.time() - row.get("created_at", time.time())) * 1000)
            timings = row.get("timings", {})
            queued = timings.get("queued_ms", 0) if row.get("admitted_at") else elapsed
            row["timings"] = {
                **timings,
                "total_ms": elapsed,
                "queued_ms": queued,
                "run_ms": max(0, elapsed - queued - timings.get("prepare_ms", 0)),
            }
            row["duration_seconds"] = elapsed / 1000
        return row

    def reservation(self):
        holds = tuple(self.holds.values())
        return {key: sum(h.get(key, 0) for h in holds) for key in ("memory_bytes", "cpu_millicores", "processes")}

    def _guard(self, entity):
        self.pressure.check()
        if self.closing or self.cancels[entity].is_set():
            raise PythonFailure("task_cancelled", 409, "The task was stopped.")
        row = self._read(entity)
        decision = next((d for d in self.service.placements.list() if d["id"] == row["placement_id"]), None)
        if decision is None or decision["revoked_at"] is not None:
            raise PythonFailure("placement_consent_required", 403, "The runtime placement consent was revoked.")
        guard = self.guards.get(entity)
        if guard:
            guard()

    @staticmethod
    def _refs(value):
        if isinstance(value, str):
            return [value] if REF.fullmatch(value) or value.startswith("media:") and len(value) == 70 else []
        if isinstance(value, dict):
            return [r for v in value.values() for r in TaskModels._refs(v)]
        if isinstance(value, list):
            return [r for v in value for r in TaskModels._refs(v)]
        return []

    def run(
        self,
        value,
        *,
        scope=None,
        source="Studio",
        guard=None,
        limits=None,
        companion=None,
        qualification=None,
        chat_context=None,
        input_preparation=False,
        on_accepted=None,
    ):
        self.service.local_python._mutation()
        value = validate_request(value)
        operation = value.get("operation_id") or new_id()
        scope = scope or ("owner", self.service.store.owner_id)
        limits = deepcopy(limits or {})
        if input_preparation and (value["task"] != "vision.describe" or scope[0] != "agent"):
            raise PythonFailure(
                "task_scope_denied", 403, "Image preparation requires the originating vision Agent scope."
            )
        request_digest = digest(
            {
                "request": value,
                "scope": list(scope),
                "source": source,
                "limits": limits,
                "companion": companion,
                "chat_context": chat_context,
                **({"input_preparation": True} if input_preparation else {}),
            }
        )
        with self.lock, self.service.store.transaction() as conn:
            prior = conn.execute("SELECT body FROM task_model_runs WHERE operation_id=?", (operation,)).fetchone()
            if prior:
                saved = decode(prior[0])
                if saved["request_digest"] != request_digest:
                    raise PythonFailure(
                        "idempotency_conflict", 409, "This task operation has different input or options."
                    )
                return saved
        profile_id = value.get("profile", "auto")
        task = value["task"]
        catalog = self.owner.catalog()["profiles"]
        if profile_id == "auto":
            from .task_catalog import accepts_options

            eligible = [p for p in catalog if accepts_options(p, task, value.get("options", {}), value["input"])]
            memory = self.owner.hardware_view()["memory"]["total_bytes"]
            profile_id = recommendations(eligible, memory, ready_only=True).get(task)
            if profile_id is None and task == "tts.speak":
                from .task_speech import readable_text
                from .task_speech_text import text_languages

                if {"ru", "en"} <= text_languages(readable_text(value["input"]["text"])):
                    raise PythonFailure(
                        "task_language_unsupported",
                        422,
                        "This text mixes Russian and English. No compatible Ready voice can read both. Split it into Russian and English speech tasks, or explicitly set up a compatible voice. No words have been submitted.",
                    )
            if profile_id is None:
                raise PythonFailure(
                    "task_model_missing",
                    409,
                    "Set up a Ready model that supports these options, or change the language, voice or speech settings."
                    if task in {"asr.transcribe", "tts.speak"}
                    else "Set up a ready model for this task in Models.",
                )
        profile = self.owner.profile(profile_id)
        if task not in profile["tasks"]:
            raise PythonFailure("task_scope_denied", 403, "This profile does not implement the requested task.")
        if task == "text.embed":
            from .task_embedding import checked

            checked(value["input"]["texts"], limits)
        if task == "text.rerank":
            from .task_rerank import checked

            checked(value["input"], profile, limits)
        if task == "tts.speak":
            from .task_speech import fragments, readable_text
            from .task_speech_text import compatible, SpeechTextError

            try:
                compatible(profile, readable_text(value["input"]["text"]), value.get("options", {}))
            except SpeechTextError as error:
                raise PythonFailure(error.code, 422, error.public_message) from None
            prepared_speech = fragments(value["input"]["text"], profile=profile)
            if len(value["input"]["text"]) > limits.get("max_characters", 32768):
                raise PythonFailure("task_limit_exceeded", 429, "The text exceeds this task character allowance.")
            settings = profile["tasks"][task]
            voice = value.get("options", {}).get("voice", settings.get("default_voice"))
            if voice not in {v["id"] for v in settings.get("voices", [])}:
                raise PythonFailure("task_unsupported_input", 422, "Choose a voice listed for this speech profile.")
            if value.get("options", {}).get("language", "auto") not in ["auto", *profile.get("languages", [])]:
                raise PythonFailure(
                    "task_language_unsupported", 422, "Choose a language supported by this speech profile."
                )
        if (
            task == "asr.transcribe"
            and profile["engine"]["id"] == "sherpa-onnx"
            and value.get("options", {}).get("glossary")
        ):
            error = PythonFailure(
                "task_unsupported_input",
                422,
                "This speech profile does not support a glossary. Clear it or choose a Whisper profile.",
            )
            error.details = {"field": "options.glossary"}
            raise error
        if (
            task == "asr.transcribe"
            and profile["engine"]["id"] == "sherpa-onnx"
            and value.get("options", {}).get("vad") is False
        ):
            raise PythonFailure(
                "task_unsupported_input",
                422,
                "This profile requires pause-separated speech chunks. Choose Whisper to disable VAD.",
            )
        if task == "asr.transcribe" and value.get("options", {}).get("language", "auto") not in [
            "auto",
            *profile.get("languages", []),
        ]:
            raise PythonFailure(
                "task_language_unsupported",
                422,
                "Choose a language supported by this profile, or Detect automatically.",
            )
        if profile.get("requires_task_qualification") and qualification is None:
            selected = next(p for p in catalog if p["id"] == profile_id)
            check = selected.get("task_qualifications", {}).get(task)
            if not check or check.get("stale") or check.get("state") != "succeeded":
                raise PythonFailure(
                    "import_runtime_check_required",
                    409,
                    "This imported profile needs a real task check for the current placement and runtime. Open its model page and choose Measure "
                    + contracts()[task]["title"]
                    + ". No alternative model was selected.",
                )
        model = self.owner.model(profile_id)
        if model["state"] != "ready" or not model.get("hash_verified"):
            raise PythonFailure("task_model_not_ready", 409, "Verify and set up this model before running the task.")
        placement = self.service.placements.resolve(profile)
        if placement is None:
            raise PythonFailure("placement_consent_required", 403, "Choose and confirm where this runtime should run.")
        if model.get("placement", "host") != placement["placement"]:
            raise PythonFailure(
                "task_model_not_ready", 409, "Set up this model in the approved placement before running the task."
            )
        companion_pin = None
        if task == "asr.transcribe" and value.get("options", {}).get("diarize"):
            selected = (companion or {}).get("profile") or recommendations(
                catalog, self.owner.hardware_view()["memory"]["total_bytes"], ready_only=True
            ).get("audio.diarize")
            if selected is None:
                raise PythonFailure(
                    "task_model_missing", 409, "Set up a Ready speaker model before transcribing with speakers."
                )
            speaker = self.owner.profile(selected)
            decision = self.service.placements.resolve(speaker)
            if "audio.diarize" not in speaker["tasks"] or not decision:
                raise PythonFailure("task_scope_denied", 403, "Approve a ready speaker model and its placement first.")
            if self.owner.model(selected)["state"] != "ready" or not self.owner.model(selected).get("hash_verified"):
                raise PythonFailure(
                    "task_model_not_ready", 409, "Verify the pinned speaker model before transcribing with speakers."
                )
            companion_pin = {
                "profile": selected,
                "revision": speaker["revision"],
                "placement_id": decision["id"],
                "limits": deepcopy((companion or {}).get("limits", limits)),
            }
        refs = (
            [] if task in {"tts.speak", "image.generate", "text.rerank", "text.embed"} else self._refs(value["input"])
        )
        input_media = []
        pixels = 0
        for ref in refs:
            obj = self.service.media.resolve(ref, scope)
            validate_media_input(task, obj, value.get("options", {}), limits)
            input_media.append(self.service.media.metadata(ref, scope))
            if obj.get("width") and obj.get("height"):
                amount = obj["width"] * obj["height"]
                pixels += amount
                if task == "image.remove_background" and amount > profile["tasks"][task].get("max_pixels", 16777216):
                    raise PythonFailure(
                        "task_input_too_large", 413, "Choose an image within this profile’s pixel limit."
                    )
            if obj.get("duration_s") is not None and obj["duration_s"] > limits.get("max_audio_seconds", 7200):
                raise PythonFailure("task_limit_exceeded", 429, "The audio exceeds this task access limit.")
            if (
                obj.get("pages") is not None
                and obj["pages"] > limits.get("max_pages", 1000)
                and value.get("options", {}).get("pages", "all") == "all"
            ):
                raise PythonFailure("task_pages_exceeded", 429, "The document exceeds this task page limit.")
        if task in {"vision.describe", "image.remove_background"} and len(refs) > limits.get("max_images", 16):
            raise PythonFailure("task_limit_exceeded", 429, "The image count exceeds this task access limit.")
        if task.startswith("image.") and pixels > limits.get("max_pixels", 1_000_000_000):
            raise PythonFailure("task_limit_exceeded", 429, "The images exceed this task pixel allowance.")
        if task in {"image.generate", "image.edit", "image.upscale"}:
            from .task_images import settings

            value["options"] = settings(task, value, profile, input_media, limits)
        if guard:
            guard()
        entity = new_id()
        directory = self.root / entity
        os.close(safe_directory(directory))
        bound = deepcopy(value["input"])
        grants = {ref: self.service.media.grant(ref, scope, ("task", entity))["media_ref"] for ref in refs}

        def replace(v):
            if isinstance(v, str):
                return grants.get(v, v)
            if isinstance(v, dict):
                return {k: replace(c) for k, c in v.items()}
            if isinstance(v, list):
                return [replace(c) for c in v]
            return v

        bound = replace(bound)
        if chat_context and any(ref not in grants for ref in self._refs(chat_context)):
            raise PythonFailure("media_scope_denied", 403, "The chat context contains media outside this task input.")
        row = {
            "id": entity,
            "operation_id": operation,
            "request_digest": request_digest,
            "kind": "studio",
            "source": source,
            "name": contracts()[task]["title"],
            "task": task,
            "profile_id": profile_id,
            "profile_title": profile["title"],
            "profile_revision": profile["revision"],
            "model_license": deepcopy(
                profile.get("license_details")
                or {
                    "name": profile.get("license", "Not provided"),
                    "commercial": "conditional",
                    "url": profile.get("license_url"),
                }
            ),
            "engine": profile["engine"]["id"],
            "engine_version": profile["engine"]["min_release"],
            "placement": placement["placement"],
            "placement_id": placement["id"],
            "accelerator_preference": placement["accelerator"],
            "accelerator": "cpu",
            "input": bound,
            "options": value.get("options", {}),
            "state": "queued",
            "created_at": time.time(),
            "end_confirmed": False,
            "exit_confirmed": False,
            "dispatched": False,
            "result": None,
            "hold": {},
            "completed_units": 0,
            "total_units": None,
            "timings": {"queued_ms": 0, "prepare_ms": 0, "run_ms": 0},
            "usage": {},
            "error": None,
            "error_code": None,
        }
        row["input_scope"] = list(scope)
        row["input_media"] = [{**m, "media_ref": grants[m["media_ref"]]} for m in input_media]
        from .telemetry_generation import task_model_snapshot

        row["telemetry_requested_model"] = task_model_snapshot(profile)
        names = [m["filename"] for m in input_media if m.get("filename") and m["filename"] != "Source media"]
        if names:
            row["name"] += " · " + names[0][:160] + (" +" + str(len(names) - 1) if len(names) > 1 else "")
        row["chat_context"] = replace(deepcopy(chat_context))
        row["qualification_id"] = qualification
        if input_preparation:
            row.update(input_preparation=True, name="Prepare images for Agent")
        if task == "tts.speak":
            row.update(
                usage={"characters": len(value["input"]["text"])}, prepared_speech_text="\n".join(prepared_speech)
            )
        if task == "text.rerank":
            row["usage"] = {
                "characters": len(value["input"]["query"]) + sum(len(d) for d in value["input"]["documents"]),
                "documents": len(value["input"]["documents"]),
            }
        row["limits"] = limits
        row["companion"] = companion_pin
        with self.lock, self.service.store.transaction() as conn:
            prior = conn.execute("SELECT body FROM task_model_runs WHERE operation_id=?", (operation,)).fetchone()
            if prior:
                saved = decode(prior[0])
                if saved["request_digest"] != request_digest:
                    raise PythonFailure(
                        "idempotency_conflict", 409, "This task operation has different input or options."
                    )
                conn.execute("DELETE FROM media_refs WHERE scope_kind='task' AND scope_id=?", (entity,))
                return saved
            conn.execute("INSERT INTO task_model_runs VALUES(?,?,?)", (entity, operation, encode(row)))
            self.guards[entity] = guard
            self.cancels[entity] = Event()
            thread = Thread(target=self._run, args=(entity, guard), daemon=True, name="task-model-" + entity)
        started = False
        try:
            if on_accepted:
                on_accepted(deepcopy(row))
            try:
                with self.lock:
                    if self.closing:
                        raise RuntimeError("Task service is closing")
                    self.threads[entity] = thread
                    thread.start()
            except RuntimeError as error:
                raise PythonFailure(
                    "task_start_unavailable", 503, "The media task could not start. Your input is kept; try again."
                ) from error
            started = True
        finally:
            if not started:
                with self.lock:
                    self.threads.pop(entity, None)
                    self.guards.pop(entity, None)
                    self.cancels.pop(entity, None)
                    self._update(
                        entity,
                        state="failed",
                        error_code="task_start_unavailable",
                        error="The media task could not start.",
                        end_confirmed=True,
                        exit_confirmed=True,
                        finished_at=time.time(),
                    )
        return row

    def _admit(self, entity, demand):
        from .personal_admission import check

        deadline = time.monotonic() + 1800
        cancel = self.cancels[entity]
        while True:
            self._guard(entity)
            try:
                with self.service.local_python.lock, self.owner.lock, self.lock:
                    row = self._read(entity)
                    self.owner._qualification_wait(row["profile_id"], row.get("qualification_id"))
                    from .memory_admission import preflight

                    demand = {**demand, "profile_id": row["profile_id"]}
                    preflight(self.service, demand)
                    if not demand.get("resident_auxiliary"):
                        # The owner is the requester for a one-shot task, not
                        # the model being loaded. Its own idle resident is an
                        # eligible LRU victim, with the same pin/slot/END checks.
                        self.owner._make_room(
                            demand["memory_bytes"],
                            self.service.local_python.usage()["memory_bytes"],
                            self.service.host.policy()["limits"],
                            evict_self=True,
                        )
                    check(self.service, demand)
                    self.holds[entity] = demand
                    self._update(entity, hold=demand, state="running", queue_reason=None)
                    return
            except PythonFailure as error:
                if error.code != "resource_wait":
                    raise
                if time.monotonic() >= deadline:
                    raise PythonFailure(
                        "resource_wait_expired", 409, "The resource wait expired. Review Resources and run again."
                    ) from error
                self._update(entity, state="waiting_resources", queue_reason=error.public_message)
                cancel.wait(0.1)

    def _process(self, entity, command, *, output=None, environment=None, stdout_path=None):
        self._guard(entity)
        folder = self.root / entity / ("process-" + new_id())
        self._update(entity, process_directory=str(folder), process_identity=None, dispatched=True)
        process = OwnedProcess(
            folder,
            command,
            timeout=7200,
            environment=host_environment(environment),
            memory_bytes=self._read(entity).get("hold", {}).get("memory_bytes", 512 << 20),
            stdout_path=stdout_path,
        )
        with self.lock:
            self.processes[entity] = process
        self._update(entity, process_directory=str(folder), process_identity=process.identity, dispatched=True)
        while process.process.poll() is None:
            if self.cancels[entity].wait(0.05) or self.closing:
                break
            self._guard(entity)
            self._sample_memory(entity, process)
            self._checkpoint_pages(entity)
        ended = process.close(force=entity in self.force_stops)
        if not ended:
            raise PythonFailure(
                "task_end_unknown", 409, "Runtime END could not be confirmed. Resources remain reserved."
            )
        with self.lock:
            self.processes.pop(entity, None)
        self._guard(entity)
        status = process.status()
        if status.get("state") != "succeeded":
            error = status.get("error") or {}
            code = error.get("type") or "runtime_unavailable"
            message = (
                "The runtime process exited without a confirmed cause. Review Diagnostics and any partial result, check the selected model and input, then run again explicitly."
                if code == "ProcessExited"
                else error.get("message")
                or "The runtime could not complete this task. Check the input and model setup."
            )
            raise PythonFailure(code, 422, message)
        return status

    def _sample_memory(self, entity, process):
        if time.monotonic() - self.sampled.get(entity, 0) < 0.5:
            return
        self.sampled[entity] = time.monotonic()
        row = self._read(entity)
        value = process.status().get("memory_bytes", 0)
        label = "Owned runtime process tree RSS (sampled peak)"
        if row["placement"] == "docker":
            from spl.daemon.docker_source import Engine, DockerSourceError

            journal = row.get("docker_journal")
            try:
                record = json.loads(Path(journal).read_text()) if journal else {}
                if not record.get("cid"):
                    return
                # Memory needs one sample. Waiting for two CPU cycles would
                # block chunk publication and owner Stop on this same thread.
                stats = Engine(record["endpoint"], record["engine_id"]).call(
                    "GET", "/containers/" + record["cid"] + "/stats?stream=false&one-shot=true", missing=True
                )
                value = (stats or {}).get("memory_stats", {}).get("usage", 0)
                label = "Container cgroup memory usage (sampled peak)"
            except (OSError, ValueError, KeyError, DockerSourceError):
                return
        if type(value) is int and value > row.get("peak_memory_bytes", 0):
            self._update(entity, peak_memory_bytes=value, memory_measurement=label)

    def _checkpoint_pages(self, entity):
        row = self._read(entity)
        from .task_data import TASKS, checkpoint

        if row["task"] in TASKS:
            checkpoint(self, entity)
            return
        if row["placement"] != "docker":
            return
        if row["engine"] == "tesseract" and not row.get("page_previews"):
            outputs = self.root / entity / "outputs"
            preview = outputs / "ocr-previews.json"
            if preview.is_file() and preview.stat().st_size <= 1 << 20:
                pages = json.loads(preview.read_text()).get("pages")
                if not isinstance(pages, list) or not 1 <= len(pages) <= 1000:
                    raise ValueError("runtime_invalid_output")
                saved = []
                for page in pages:
                    relative = Path(page["path"]).relative_to("/outputs")
                    path = outputs / relative
                    if (
                        ".." in relative.parts
                        or type(page["index"]) is not int
                        or not 1 <= page["index"] <= 100000
                        or not path.is_file()
                        or path.stat().st_size > 16 << 20
                        or any(p.is_symlink() for p in (path, *path.parents[: len(relative.parts)]))
                    ):
                        raise ValueError("runtime_invalid_output")
                    saved.append(
                        {
                            "index": page["index"],
                            "media_ref": self.service.media.ingest_prepared(path, ("task", entity)),
                        }
                    )
                self._update(entity, page_previews=saved)
        if row["task"] == "asr.transcribe" and row["engine"] == "sherpa-onnx":
            path = self.root / entity / "outputs/speech-partial.json"
            if path.is_file() and path.stat().st_size <= 8 << 20:
                value = json.loads(path.read_text())
                chunks = value.get("native_chunks")
                total = value.get("total_units")
                if not isinstance(chunks, list) or type(total) is not int or not len(chunks) <= total <= 7200:
                    raise ValueError("runtime_invalid_output")
                if len(chunks) > row.get("completed_units", 0):
                    profile = self.owner.profile(row["profile_id"])
                    language = row["options"].get("language", "auto")
                    language = (
                        profile["languages"][0]
                        if language == "auto" and len(profile["languages"]) == 1
                        else "unknown"
                        if language == "auto"
                        else language
                    )
                    result = task_adapter(profile, row["task"]).chunked_result(chunks, value["duration_s"], language)
                    validate_output(row["task"], result)
                    self._update(entity, result=result, completed_units=len(chunks), total_units=total)
        progress = self.root / entity / "outputs/progress.json"
        if progress.is_file() and progress.stat().st_size <= 65536:
            value = json.loads(progress.read_text())
            usage = value.get("usage", {})
            tokens = usage.get("tokens", 0)
            if (
                type(tokens) is int
                and 0 <= tokens <= row.get("limits", {}).get("max_total_tokens", 1 << 30)
                and isinstance(value.get("phase"), str)
                and len(value["phase"]) < 200
            ):
                self._update(entity, usage=usage, phase=value["phase"], total_units=value.get("total_units"))
        if row["task"] != "ocr.document" or row.get("docker_prepare"):
            return
        path = self.root / entity / "outputs/result.json"
        if not path.is_file() or path.stat().st_size > 8 << 20:
            return
        value = json.loads(path.read_text())
        result = value.get("result", {})
        if len(result.get("pages", [])) <= row["completed_units"]:
            return
        validate_output("ocr.document", result)
        self._update(
            entity,
            result=result,
            completed_units=len(result["pages"]),
            phase="Read " + str(len(result["pages"])) + " pages",
        )

    def _prepare(self, entity, ref, operation, options):
        from .task_media_worker import MEDIA_ERRORS

        media = self.service.media
        directory = self.root / entity
        obj = media.resolve(ref, ("task", entity))
        source = directory / "inputs" / obj["sha256"]
        os.close(safe_directory(source.parent))
        with media.opened(ref, ("task", entity)) as (stream, _), source.open("wb") as out:
            shutil.copyfileobj(stream, out, 1 << 20)
        receipt = self.owner.cache / "task-media/ready.json"
        if not receipt.is_file():
            raise PythonFailure("runtime_unavailable", 409, "Set up the locked media worker before running this task.")
        environment = json.loads(receipt.read_text())
        python = environment["python"]
        target = directory / ("prepared-" + obj["sha256"])
        target.mkdir(exist_ok=True, mode=0o700)
        limits = self._read(entity).get("limits", {})
        job = {
            "operation": operation,
            "source": str(source),
            "media_type": obj["media_type"],
            "output_directory": str(target),
            "result_path": str(target / "result.json"),
            "options": options,
            "max_audio_seconds": limits.get("max_audio_seconds", 7200),
            "max_pages": limits.get("max_pages", 1000),
        }
        row = self._read(entity)
        profile = self.owner.profile(row["profile_id"])
        if operation == "audio" and row["task"] == "asr.transcribe":
            job["chunk_seconds"] = profile["tasks"][row["task"]].get("chunk_seconds")
        path = directory / "media-job.json"
        write_json(path, job)
        try:
            self._process(entity, [python, "-I", str(Path(__file__).with_name("task_media_worker.py")), str(path)])
        except PythonFailure as error:
            failure = target / "result.json"
            if (
                error.code not in {"task_end_unknown", "runtime_killed", "system_out_of_memory", "task_cancelled"}
                and failure.is_file()
                and failure.stat().st_size <= 2048
            ):
                value = json.loads(failure.read_text())
                code = value.get("error_code")
                if value.get("ok") is False and code in MEDIA_ERRORS:
                    total = value.get("page_count")
                    message = MEDIA_ERRORS[code]
                    if code == "task_pages_exceeded" and type(total) is int and 1 <= total <= 10000:
                        message = (
                            "Pages: this PDF has "
                            + str(total)
                            + (" page." if total == 1 else " pages.")
                            + " Choose an ascending range within 1–"
                            + str(total)
                            + "."
                        )
                        self._update(entity, document_pages=total)
                    raise PythonFailure(
                        "task_unsupported_input" if code == "task_audio_needs_pauses" else code, 422, message
                    ) from error
            raise
        result = json.loads((target / "result.json").read_text())
        if not result["ok"]:
            raise PythonFailure(result["error_code"], 422, "The media could not be prepared for this task.")
        if type(result["result"].get("document_pages")) is int:
            self._update(entity, document_pages=result["result"]["document_pages"])
        return result["result"]

    def _native(self, entity, row, profile, prepared):
        adapter = task_adapter(profile, row["task"])
        model = self.owner.model(row["profile_id"])
        directory = self.root / entity
        if row["engine"] == "sherpa-onnx" and row["task"] == "asr.transcribe":
            chunks = prepared.get("chunks", [{**prepared, "offset_s": 0}])
            segments = []
            texts = []
            language = row["options"].get("language", "auto")
            language = (
                profile["languages"][0]
                if language == "auto" and len(profile["languages"]) == 1
                else "unknown"
                if language == "auto"
                else language
            )
            self._update(entity, total_units=len(chunks))
            for i, chunk in enumerate(chunks):
                self._guard(entity)
                stdout = directory / ("asr-chunk-" + str(i) + ".json")
                command = adapter.command(
                    model["runtime_path"],
                    model["task_components"],
                    chunk["path"],
                    directory / "native-result",
                    row["options"],
                    row["accelerator"],
                    1,
                )
                self._process(entity, command, stdout_path=stdout)
                if not stdout.is_file() or stdout.stat().st_size > 8 << 20:
                    raise PythonFailure("runtime_invalid_output", 422, "The speech result exceeds its supported size.")
                value = adapter.result(stdout.read_text(), chunk["duration_s"], language)
                for segment in value["segments"]:
                    for part in [segment, *segment.get("words", [])]:
                        part.update(start=part["start"] + chunk["offset_s"], end=part["end"] + chunk["offset_s"])
                segments.extend(value["segments"])
                texts.append(value["text"])
                partial = {
                    "language": language,
                    "duration_s": prepared["duration_s"],
                    "text": " ".join(texts),
                    "segments": deepcopy(segments),
                }
                validate_output("asr.transcribe", partial)
                self._update(
                    entity,
                    result=partial,
                    completed_units=i + 1,
                    phase="Transcribing " + str(i + 1) + "/" + str(len(chunks)),
                )
            return {
                "language": language,
                "duration_s": prepared["duration_s"],
                "text": " ".join(texts),
                "segments": segments,
            }
        prefix = directory / "native-result"
        stdout = directory / "native-output.txt"
        command = adapter.command(
            model["runtime_path"],
            model["task_components"],
            prepared["path"],
            prefix,
            row["options"],
            row["accelerator"],
            1,
        )
        # Supervise the engine itself: its exact identity, parent-death signal
        # and unsolicited SIGKILL must not be hidden by a Python intermediary.
        self._process(
            entity,
            command,
            stdout_path=stdout,
            environment={"CUDA_VISIBLE_DEVICES": row["gpu_device_uuid"]} if row["accelerator"] == "cuda" else None,
        )
        if row["engine"] == "whisper.cpp":
            path = prefix.with_suffix(".json")
            if not path.is_file() or path.stat().st_size > 8 << 20:
                raise PythonFailure(
                    "runtime_invalid_output", 422, "The engine result is missing or exceeds its supported size."
                )
            return adapter.result(json.loads(path.read_text()), prepared["duration_s"])
        return adapter.result(stdout.read_text(), prepared["duration_s"])

    def _data_native(self, entity, row, profile):
        from .task_data import job, checkpoint

        directory = self.root / entity
        outputs = directory / "outputs"
        outputs.mkdir(exist_ok=True, mode=0o700)
        model = self.owner.model(row["profile_id"])
        images = []
        for i, ref in enumerate(self._refs(row["input"]) if row["task"] != "tts.speak" else []):
            path = directory / ("input-" + str(i))
            with self.service.media.opened(ref, ("task", entity)) as (stream, _), path.open("wb") as out:
                shutil.copyfileobj(stream, out, 1 << 20)
            images.append(str(path))
        value = job(row, profile, model["task_components"], images, model["runtime_path"], outputs)
        path = directory / "data-job.json"
        write_json(path, value)
        worker = model.get("media_worker", {})
        if not worker.get("python"):
            raise PythonFailure("runtime_unavailable", 409, "Set up the locked media worker for this profile.")
        self._update(
            entity,
            total_units=len(value.get("commands", value.get("fragments", images))),
            phase="Preparing speech" if row["task"] == "tts.speak" else "Preparing images",
        )
        try:
            self._process(
                entity, [worker["python"], "-I", str(Path(__file__).with_name("task_data_worker.py")), str(path)]
            )
        except PythonFailure as error:
            result_path = outputs / "result.json"
            if (
                error.code not in {"task_end_unknown", "task_cancelled", "system_out_of_memory", "runtime_killed"}
                and result_path.is_file()
                and result_path.stat().st_size <= 2048
            ):
                result = json.loads(result_path.read_text())
                if result.get("ok") is False and result.get("error_code") in {
                    "runtime_unavailable",
                    "runtime_invalid_output",
                    "runtime_provider_changed",
                    "runtime_model_incompatible",
                    "runtime_killed",
                    "task_input_too_large",
                    "task_unsupported_input",
                    "task_limit_exceeded",
                }:
                    from .task_speech_text import safe_diagnostic

                    diagnostic = safe_diagnostic(result.get("diagnostic"))
                    if diagnostic:
                        self._update(entity, diagnostic=diagnostic)
                    raise PythonFailure(
                        result["error_code"],
                        422,
                        "The selected runtime stopped. Review the saved diagnostic and any completed fragments, then explicitly run again after checking the input and model setup.",
                    ) from error
            raise
        return checkpoint(self, entity, final=True)

    def _settle_data_partial(self, entity):
        from .task_data import checkpoint

        try:
            if checkpoint(self, entity, final=True):
                self._update(entity, state="partial")
        except (PythonFailure, OSError, ValueError, KeyError):
            self._update(
                entity,
                state="failed",
                error_code="runtime_invalid_output",
                error="The generated partial output could not be validated. Check the input and model setup.",
            )

    def _docker(self, entity, row, profile, demand, *, prepare_only=False):
        from .task_docker import container_config
        from spl.daemon.docker_source import pin_engine, DockerSourceError

        try:
            engine = pin_engine()
        except (DockerSourceError, OSError) as error:
            raise PythonFailure(
                "docker_unavailable", 409, "Docker isn't running. Start Docker Desktop, then choose Check again."
            ) from error
        model = self.owner.model(row["profile_id"])
        worker = model.get("media_worker", {})
        if not worker.get("volume"):
            raise PythonFailure(
                "docker_unavailable", 409, "Set up the locked Docker media worker for this profile, then run again."
            )
        directory = self.root / entity
        inputs = directory / "inputs"
        outputs = directory / "outputs"
        scripts = directory / "worker"
        for folder in (inputs, outputs, scripts):
            folder.mkdir(exist_ok=True, mode=0o755)
        outputs.chmod(0o777)
        for name in (
            "task_relay.py",
            "task_container_worker.py",
            "task_media_worker.py",
            "task_data_worker.py",
            "task_onnx_worker.py",
            "task_image_worker.py",
            "task_tesseract_worker.py",
            "task_speech_text.py",
        ):
            path = scripts / name
            shutil.copyfile(Path(__file__).with_name(name), path)
            path.chmod(0o644)
        vosk = scripts / "task_vosk"
        vosk.mkdir(exist_ok=True)
        for name in ("__init__.py", "g2p.py", "synth.py"):
            path = vosk / name
            shutil.copyfile(Path(__file__).parent / "task_vosk" / name, path)
            path.chmod(0o644)
        media = []
        for i, ref in enumerate(self._refs(row["input"]) if row["task"] != "tts.speak" else []):
            target = inputs / str(i)
            with self.service.media.opened(ref, ("task", entity)) as (stream, info), target.open("wb") as out:
                shutil.copyfileobj(stream, out, 1 << 20)
            target.chmod(0o644)
            media.append({"path": "/inputs/" + str(i), "media_type": info["media_type"], "media_ref": ref})
        binary = Path(model["runtime_path"])
        engine_root = (
            scripts
            if row["engine"] == "onnxruntime"
            else binary.parent.parent
            if binary.parent.name == "bin"
            else binary.parent
        )
        # Host ancestors stay private; only the explicitly mounted artifact tree
        # is readable/executable by the non-root container user.
        for path in engine_root.rglob("*"):
            if not path.is_symlink():
                path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o111 else 0o644)
        for path in model["task_components"].values():
            Path(path).chmod(0o644)
        container_binary = "/opt/splime/engine/" + (
            "task_onnx_worker.py" if row["engine"] == "onnxruntime" else str(binary.relative_to(engine_root))
        )
        components = {k: "/models/" + k for k in model["task_components"]}
        spec = {
            "prepare_only": prepare_only,
            "task": row["task"],
            "engine": row["engine"],
            "binary": container_binary,
            "components": components,
            "inputs": media,
            "options": row["options"],
            "accelerator": row["accelerator"],
            "limits": row.get("limits", {}),
            "chat_context": row.get("chat_context"),
            "threads": row.get("threads", 1),
            "prompt": row["input"].get(
                "prompt", profile["tasks"].get("ocr.document", {}).get("prompt_template", "OCR:")
            ),
        }
        spec["chunk_seconds"] = profile["tasks"].get(row["task"], {}).get("chunk_seconds")
        from .task_data import TASKS, job as data_job, checkpoint

        if row["task"] in TASKS:
            spec["data_job"] = data_job(
                row, profile, components, [m["path"] for m in media], container_binary, "/outputs"
            )
        elif row["engine"] not in {"llama.cpp", "tesseract"}:
            spec["command"] = task_adapter(profile, row["task"]).command(
                container_binary, components, "{audio}", "/outputs/native-result", row["options"], row["accelerator"]
            )
        job = directory / "container-job.json"
        write_json(job, spec)
        job.chmod(0o644)
        config = container_config(
            engine_root=engine_root,
            inputs=inputs,
            outputs=outputs,
            components=model["task_components"],
            worker_root=scripts,
            job_path=job,
            media_volume=worker["volume"],
            memory_bytes=demand["docker_memory_bytes"],
            cpu_millicores=demand["cpu_millicores"],
            gpu=row.get("gpu_device_uuid") if row["accelerator"] == "cuda" and not prepare_only else None,
        )
        if not prepare_only and row["accelerator"] == "cuda" and model.get("runtime_libraries"):
            config["HostConfig"]["Mounts"].append(
                {"Type": "bind", "Source": model["runtime_libraries"], "Target": "/opt/splime/cuda", "ReadOnly": True}
            )
            config["Env"] = [v + ":/opt/splime/cuda" if v.startswith("LD_LIBRARY_PATH=") else v for v in config["Env"]]
        journal = directory / "docker-ownership.json"
        receipt = directory / "docker-receipt.json"
        bridge = directory / "docker-job.json"
        write_json(
            bridge,
            {
                "endpoint": engine.endpoint,
                "engine_id": engine.identity,
                "config": config,
                "journal": str(journal),
                "receipt": str(receipt),
                "task_id": entity,
            },
        )
        self._update(
            entity,
            docker_journal=str(journal),
            docker_prepare=prepare_only,
            phase="Preparing media in Docker" if prepare_only else "Running in Docker",
        )
        try:
            self._process(
                entity, [sys.executable, "-I", str(Path(__file__).with_name("task_docker_worker.py")), str(bridge)]
            )
        finally:
            self._checkpoint_pages(entity)
        if not receipt.is_file() or not json.loads(receipt.read_text()).get("end_confirmed"):
            raise PythonFailure(
                "task_end_unknown", 409, "Docker END could not be confirmed. Resources remain reserved."
            )
        done = json.loads(receipt.read_text())
        if done["returncode"] != 0:
            from .task_speech_text import safe_diagnostic

            error_path = outputs / "error.json"
            if error_path.is_file() and error_path.stat().st_size <= 2048:
                diagnostic = safe_diagnostic(json.loads(error_path.read_text()).get("diagnostic"))
                if diagnostic:
                    self._update(entity, diagnostic=diagnostic)
            code, message = docker_failure(outputs, journal, done)
            raise PythonFailure(code, 422, message)
        path = outputs / "result.json"
        if not path.is_file() or path.stat().st_size > 8 << 20:
            raise PythonFailure("runtime_invalid_output", 422, "The container result is missing or exceeds its bound.")
        value = json.loads(path.read_text())
        result = value["result"]
        peak = value.get("metrics", {}).get("memory_peak_bytes")
        if type(peak) is int and 0 < peak < 1 << 50 and peak > self._read(entity).get("peak_memory_bytes", 0):
            self._update(entity, peak_memory_bytes=peak, memory_measurement="Container kernel cgroup memory.peak")
        if prepare_only:
            document = outputs / "document.json"
            if document.is_file() and document.stat().st_size <= 128:
                total = json.loads(document.read_text()).get("page_count")
                if type(total) is int and 1 <= total <= 10000:
                    self._update(entity, document_pages=total)
            for page in result["pages"]:
                path = Path(page["path"])
                relative = path.relative_to("/outputs")
                local = outputs / relative
                if (
                    ".." in relative.parts
                    or not local.is_file()
                    or any(p.is_symlink() for p in (local, *local.parents[: len(relative.parts)]))
                    or local.stat().st_size > 16 << 20
                ):
                    raise PythonFailure(
                        "runtime_invalid_output",
                        422,
                        "The prepared image is outside the task output or exceeds its bound.",
                    )
                page["path"] = str(local)
            return result["pages"]
        if row["task"] in TASKS:
            return checkpoint(self, entity, final=True)
        if row["engine"] == "tesseract":
            return result
        if row["engine"] != "llama.cpp":
            self._update(entity, usage={"audio_seconds": result["duration_s"]})
            if result.get("native_chunks") is not None:
                language = row["options"].get("language", "auto")
                language = (
                    profile["languages"][0]
                    if language == "auto" and len(profile["languages"]) == 1
                    else "unknown"
                    if language == "auto"
                    else language
                )
                self._update(
                    entity, completed_units=len(result["native_chunks"]), total_units=len(result["native_chunks"])
                )
                return task_adapter(profile, row["task"]).chunked_result(
                    result["native_chunks"], result["duration_s"], language
                )
            return task_adapter(profile, row["task"]).result(result["native"], result["duration_s"])
        self._update(entity, usage=value.get("usage", self._read(entity).get("usage", {})))
        return result

    def _configuration(self, row):
        context = row.get("chat_context")
        if context:
            return deepcopy(context["configuration"])
        runtime = self.owner.runtime_for(row["profile_id"])
        if runtime.loaded and runtime.loaded["context_tokens"] <= 8192:
            return deepcopy(runtime.loaded["configuration"])
        return {
            "context_tokens": min(8192, self.owner.profile(row["profile_id"]).get("context_tokens") or 8192),
            "run_on": "auto",
            "gpu_layers": -1,
        }

    def _vision(self, entity, row, pages, prompt):
        used = self._read(entity).get("usage", {})
        allowance = row.get("limits", {}).get("max_total_tokens")
        configuration = self._configuration(row)

        def prepare(ai, value):
            content = [{"type": "text", "text": prompt}]
            for page in pages:
                path = Path(page["path"])
                if path.stat().st_size > 16 << 20:
                    raise PythonFailure(
                        "task_input_too_large", 413, "The prepared image exceeds the runtime input limit."
                    )
                content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()},
                    }
                )
            context = row.get("chat_context")
            if context:
                pictures = {page["media_ref"]: part for page, part in zip(pages, content[1:])}
                return [
                    {
                        "role": m["role"],
                        "content": [
                            {"type": "text", "text": m["content"]},
                            *[pictures[ref] for ref in m.get("images", [])],
                        ]
                        if m.get("images")
                        else m["content"],
                    }
                    for m in context["messages"]
                ]
            return [{"role": "user", "content": content}]

        value = {
            "profile_id": row["profile_id"],
            "session_id": "studio:" + entity,
            "messages": [{"role": "user", "content": prompt}],
            "tools": [],
            "max_tokens": row["options"].get("max_tokens", 2048),
            "cache": False,
            "thinking": "off",
        }
        if row["options"].get("schema"):
            value["schema"] = row["options"]["schema"]

        def accepted(generation):
            self.generations[entity] = generation["id"]
            self._update(entity, generation_id=generation["id"], dispatched=True)

        from .local_ai import count_prompt
        from .token_limits import capacity

        runtime = self.owner.runtime_for(row["profile_id"])
        while not runtime.request_lock.acquire(timeout=0.05):
            self._guard(entity)
        try:
            runtime.load(
                {"profile_id": row["profile_id"], "configuration": configuration},
                aborted=lambda: self.cancels[entity].is_set(),
                qualification=row.get("qualification_id"),
            )
            self._guard(entity)
            input_bound = count_prompt(runtime, {**value, "messages": prepare(runtime, value)})
            maximum, limit = capacity(
                input_bound,
                configuration["context_tokens"],
                value["max_tokens"],
                **(
                    {
                        (
                            "agent_remaining"
                            if row.get("limits", {}).get("_token_budget_kind") == "agent_budget"
                            else "function_remaining"
                        ): allowance - used.get("tokens", 0)
                    }
                    if allowance is not None
                    else {}
                ),
            )
            if row.get("input_scope", [None])[0] == "chat":
                limit.update(conversation_id=row["input_scope"][1], output_limit_owner="chat")
            if maximum < 1:
                self._update(entity, limit_reason=limit)
                error = PythonFailure(
                    "context_length_exceeded" if limit["kind"] == "context_limit" else "task_limit_exceeded",
                    429,
                    limit["message"],
                )
                error.limit_reason = limit
                raise error
            bound = input_bound + maximum
            value["max_tokens"] = maximum
            self._update(entity, usage={**used, "tokens": used.get("tokens", 0) + bound}, token_capacity=limit)
            accepted_request = False

            def accepted_counted(generation):
                nonlocal accepted_request
                accepted_request = True
                accepted(generation)

            try:
                with self.service.local_python.lock:
                    generation = self.owner.chat(
                        value,
                        request_label=row["name"],
                        on_accepted=accepted_counted,
                        configuration=configuration,
                        prepare_messages=prepare,
                        task_kind=row["task"],
                        qualification=row.get("qualification_id"),
                        guard=lambda: self._guard(entity),
                        options={
                            **(row.get("chat_context") or {}).get("sampling", {}),
                            "allow_length": True,
                            "check_context": True,
                        },
                    )
            finally:
                if not accepted_request:
                    self._update(entity, usage=used)
        finally:
            runtime.request_lock.release()
        generation = self._wait_generation(entity, row, generation, used)
        if generation.get("finish_reason") == "length":
            self._update(entity, limit_reason=limit)
        return {"object": generation["result"]} if row["options"].get("schema") else {"text": generation["text"]}

    def _wait_generation(self, entity, row, generation, used):
        self.generations[entity] = generation["id"]
        self._update(entity, dispatched=True)
        unknown_since = None
        while not generation.get("request_end_confirmed"):
            if self.cancels[entity].wait(0.05):
                self.owner.cancel(generation["id"])
                if entity in self.force_stops:
                    self.owner.force_stop(row["profile_id"], include_tasks=False)
            generation = self.owner.generation(generation["id"])
            if generation["state"] == "unknown":
                if unknown_since is None:
                    unknown_since = time.monotonic()
                if time.monotonic() - unknown_since >= 3:
                    break
            else:
                unknown_since = None
            waiting = bool(generation.get("queue_reason")) and generation["state"] in {"queued", "loading"}
            self._update(
                entity,
                state="waiting_resources" if waiting else "running",
                queue_reason=generation.get("queue_reason") if waiting else None,
            )
            if row["task"] == "vision.describe" and not row["options"].get("schema"):
                text = generation.get("text", "")
                if isinstance(text, str) and len(text) <= 32768 and text != self._read(entity).get("stream_text", ""):
                    self._update(entity, stream_text=text)
            worker = self.owner.runtime_for(row["profile_id"]).threads.get(generation["id"])
            if worker and not worker.is_alive():
                generation = self.owner.generation(generation["id"])
                if not generation.get("request_end_confirmed") and generation["state"] != "unknown":
                    break
        self.generations.pop(entity, None)
        if not generation.get("request_end_confirmed"):
            raise PythonFailure("task_end_unknown", 409, "Model request END could not be confirmed.")
        if generation.get("usage_confirmed"):
            self._update(
                entity,
                usage={
                    **self._read(entity)["usage"],
                    "tokens": used.get("tokens", 0) + generation["input_tokens"] + generation["output_tokens"],
                    "input_tokens": used.get("input_tokens", 0) + generation["input_tokens"],
                    "output_tokens": used.get("output_tokens", 0) + generation["output_tokens"],
                    "usage_confirmed": used.get("usage_confirmed", used.get("tokens", 0) == 0),
                },
            )
        elif generation.get("native_dispatch_started") is False:
            self._update(
                entity,
                usage={
                    **self._read(entity)["usage"],
                    "tokens": used.get("tokens", 0),
                    "usage_confirmed": used.get("usage_confirmed", used.get("tokens", 0) == 0),
                },
            )
        self._guard(entity)
        if generation.get("limit_reason"):
            from .token_limits import reason

            detail = generation["limit_reason"]
            if (
                detail["kind"] == "function_budget"
                and row.get("limits", {}).get("_token_budget_kind") == "agent_budget"
            ):
                detail = reason("agent_budget", **{k: v for k, v in detail.items() if k not in {"kind", "message"}})
            self._update(entity, limit_reason=detail)
        if generation.get("finish_reason") == "length" or generation.get("error_code") == "model_output_limit":
            self._update(entity, limit_reason=self._read(entity).get("token_capacity"))
        if generation["state"] != "succeeded":
            raise PythonFailure(
                generation.get("error_code") or "runtime_unavailable",
                422,
                generation.get("error") or "The selected model could not finish this task.",
            )
        measured = generation.get("memory_bytes", 0)
        if type(measured) is int and measured > self._read(entity).get("peak_memory_bytes", 0):
            self._update(
                entity,
                peak_memory_bytes=measured,
                memory_measurement="Container cgroup memory usage (sampled peak)"
                if row["placement"] == "docker"
                else "Owned runtime process tree RSS (sampled peak)",
            )
        return generation

    def _rerank(self, entity, row):
        used = self._read(entity).get("usage", {})
        allowance = row.get("limits", {}).get("max_total_tokens")
        bound = (
            allowance
            if allowance is not None
            else self._configuration(row)["context_tokens"] * len(row["input"]["documents"])
        )
        self._update(
            entity,
            total_units=len(row["input"]["documents"]),
            usage={**used, "tokens": bound},
            phase="Ranking documents",
        )

        def accepted(generation):
            self.generations[entity] = generation["id"]
            self._update(entity, generation_id=generation["id"], dispatched=True)

        with self.service.local_python.lock:
            generation = self.owner.rerank_async(
                {
                    "profile_id": row["profile_id"],
                    "query": row["input"]["query"],
                    "documents": row["input"]["documents"],
                    "session_id": "studio:" + entity,
                },
                request_label=row["name"],
                on_accepted=accepted,
                guard=lambda: self._guard(entity),
                qualification=row.get("qualification_id"),
                configuration=self._configuration(row),
                max_total_tokens=allowance,
            )
        generation = self._wait_generation(entity, row, generation, used)
        return generation["rerank_result"]

    def _embed(self, entity, row):
        from .task_embedding import checked

        used = self._read(entity).get("usage", {})
        allowance = row.get("limits", {}).get("max_total_tokens")
        bound = checked(row["input"]["texts"], row.get("limits"))
        if allowance is not None:
            bound = min(bound, allowance)
        self._update(
            entity,
            total_units=len(row["input"]["texts"]),
            usage={**used, "tokens": used.get("tokens", 0) + bound},
            phase="Creating embeddings",
        )

        def accepted(generation):
            self.generations[entity] = generation["id"]
            self._update(entity, generation_id=generation["id"], dispatched=True)

        accepted_request = False

        def counted(generation):
            nonlocal accepted_request
            accepted_request = True
            accepted(generation)

        try:
            with self.service.local_python.lock:
                generation = self.owner.embed_async(
                    {"profile_id": row["profile_id"], "texts": row["input"]["texts"]},
                    request_label=row["name"],
                    on_accepted=counted,
                    guard=lambda: self._guard(entity),
                    qualification=row.get("qualification_id"),
                    configuration=self._configuration(row),
                    max_total_tokens=allowance,
                    task_kind="text.embed",
                )
        finally:
            if not accepted_request:
                self._update(entity, usage=used)
        generation = self._wait_generation(entity, row, generation, used)
        return {"vectors": generation["vectors"]}

    def _run(self, entity, guard):
        started = time.monotonic()
        before = None
        ended = True
        row = self._read(entity)
        result = None
        prepare_ms = 0
        try:
            profile = self.owner.profile(row["profile_id"])
            model = self.owner.model(row["profile_id"])
            if row["placement"] == "docker" and not self.service.placements.docker().get("available"):
                raise PythonFailure(
                    "docker_unavailable",
                    409,
                    "Start Docker Desktop, then check again. Your input is kept. Choosing On this computer requires a separate runtime decision.",
                )
            adapter = task_adapter(profile, row["task"])
            from .gpu import selected_gpu

            limits = self.service.host.policy()["limits"]
            gpu = selected_gpu(self.owner.hardware_view(), limits.get("gpu_device", -1)) or {}
            accelerator = (
                "metal"
                if row["placement"] == "host"
                and row["engine"] in {"llama.cpp", "whisper.cpp", "stable-diffusion.cpp"}
                and gpu.get("available")
                and gpu.get("backend") == "Metal"
                and limits["gpu_use"] != "off"
                else "cuda"
                if model.get("runtime_backend") == "CUDA"
                and gpu.get("vendor") == "NVIDIA"
                and gpu.get("driver", {}).get("loaded")
                and limits["gpu_use"] != "off"
                else "cpu"
            )
            if row.get("accelerator_preference") == "cpu":
                accelerator = "cpu"
            if (
                limits["gpu_use"] == "on"
                and accelerator == "cpu"
                and row["engine"] in {"llama.cpp", "whisper.cpp", "stable-diffusion.cpp"}
            ):
                raise PythonFailure(
                    "gpu_unavailable",
                    409,
                    model.get("accelerator_reason")
                    or "The requested GPU software is not ready. Repair the runtime, rescan hardware and set up this profile again.",
                )
            if row.get("accelerator_preference") in {"metal", "cuda"} and accelerator != row["accelerator_preference"]:
                raise PythonFailure(
                    "gpu_unavailable",
                    409,
                    model.get("accelerator_reason")
                    or "The requested accelerator is unavailable. Repair its runtime, rescan hardware and set up this profile again.",
                )
            threads = (
                min(4, self.service.host.policy()["limits"].get("model_cpu_threads", 1))
                if row["engine"] == "llama.cpp" and row["placement"] == "docker"
                else 1
            )
            runtime_digest = model.get("runtime_sha256")
            if not isinstance(runtime_digest, str) or not re.fullmatch("[0-9a-f]{64}", runtime_digest):
                runtime_digest = None
            self._update(
                entity,
                accelerator=accelerator,
                threads=threads,
                telemetry_actual_model={
                    **row.get("telemetry_requested_model", {}),
                    "backend": accelerator,
                    "runtime_build": runtime_digest,
                },
                gpu_device_uuid=gpu.get("cuda_uuid") if accelerator == "cuda" else None,
            )
            if row["engine"] == "llama.cpp" and not row.get("input_preparation"):
                from .chat_settings import runtime_plan
                from .memory_admission import preflight

                # Refuse an impossible model before any PDF/image decoding.
                plan = runtime_plan(self.service, row["profile_id"], self._configuration(row))
                preflight(self.service, plan["memory_demand"])
            demand = (
                {"memory_bytes": 640 << 20, "cpu_millicores": 1000, "processes": 2, "resident_auxiliary": True}
                if row["engine"] == "llama.cpp"
                else adapter.estimate(profile, row["options"], row["placement"], accelerator).admission()
            )
            if row["task"] in {"text.rerank", "text.embed"}:
                # This task only coordinates the resident model: it launches
                # no media/parser process. The model owner reserves all native
                # CPU/processes; charging a second worker would deadlock a
                # Function that already owns its own execution allowance.
                demand = {"memory_bytes": 128 << 20, "cpu_millicores": 0, "processes": 0, "resident_auxiliary": True}
            if row["task"] in {"tts.speak", "image.remove_background", "image.generate", "image.edit", "image.upscale"}:
                from .task_data import disk_reservation

                demand["disk_bytes"] = max(demand.get("disk_bytes", 0), disk_reservation(row, profile))
            demand["disk_bytes"] = demand.get("disk_bytes", 0) + sum(
                m.get("bytes", 0) for m in row.get("input_media", [])
            )
            if (
                row["placement"] == "docker"
                and row["engine"] == "llama.cpp"
                and row["task"] not in {"text.rerank", "text.embed"}
            ):
                demand.update(docker_memory_bytes=512 << 20, memory_bytes=640 << 20, cpu_millicores=1000, processes=4)
            elif row["placement"] == "docker" and row["engine"] != "llama.cpp":
                demand.update(
                    docker_memory_bytes=demand["memory_bytes"],
                    memory_bytes=demand["memory_bytes"] + (128 << 20),
                    cpu_millicores=threads * 1000,
                    processes=5,
                )
                demand["memory_terms"] = {
                    **demand["memory_terms"],
                    "workspace_bytes": demand["memory_terms"]["workspace_bytes"] + (128 << 20),
                }
            self._admit(entity, demand)
            self._update(
                entity,
                timings={**row["timings"], "queued_ms": (time.monotonic() - started) * 1000},
                phase="Preparing media",
                admitted_at=time.time(),
            )
            if guard:
                guard()
            row = self._read(entity)
            before = time.monotonic()
            if row["placement"] == "docker" and row["engine"] != "llama.cpp":
                result = self._docker(entity, row, profile, demand)
            elif row["task"] in {
                "tts.speak",
                "image.remove_background",
                "image.generate",
                "image.edit",
                "image.upscale",
            }:
                result = self._data_native(entity, row, profile)
            elif row["task"] == "text.rerank":
                result = self._rerank(entity, row)
            elif row["task"] == "text.embed":
                result = self._embed(entity, row)
            elif row["task"] in {"asr.transcribe", "audio.diarize"}:
                prepare_started = time.monotonic()
                prepared = self._prepare(entity, row["input"]["audio"], "audio", row["options"])
                prepare_ms = (time.monotonic() - prepare_started) * 1000
                self._update(
                    entity,
                    usage={"audio_seconds": prepared["duration_s"]},
                    phase="Transcribing" if row["task"] == "asr.transcribe" else "Finding speakers",
                )
                result = self._native(entity, row, profile, prepared)
            elif row["task"] in {"ocr.document", "vision.describe"}:
                prepare_started = time.monotonic()
                if row["placement"] == "docker":
                    pages = self._docker(entity, row, profile, demand, prepare_only=True)
                else:
                    refs = [row["input"]["document"]] if row["task"] == "ocr.document" else row["input"]["images"]
                    pages = []
                    for ref in refs:
                        prepared = self._prepare(entity, ref, "images", row["options"])["pages"]
                        for page in prepared:
                            page["media_ref"] = ref
                        pages += prepared
                prepare_ms = (time.monotonic() - prepare_started) * 1000
                with self.service.local_python.lock, self.lock:
                    demand = {
                        "memory_bytes": 128 << 20,
                        "cpu_millicores": 1000,
                        "processes": 2,
                        "resident_auxiliary": True,
                    }
                    self.holds[entity] = demand
                    self._update(entity, hold=demand)
                self._update(
                    entity,
                    total_units=len(pages),
                    usage={"pages": len(pages)} if row["task"] == "ocr.document" else {"images": len(pages)},
                    phase="Reading text" if row["task"] == "ocr.document" else "Describing image",
                )
                if row["task"] == "ocr.document":
                    self._update(
                        entity,
                        page_previews=[
                            {
                                "index": page["index"],
                                "media_ref": self.service.media.ingest_prepared(page["path"], ("task", entity)),
                            }
                            for page in pages
                        ],
                    )
                if row.get("input_preparation"):
                    prepared_media = [
                        self.service.media.ingest_prepared(page["path"], ("task", entity)) for page in pages
                    ]
                    self._update(entity, prepared_media=prepared_media, phase="Model input prepared · no inference")
                    result = None
                elif row["task"] == "vision.describe":
                    result = self._vision(entity, row, pages, row["input"]["prompt"])
                else:
                    completed = []
                    for i, page in enumerate(pages):
                        self._guard(entity)
                        answer = self._vision(entity, row, [page], profile["tasks"]["ocr.document"]["prompt_template"])
                        from .task_adapters import ocr_page

                        completed.append(
                            ocr_page(page["index"], answer["text"], row["options"].get("output", "markdown"))
                        )
                        result = {"pages": completed, "text": "\n\n".join(p["text"] for p in completed)}
                        self._update(
                            entity,
                            result=result,
                            completed_units=i + 1,
                            phase="Page " + str(i + 1) + "/" + str(len(pages)),
                        )
            else:
                raise PythonFailure("runtime_unavailable", 409, "This task engine is not available in this build.")
            if row.get("companion"):
                pin = row["companion"]
                speaker = self.owner.profile(pin["profile"])
                if (
                    speaker["revision"] != pin["revision"]
                    or (self.service.placements.resolve(speaker) or {}).get("id") != pin["placement_id"]
                ):
                    raise PythonFailure("task_scope_denied", 403, "The pinned speaker model or placement changed.")
                # The one-shot ASR engine has positively ended before releasing
                # its admission. The subordinate speaker task owns its own hold.
                with self.lock:
                    self.holds.pop(entity, None)
                self._update(entity, phase="Finding speakers", hold={})
                child = self.run(
                    {
                        "task": "audio.diarize",
                        "profile": pin["profile"],
                        "input": row["input"],
                        "options": {"speakers": row["options"].get("speakers")},
                        "operation_id": new_id(),
                    },
                    scope=("task", entity),
                    source=row["source"],
                    guard=lambda: self._guard(entity),
                    limits=pin["limits"],
                )
                self._update(entity, companion_task_id=child["id"])
                while not child.get("end_confirmed") and child["state"] != "unknown":
                    if self.cancels[entity].wait(0.05):
                        self.cancel(child["id"], force=entity in self.force_stops)
                    child = self.status(child["id"])
                if not child.get("end_confirmed"):
                    raise PythonFailure("task_end_unknown", 409, "Speaker runtime END could not be confirmed.")
                self._guard(entity)
                if child["state"] != "succeeded":
                    raise PythonFailure(
                        child.get("error_code") or "runtime_unavailable", 422, "The speaker task could not finish."
                    )
                result = align_speakers(result, child["result"])
            if not row.get("input_preparation"):
                validate_output(row["task"], result)
            current = self._read(entity)
            self._update(
                entity,
                state="succeeded",
                phase="Model input prepared · no inference" if row.get("input_preparation") else "Completed",
                queue_reason=None,
                result=result,
                completed_units=current.get("total_units") or 1,
                total_units=current.get("total_units") or 1,
                finished_at=time.time(),
            )
        except (PythonFailure, ModelError, OSError, ValueError, KeyError) as error:
            code = getattr(error, "code", "runtime_unavailable")
            ended = code != "task_end_unknown"
            current = self._read(entity)
            partial = current.get("result") and row["task"] in {
                "ocr.document",
                "asr.transcribe",
                "tts.speak",
                "image.remove_background",
                "image.generate",
                "image.edit",
                "image.upscale",
            }
            message = getattr(error, "public_message", "The task could not finish. Check the input and model setup.")
            if code == "system_out_of_memory" and row["task"] == "image.remove_background":
                message = "The background-removal runtime exhausted its memory reservation. Open the model measurements and choose a profile that fits this placement. Your input is kept."
            self._update(
                entity,
                state="partial"
                if partial
                else "cancelled"
                if code == "task_cancelled"
                else "unknown"
                if not ended
                else "waiting_docker"
                if code == "docker_unavailable"
                else "failed",
                error_code=code,
                error=message,
                finished_at=time.time(),
            )
        finally:
            process = self.processes.get(entity)
            if process:
                ended = process.close(force=entity in self.force_stops) and ended
                if ended:
                    self.processes.pop(entity, None)
            journal = self._read(entity).get("docker_journal")
            if journal:
                ended = (
                    ended
                    and Path(journal).is_file()
                    and json.loads(Path(journal).read_text()).get("end_confirmed", False)
                )
            if (
                ended
                and row["task"]
                in {"tts.speak", "image.remove_background", "image.generate", "image.edit", "image.upscale"}
                and not self._read(entity).get("result")
            ):
                self._settle_data_partial(entity)
            scratch_bytes = None
            if ended:
                from .task_scratch import inventory

                try:
                    scratch = inventory(self.root / entity)
                    scratch_bytes = scratch["bytes"] if scratch else 0
                except (OSError, ValueError):
                    pass  # Storage inspection cannot change a proven runtime END.
            with self.lock:
                if ended:
                    self.holds.pop(entity, None)
                    self.force_stops.discard(entity)
                current = self._read(entity)
                elapsed = (time.monotonic() - started) * 1000
                timings = current.get("timings", {})
                queued_ms = timings.get("queued_ms", 0) if before is not None else elapsed
                self._update(
                    entity,
                    end_confirmed=ended,
                    exit_confirmed=ended,
                    scratch_bytes=scratch_bytes,
                    state=current["state"] if ended else "unknown",
                    timings={
                        **timings,
                        "queued_ms": queued_ms,
                        "prepare_ms": prepare_ms,
                        "run_ms": max(0, elapsed - queued_ms - prepare_ms),
                        "total_ms": elapsed,
                    },
                )
                if not ended:
                    self.wakeup.set()
                self.guards.pop(entity, None)

    def speaker_labels(self, entity, labels):
        if (
            not isinstance(labels, dict)
            or not labels
            or len(labels) > 64
            or any(
                not isinstance(k, str) or not isinstance(v, str) or not 1 <= len(v) <= 80 or any(ord(c) < 32 for c in v)
                for k, v in labels.items()
            )
        ):
            raise PythonFailure("invalid_schema", 422, "Provide speaker IDs and labels of 1–80 characters.")
        with self.lock:
            row = self._read(entity)
            if not row.get("end_confirmed") or not row.get("result"):
                raise PythonFailure("task_busy", 409, "Wait for the task result before renaming speakers.")
            result = deepcopy(row["result"])
            known = {s["id"] for s in result.get("speakers", [])}
            if set(labels) - known:
                raise PythonFailure("invalid_schema", 422, "Rename only speakers present in this result.")
            for speaker in result["speakers"]:
                if speaker["id"] in labels:
                    speaker["label"] = labels[speaker["id"]]
            return self._update(entity, result=result)

    def pin(self, entity, pinned):
        if type(pinned) is not bool:
            raise PythonFailure("invalid_schema", 422, "Choose whether to pin this result.")
        row = self._read(entity)
        inputs = row["input_media"] if "input_media" in row else row["input"]
        for ref in self._refs([inputs, row.get("page_previews", []), row.get("output_media", [])]):
            self.service.media.pin(ref, ("task", entity), pinned)
        return self._update(entity, pinned=pinned)

    def continue_input(self, entity, task, index=0, *, accept_scoped_settings=False):
        """An explicit owner action grants the saved input into a new draft."""
        self.service.local_python._mutation()
        row = self._read(entity)
        owner = ("owner", self.service.store.owner_id)
        scope = tuple(row.get("input_scope", owner if row.get("source") == "Studio" else ()))
        if scope != owner:
            # Text-only generation settings can be explicitly accepted by the
            # authenticated owner. No input/output media grant is implied.
            allowed = False
            if (
                accept_scoped_settings is True
                and row["task"] == task == "image.generate"
                and len(scope) == 2
                and scope[0] == "function"
                and not self._refs(row["input"])
            ):
                with self.service.store.transaction() as conn:
                    saved = conn.execute("SELECT body FROM python_tasks WHERE id=?", (scope[1],)).fetchone()
                if saved:
                    function = decode(saved[0])
                    allowed = any(call.get("task_model_id") == entity for call in function.get("model_calls", []))
            if not allowed:
                raise PythonFailure(
                    "media_scope_denied",
                    403,
                    "These inputs belong to a Function or API connection. Download the permitted result and explicitly upload it, or use the original authorized workflow. No input was copied.",
                )
        if not row.get("end_confirmed"):
            raise PythonFailure("task_busy", 409, "Wait for runtime END before continuing.")
        if row["task"] == task and task in {
            "asr.transcribe",
            "audio.diarize",
            "ocr.document",
            "vision.describe",
            "tts.speak",
            "image.generate",
            "text.rerank",
        }:
            media = []
            mapping = {}
            refs = (
                [] if task in {"tts.speak", "image.generate", "text.rerank", "text.embed"} else self._refs(row["input"])
            )
            for ref in dict.fromkeys(refs):
                saved = next(
                    (m for m in row.get("input_media", []) if m["media_ref"] == ref),
                    self.service.media.metadata(ref, ("task", entity)),
                )
                grant = self.service.media.grant(ref, ("task", entity), owner)
                mapping[ref] = grant["media_ref"]
                media.append({**saved, "media_ref": grant["media_ref"]})
                if (
                    row["task"] == "ocr.document"
                    and row.get("document_pages")
                    and saved.get("media_type") == "application/pdf"
                ):
                    media[-1].update(pages=row["document_pages"], page_count_verified=True)

            def rebind(value):
                if isinstance(value, str):
                    return mapping.get(value, value)
                if isinstance(value, list):
                    return [rebind(v) for v in value]
                if isinstance(value, dict):
                    return {k: rebind(v) for k, v in value.items()}
                return value

            options = deepcopy(row["options"])
            if task == "ocr.document":
                options["ocrOutput"] = options.pop("output", "markdown")
            if isinstance(options.get("glossary"), list):
                options["glossary"] = "\n".join(options["glossary"])
            if isinstance(options.get("schema"), dict):
                options["schema"] = json.dumps(options["schema"], ensure_ascii=False, indent=2)
            return {
                "task": task,
                "input": rebind(row["input"]),
                "media": media,
                "options": options,
                "profile": row["profile_id"],
                "source_task_id": entity,
            }
        if not row.get("result"):
            raise PythonFailure("task_busy", 409, "Wait for a saved result before continuing.")
        if row["task"] == "vision.describe" and task == "chat":
            media = []
            for ref in row["input"]["images"]:
                obj = self.service.media.resolve(ref, ("task", entity))
                validate_media_input("vision.describe", obj, {}, {})
                saved = next(
                    (m for m in row.get("input_media", []) if m["media_ref"] == ref),
                    self.service.media.metadata(ref, ("task", entity)),
                )
                grant = self.service.media.grant(ref, ("task", entity), owner)
                media.append({**saved, "media_ref": grant["media_ref"]})
            text = row["result"].get("text") or json.dumps(row["result"].get("object", {}), ensure_ascii=False)
            return {
                "task": "chat",
                "text": "Source: Describe image task " + entity + "\n\n" + text,
                "media": media,
                "source_task_id": entity,
            }
        if row["task"] == task == "tts.speak":
            return {
                "task": task,
                "input": deepcopy(row["input"]),
                "media": [],
                "options": deepcopy(row["options"]),
                "profile": row["profile_id"],
                "source_task_id": entity,
            }
        if row["task"] == task == "image.generate":
            return {
                "task": task,
                "input": deepcopy(row["input"]),
                "media": [],
                "options": deepcopy(row["options"]),
                "profile": row["profile_id"],
                "source_task_id": entity,
            }
        if row["task"].startswith("image.") and task in {
            "image.edit",
            "image.upscale",
            "image.remove_background",
            "vision.describe",
        }:
            result = row["result"]
            items = result.get("images", [result.get("image", result)])
            if type(index) is not int or not 0 <= index < len(items):
                raise PythonFailure("task_unsupported_input", 422, "Choose an image from this saved result.")
            item = items[index]
            ref = item.get("media") or item.get("image", {}).get("media")
            if not ref:
                raise PythonFailure(
                    "task_unsupported_input", 422, "Choose a generated image or cutout, rather than a mask-only result."
                )
            obj = self.service.media.resolve(ref, ("task", entity))
            validate_media_input(task, obj, {}, {})
            saved = self.service.media.metadata(ref, ("task", entity))
            granted = self.service.media.grant(ref, ("task", entity), owner)
            ref = granted["media_ref"]
            input = (
                {"images": [ref], "prompt": "Describe this image."}
                if task == "vision.describe"
                else {"image": ref, "prompt": ""}
                if task == "image.edit"
                else {"image": ref}
            )
            return {"task": task, "input": input, "media": [{**saved, "media_ref": ref}], "source_task_id": entity}
        if row["task"] not in {"asr.transcribe", "audio.diarize"} or task not in {"asr.transcribe", "audio.diarize"}:
            raise PythonFailure("task_unsupported_input", 422, "Choose a task compatible with this saved input.")
        ref = row["input"]["audio"]
        obj = self.service.media.resolve(ref, ("task", entity))
        validate_media_input(task, obj, {}, {})
        saved = next(
            (m for m in row.get("input_media", []) if m["media_ref"] == ref),
            self.service.media.metadata(ref, ("task", entity)),
        )
        granted = self.service.media.grant(ref, ("task", entity), owner)
        return {
            "task": task,
            "input": {"audio": granted["media_ref"]},
            "media": [{**saved, "media_ref": granted["media_ref"]}],
            "source_task_id": entity,
        }

    def cancel(self, entity, *, force=False):
        with self.lock:
            row = self._read(entity)
            if row.get("end_confirmed"):
                return row
            if force:
                self.force_stops.add(entity)
            cancel = self.cancels.get(entity)
            if cancel:
                cancel.set()
            thread = self.threads.get(entity)
            process = self.processes.get(entity)
            alive = bool(thread and thread.is_alive())
            if alive:
                self._update(entity, state="cancelling", phase="Stopping · waiting for runtime END")
        # A live worker can still publish a process handle after this snapshot.
        # It observes the persistent force flag and owns its final END write.
        if alive:
            if force and process:
                process.close(force=True)
            generation = self.generations.get(entity) or row.get("generation_id")
            if generation:
                self.owner.cancel(generation)
                if force:
                    self.owner.force_stop(row["profile_id"], include_tasks=False)
            if force and row.get("docker_journal"):
                from .task_docker import cleanup, DockerSourceError

                try:
                    cleanup(row["docker_journal"])
                except (OSError, ValueError, DockerSourceError):
                    pass  # No END is asserted here.
            if row.get("companion_task_id"):
                self.cancel(row["companion_task_id"], force=force)
            return self._read(entity)
        proven = row.get("dispatched") is False
        if process is None and row.get("process_directory"):
            process = RecoveredProcess(row["process_directory"], row["process_identity"])
        if process:
            proven = process.close(force=force)
        if row.get("docker_journal"):
            from .task_docker import cleanup, DockerSourceError

            try:
                proven = cleanup(row["docker_journal"]) and proven
            except (OSError, ValueError, DockerSourceError):
                proven = False
        if row.get("generation_id"):
            if force:
                self.owner.force_stop(row["profile_id"], include_tasks=False)
            self.owner.cancel(row["generation_id"])
            generation = self.owner.generation(row["generation_id"])
            proven = bool(generation.get("request_end_confirmed")) and (proven or not row.get("process_directory"))
            if generation.get("error_code") == "system_out_of_memory":
                row.update(error_code=generation["error_code"], error=generation["error"])
        if row.get("companion_task_id"):
            proven = self.cancel(row["companion_task_id"], force=force).get("end_confirmed", False) and proven
        if proven:
            self.holds.pop(entity, None)
            self.processes.pop(entity, None)
            self.force_stops.discard(entity)
            if row["task"] in {
                "tts.speak",
                "image.remove_background",
                "image.generate",
                "image.edit",
                "image.upscale",
            } and not row.get("result"):
                self._settle_data_partial(entity)
                row = self._read(entity)
        known_error = row.get("error_code") not in {None, "task_end_unknown"}
        return self._update(
            entity,
            state=(
                "partial"
                if row["task"]
                in {
                    "ocr.document",
                    "asr.transcribe",
                    "tts.speak",
                    "image.remove_background",
                    "image.generate",
                    "image.edit",
                    "image.upscale",
                }
                and row.get("result")
                else "cancelled"
                if row.get("error_code") == "task_cancelled"
                else "failed"
                if known_error
                else "interrupted"
            )
            if proven
            else "unknown",
            end_confirmed=proven,
            exit_confirmed=proven,
            error_code=row.get("error_code") if proven and known_error else None if proven else "task_end_unknown",
            error=row.get("error")
            if known_error
            else "The task was interrupted. It was not replayed."
            if proven
            else "Runtime END could not be confirmed. Resources remain reserved.",
        )

    def revoke_placement(self, placement):
        with self.service.store.transaction() as conn:
            entities = [
                r[0]
                for r in conn.execute(
                    "SELECT id FROM task_model_runs WHERE json_extract(body,'$.placement_id')=? AND json_extract(body,'$.end_confirmed')=0",
                    (placement,),
                )
            ]
        for entity in entities:
            self.cancel(entity)

    def close(self):
        from .shutdown86 import remaining

        deadline = time.monotonic() + remaining(24)
        with self.lock:
            self.closing = True
            cancels = tuple(self.cancels.values())
            threads = tuple(self.threads.values())
        self.wakeup.set()
        self.recheck.join(max(0, min(5, deadline - time.monotonic())))
        for cancel in cancels:
            cancel.set()
        for thread in threads:
            thread.join(max(0, min(remaining(24), deadline - time.monotonic())))
        if any(t.is_alive() for t in self.threads.values()) or self.holds:
            raise RuntimeError("Task-model END is unproven; resources remain reserved.")
