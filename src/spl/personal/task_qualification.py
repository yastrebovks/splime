"""Deterministic task probes using the common task lifecycle and scoped media."""

from importlib.resources import files
from functools import lru_cache
import hashlib
import json
import re
import time
from .local_python.service import PythonFailure
from .validation import new_id

SUPPORTED = {
    "asr.transcribe",
    "audio.diarize",
    "ocr.document",
    "vision.describe",
    "tts.speak",
    "image.remove_background",
    "image.generate",
    "image.edit",
    "image.upscale",
    "text.rerank",
}


def distance(left, right):
    row = list(range(len(right) + 1))
    for i, a in enumerate(left, 1):
        following = [i]
        for j, b in enumerate(right, 1):
            following.append(min(following[-1] + 1, row[j] + 1, row[j - 1] + (a != b)))
        row = following
    return row[-1]


def words(text):
    return re.findall(r"[^\W_]+", text.casefold().replace("ё", "е"))


def run(manager, entity):
    root = manager.owner
    service = root.service
    job = manager.jobs[entity]
    profile = job["profile_id"]
    kind = job["task"]
    current = None
    ended = True
    failure = None
    measurements = []
    try:
        deadline = time.monotonic() + 1800
        while True:
            if manager.cancels[entity].is_set() or manager.closing:
                return
            with root.lock, root.pin_lock:
                occupied = any(
                    p["profile_id"] == profile or profile in p.get("task_profiles", []) for p in root.pins.values()
                )
                active = any(
                    t["profile_id"] == profile and not t.get("end_confirmed") for t in service.task_models.list()
                )
                if not occupied and not active and profile not in manager.active:
                    manager.active[profile] = entity
                    manager._update(
                        entity, lease_acquired=True, phase="leased_no_effect", state="checking", queue_reason=None
                    )
                    break
            if time.monotonic() > deadline:
                raise PythonFailure("resource_wait_expired", 409, "The qualification wait expired.")
            manager.cancels[entity].wait(0.1)
        identity, data = manager.identity(profile, task=kind)
        manager._update(
            entity,
            identity_digest=identity,
            hardware_fingerprint=manager_digest(data["hardware"]),
            configuration=data["configuration"],
            runtime=data["runtime"],
            model_identity=data["model"],
        )
        fixtures = files("spl.personal").joinpath("task_fixtures")
        if kind == "asr.transcribe":
            probes = [
                ("kokoro-en-0.wav", "en", "The meeting starts at nine. Alice will send the project report on Friday."),
                ("vosk-ru-0.wav", "ru", "Привет мир. Это проверка русского синтеза речи."),
            ]
        elif kind == "audio.diarize":
            probes = [("two-speakers-en.wav", None, None)]
        elif kind == "tts.speak":
            settings = root.profile(profile)["tasks"][kind]
            voices = settings["voices"]
            language = root.profile(profile)["languages"][0]
            text = (
                "Привет мир. Это проверка русского синтеза речи."
                if language == "ru"
                else "The meeting starts at nine. Alice will send the report on Friday."
            )
            probes = [
                (None, language, {"text": text, "voice": voices[0]["id"], "speed": 0.75}),
                (None, language, {"text": text, "voice": voices[0]["id"], "speed": 1.25}),
                (None, language, {"text": text, "voice": voices[1]["id"], "speed": 1}),
            ]
        elif kind == "image.remove_background":
            probes = [("foreground.png", None, None)]
        elif kind == "text.rerank":
            probes = [
                (
                    None,
                    "en",
                    {
                        "query": "What is the capital of France?",
                        "documents": [
                            "Bananas are a yellow fruit.",
                            "Paris is the capital of France.",
                            "The Pacific Ocean is very large.",
                        ],
                    },
                ),
                (
                    None,
                    "ru",
                    {
                        "query": "Какой город является столицей Франции?",
                        "documents": [
                            "Бананы — жёлтые фрукты.",
                            "Париж является столицей Франции.",
                            "Тихий океан очень большой.",
                        ],
                    },
                ),
            ]
        elif kind == "image.generate":
            probes = [(None, None, None)]
        elif kind in {"image.edit", "image.upscale"}:
            probes = [("foreground.png", None, None)]
        else:
            probes = [("document.png", None, None)]
        if kind == "asr.transcribe":
            probes = [p for p in probes if p[1] in service.local_ai.profile(profile)["languages"]]
        if not probes:
            raise PythonFailure(
                "qualification_probe_failed", 422, "No packaged fixture covers a language declared by this profile."
            )
        scope = ("qualification", entity)
        for filename, language, expected in probes:
            if manager.cancels[entity].is_set():
                raise PythonFailure("task_cancelled", 409, "Qualification stopped.")
            if kind == "text.rerank":
                input = expected
                options = {}
            elif kind == "tts.speak":
                input = {"text": expected["text"]}
                options = {k: expected[k] for k in ("voice", "speed")}
            elif kind == "image.generate":
                input = {
                    "prompt": "A small red ceramic teapot on a plain light blue table, studio product photograph, soft shadows."
                }
                options = {"width": 256, "height": 256, "count": 1, "seed": 42}
            else:
                raw = fixture_bytes(filename)
                sha = hashlib.sha256(raw).hexdigest()
                upload = service.media.start({"operation_id": new_id(), "filename": filename, "bytes": len(raw)}, scope)
                service.media.chunk(upload["id"], raw, 0, sha, scope)
                ref = service.media.finish(upload["id"], sha, scope)["media_ref"]
                input = (
                    {"audio": ref}
                    if kind in {"asr.transcribe", "audio.diarize"}
                    else {"document": ref}
                    if kind == "ocr.document"
                    else {
                        "image": ref,
                        "prompt": "Turn the foreground shape into a shiny red ceramic sculpture, preserve the composition.",
                    }
                    if kind == "image.edit"
                    else {"image": ref}
                    if kind == "image.upscale"
                    else {"images": [ref]}
                    if kind == "image.remove_background"
                    else {"images": [ref], "prompt": "Read the Invoice ID exactly."}
                )
                options = (
                    {"language": language}
                    if language
                    else {"speakers": 2}
                    if kind == "audio.diarize"
                    else {"max_tokens": 128}
                    if kind == "vision.describe"
                    else {"scale": 4}
                    if kind == "image.upscale"
                    else {"seed": 42}
                    if kind == "image.edit"
                    else {}
                )
            before = time.monotonic()
            current = service.task_models.run(
                {"task": kind, "profile": profile, "input": input, "options": options},
                scope=scope,
                source="Qualification",
                qualification=entity,
            )
            manager._update(entity, active_task_id=current["id"], last_task_id=current["id"], phase="task_dispatched")
            deadline = time.monotonic() + 600
            while not current.get("end_confirmed") and current["state"] != "unknown":
                if manager.cancels[entity].wait(0.1) or manager.closing or time.monotonic() > deadline:
                    service.task_models.cancel(current["id"])
                current = service.task_models.status(current["id"])
            ended = current.get("end_confirmed", False)
            if not ended:
                raise PythonFailure(
                    "qualification_probe_failed",
                    422,
                    "The task probe has not confirmed END. Check its saved task before retrying.",
                )
            if current["state"] != "succeeded":
                raise PythonFailure(
                    "qualification_probe_failed",
                    422,
                    "The task probe failed: " + (current.get("error") or "Open its saved task for details."),
                )
            elapsed = time.monotonic() - before
            result = current["result"]
            metrics = {
                "seconds": elapsed,
                "fixture": filename,
                "task_id": current["id"],
                "peak_memory_bytes": current.get("peak_memory_bytes"),
                "memory_measurement": current.get("memory_measurement"),
            }
            if kind == "asr.transcribe":
                target = words(expected)
                metrics.update(
                    wer=distance(target, words(result["text"])) / len(target),
                    rtf=elapsed / result["duration_s"],
                    synthetic_sanity_only=True,
                )
                passed = metrics["wer"] <= 0.75
            elif kind == "audio.diarize":
                target = json.loads(fixture_bytes("two-speakers-en.json"))
                turns = target.get("turns", target.get("segments", []))
                actual = result["turns"]
                errors = [max(abs(a["start"] - b["start"]), abs(a["end"] - b["end"])) for a, b in zip(actual, turns)]
                metrics.update(speakers=len(result["speakers"]), boundary_max_error_seconds=max(errors, default=1e9))
                passed = (
                    len(result["speakers"]) == 2
                    and len(actual) == len(turns)
                    and metrics["boundary_max_error_seconds"] <= 0.5
                )
            elif kind == "tts.speak":
                import array
                import io
                import math
                import wave

                with service.media.opened(result["audio"], ("task", current["id"])) as (stream, obj):
                    if obj["bytes"] > 16 << 20:
                        raise PythonFailure(
                            "qualification_probe_failed", 422, "The speech sample exceeded its qualification bound."
                        )
                    with wave.open(io.BytesIO(stream.read()), "rb") as audio:
                        if audio.getsampwidth() != 2 or audio.getnchannels() != 1:
                            raise PythonFailure(
                                "qualification_probe_failed", 422, "The speech sample has an unsupported PCM format."
                            )
                        samples = array.array("h", audio.readframes(audio.getnframes()))
                rms = math.sqrt(sum(v * v for v in samples) / max(1, len(samples)))
                metrics.update(
                    voice=options["voice"],
                    speed=options["speed"],
                    duration_s=result["duration_s"],
                    audio_rms=rms,
                    synthetic_sanity_only=True,
                )
                passed = 0.2 < result["duration_s"] < 120 and rms > 10
                if options["speed"] == 1.25:
                    metrics["speed_duration_ratio"] = result["duration_s"] / measurements[0]["duration_s"]
                    passed = passed and metrics["speed_duration_ratio"] < 0.9
            elif kind == "text.rerank":
                ranked = result["results"]
                metrics.update(
                    language=language,
                    best_index=ranked[0]["index"],
                    scores=[r["score"] for r in ranked],
                    original_indices=[r["index"] for r in ranked],
                )
                passed = (
                    ranked[0]["index"] == 1
                    and ranked[0]["score"] > 0.01
                    and ranked[0]["score"] - ranked[1]["score"] > 0.01
                )
            elif kind in {"image.generate", "image.edit", "image.upscale"}:
                image = result["image"] if kind == "image.upscale" else result["images"][0]
                checks = current.get("output_checks", [{}])[0]
                metrics.update(width=image["width"], height=image["height"], **checks)
                expected_size = (1024, 1024) if kind == "image.upscale" else (256, 256)
                passed = (image["width"], image["height"]) == expected_size and checks.get("luminance_stddev", 0) > 2
                if kind == "image.edit":
                    passed = passed and checks.get("changed_pixels", 0) > 256
                if kind == "image.upscale":
                    passed = passed and checks.get("alpha_min") == 0 and checks.get("alpha_max") == 255
            elif kind == "image.remove_background":
                image = result["images"][0]["image"]
                mask = result["images"][0]["mask"]
                alpha = current.get("output_checks", [{}])[0]
                metrics.update(width=image["width"], height=image["height"], mask_returned=bool(mask), **alpha)
                passed = (
                    (image["width"], image["height"]) == (256, 256)
                    and alpha.get("rgba_png")
                    and alpha.get("existing_transparency_preserved")
                    and alpha.get("alpha_min", 255) < 250
                    and alpha.get("alpha_max", 0) > 1
                    and alpha.get("mask_min", 255) < 127
                    and alpha.get("mask_max", 0) > 128
                    and alpha.get("removed_pixels", 0) >= 256
                    and alpha.get("foreground_pixels", 0) >= 64
                )
            else:
                text = result.get("text", "")
                passed = "729314" in text
                metrics["nonce_matched"] = passed
                if kind == "ocr.document":
                    target = json.loads(fixture_bytes("document.json"))["text"]
                    metrics["cer"] = distance("".join(target.split()).lower(), "".join(text.split()).lower()) / len(
                        "".join(target.split())
                    )
                    passed = passed and metrics["cer"] <= 0.3
            measurements.append(metrics)
            manager._update(
                entity,
                checks={str(i): {"passed": True} for i in range(len(measurements) - 1)}
                | {str(len(measurements) - 1): {"passed": passed}},
                metrics={
                    "task": kind,
                    "probes": measurements,
                    "method": "Synthetic deterministic functionality check; not a representative model-quality benchmark.",
                    "peak_memory_bytes": max((m.get("peak_memory_bytes") or 0 for m in measurements), default=0)
                    or None,
                },
            )
            if not passed:
                raise PythonFailure(
                    "qualification_probe_failed",
                    422,
                    "The deterministic fixture check did not pass. This is not a quality score.",
                )
    except (PythonFailure, OSError, ValueError, KeyError) as error:
        failure = getattr(error, "public_message", "The task qualification could not complete.")
    finally:
        cancelled = manager.cancels[entity].is_set() or manager.closing
        if current:
            ended = current.get("end_confirmed", False)
        if ended:
            manager.active.pop(profile, None)
        success = bool(measurements) and not failure and not cancelled and ended
        manager._update(
            entity,
            state="unknown" if not ended else "cancelled" if cancelled else "succeeded" if success else "failed",
            end_confirmed=ended,
            ended_at=time.time(),
            status="Task checks passed" if success else None if cancelled else "Failed qualification",
            reason=failure
            or (
                "Deterministic fixture checks passed. Measurements apply to this computer and placement."
                if success
                else "Qualification stopped."
            ),
            active_task_id=None,
        )


def manager_digest(value):
    from .model_qualification import digest

    return digest(value)


@lru_cache(maxsize=1)
def driver_identity():
    # The build already pins these executable product files. Qualification
    # must change when preprocessing, dispatch or output promotion changes,
    # even while the third-party engine and dependency lock stay unchanged.
    manifest = json.loads(files("spl.personal").joinpath("mcp14-component.json").read_text())["files"]
    core = {
        "personal/local_ai.py",
        "personal/model_pool.py",
        "personal/inference_adapter.py",
        "personal/docker_llama.py",
        "personal/gpu.py",
    }
    selected = {
        k: v for k, v in manifest.items() if k.startswith(("personal/task_", "personal/task_vosk/")) or k in core
    }
    return manager_digest(selected)


@lru_cache(maxsize=1)
def fixture_identity():
    return hashlib.sha256(files("spl.personal").joinpath("task-fixtures.json").read_bytes()).hexdigest()


def fixture_bytes(name):
    manifest = json.loads(files("spl.personal").joinpath("task-fixtures.json").read_text())
    raw = files("spl.personal").joinpath("task_fixtures", name).read_bytes()
    if len(raw) > 2 << 20 or hashlib.sha256(raw).hexdigest() != manifest["files"].get(name):
        raise PythonFailure(
            "qualification_fixture_changed",
            409,
            "The packaged qualification fixture changed. Repair the Personal installation.",
        )
    return raw
