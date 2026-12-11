"""Explicit task/profile API scopes over the single TaskModels owner."""

import hashlib
import time
from .model_api import error
from .validation import new_id
from .media import CHUNK_BYTES

TASKS = {"asr.transcribe", "tts.speak", "image.generate", "image.edit", "text.rerank"}
MAX_BODY = 25 << 20


def checked_scope(service, value):
    if type(value) is not dict or set(value) - TASKS:
        error("invalid_request", "Choose supported task operations and explicit profiles.")
    for task, profiles in value.items():
        if (
            not isinstance(profiles, list)
            or not 1 <= len(profiles) <= 32
            or any(not isinstance(p, str) for p in profiles)
            or len(set(profiles)) != len(profiles)
        ):
            error("invalid_request", "Choose 1–32 distinct explicit profiles for each task.")
        for profile in profiles:
            p = service.local_ai.profile(profile)
            if p.get("deleted") or task not in p["tasks"]:
                error("task_not_supported", "The selected profile does not support " + task + ".")
            model = service.local_ai.model(profile)
            if model["state"] != "ready":
                error("model_not_ready", "Set up the selected task profile in Models first.", 409)
    return value


def scope(connection):
    return ("mcp", "model-api:" + connection)


def upload(api, r, raw, filename):
    api.guard(r)
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BODY:
        error("input_too_large", "Upload a nonempty media file within the 25 MiB request limit.", 413)
    # Header checks only; every heavy decoder stays in the target placement.
    from .media import inspect_header

    inspect_header(raw[: 1 << 20], len(raw))
    media = api.service.media
    target = scope(r["connection"])
    name = filename or "input"
    row = media.start({"operation_id": new_id(), "filename": name, "bytes": len(raw)}, target)
    for offset in range(0, len(raw), CHUNK_BYTES):
        api.guard(r)
        part = raw[offset : offset + CHUNK_BYTES]
        media.chunk(row["id"], part, offset, hashlib.sha256(part).hexdigest(), target)
    return media.finish(row["id"], hashlib.sha256(raw).hexdigest(), target)["media_ref"]


def start(api, r, value):
    with api.lock:
        r["starting"] = True
    try:
        api.guard(r)
        row = api.service.task_models.run(
            value, scope=scope(r["connection"]), source="Model API", guard=lambda: api.guard(r)
        )
        with api.lock:
            r.update(task_id=row["id"], accepted=True)
        api.guard(r)
        return row
    finally:
        with api.lock:
            r["starting"] = False
            if not r["accepted"]:
                api.requests.pop(r["id"], None)


def completed(row):
    if row["state"] != "succeeded" or not row["end_confirmed"]:
        error(
            row.get("error_code") or "inference_failed",
            row.get("error") or "The task did not finish with confirmed END. Check its saved result in Personal.",
            502,
        )
    return row


def media_bytes(api, r, row, ref, maximum=MAX_BODY):
    api.guard(r)
    completed(row)
    with api.service.media.opened(ref, ("task", row["id"])) as (stream, obj):
        if obj["bytes"] > maximum:
            error(
                "output_too_large",
                "The generated media exceeds this transport limit. Open the saved task in Personal.",
                413,
            )
        raw = stream.read(maximum + 1)
    api.guard(r)
    return raw, obj


def subtitles(result, vtt=False):
    def stamp(seconds):
        value = max(0, round(seconds * 1000))
        hours, value = divmod(value, 3600000)
        minutes, value = divmod(value, 60000)
        seconds, millis = divmod(value, 1000)
        return f"{hours:02}:{minutes:02}:{seconds:02}" + ("." if vtt else ",") + f"{millis:03}"

    return ("WEBVTT\n\n" if vtt else "") + "\n".join(
        str(i) + "\n" + stamp(s["start"]) + " --> " + stamp(s["end"]) + "\n" + s["text"].replace("-->", "→") + "\n"
        for i, s in enumerate(result.get("segments", []), 1)
    )
