"""Shared stdlib SDK transport for owner and scoped task models."""

from pathlib import Path
import json
import hashlib
import io
import os
import stat
import threading
import time
from uuid import uuid4


class ModelGenerationError(RuntimeError):
    def __init__(self, generation):
        self.generation = generation
        super().__init__(generation.get("error") or "The model request did not finish with confirmed END.")


class ModelClient:
    def __init__(self, home=None, *, transport=None):
        if transport is None:
            from .personal.local_python.mcp import PersonalClient

            home = Path(home)
            if not home.is_absolute():
                raise ValueError("personal_home must be absolute.")
            transport = PersonalClient(home)
        self.client = transport

    def search(self, q="", *, task=None, fit=None, license=None, language=None):
        from urllib.parse import urlencode

        filters = " ".join(
            k + ":" + str(v)
            for k, v in {"task": task, "fit": fit, "license": license, "lang": language}.items()
            if v is not None
        )
        return self.client.call("/local-ai/catalog?" + urlencode({"q": (q + " " + filters).strip()}))

    def task(self, task, input, *, profile="auto", options=None, wait=True, timeout=7200, operation_id=None):
        value = {
            "task": task,
            "profile": profile,
            "input": input,
            "options": options or {},
            "operation_id": operation_id or str(uuid4()),
        }
        handle = TaskHandle(self.client, self.client.call("/task-models/run", value))
        return handle.result(timeout=timeout) if wait else handle

    def transcribe(
        self, audio, *, language="auto", timestamps="segment", diarize=False, speakers=None, profile="auto", **kwargs
    ):
        return self.task(
            "asr.transcribe",
            {"audio": str(audio)},
            profile=profile,
            options={"language": language, "timestamps": timestamps, "diarize": diarize, "speakers": speakers},
            **kwargs,
        )

    def diarize(self, audio, *, speakers=None, profile="auto", **kwargs):
        return self.task(
            "audio.diarize", {"audio": str(audio)}, profile=profile, options={"speakers": speakers}, **kwargs
        )

    def ocr(self, document, *, pages="all", output="markdown", profile="auto", **kwargs):
        return self.task(
            "ocr.document",
            {"document": str(document)},
            profile=profile,
            options={"pages": pages, "output": output},
            **kwargs,
        )

    def describe(self, images, prompt, *, schema=None, profile="auto", **kwargs):
        if isinstance(images, str):
            images = [images]
        return self.task(
            "vision.describe",
            {"images": [str(i) for i in images], "prompt": prompt},
            profile=profile,
            options={} if schema is None else {"schema": schema},
            **kwargs,
        )

    @property
    def images(self):
        return ImageTasks(self)

    def speak(self, text, *, voice=None, speed=1.0, language=None, profile="auto", **kwargs):
        options = {"speed": speed}
        if voice is not None:
            options["voice"] = voice
        if language is not None:
            options["language"] = language
        return self.task("tts.speak", {"text": text}, profile=profile, options=options, **kwargs)

    def rerank(self, query, documents, *, profile="auto", **kwargs):
        return self.task("text.rerank", {"query": query, "documents": documents}, profile=profile, **kwargs)

    def cuda_runtime(self, *, consent=False, runtime_digest=None, cancel=False):
        """Read the exact paired offer; installation needs its reviewed digest."""
        if cancel:
            return self.client.call("/local-ai/cuda-runtime/cancel", {})
        if consent:
            if not runtime_digest:
                raise ValueError("Read cuda_runtime() and confirm its exact runtime digest and bytes first.")
            return self.client.call("/local-ai/cuda-runtime", {"consent": True, "runtime_digest": runtime_digest})
        return self.client.call("/local-ai/cuda-runtime")

    def select_backend(self, backend):
        """Explicit choice for the next load; resident models retain their backend."""
        return self.client.call("/local-ai/backend", {"backend": backend})

    def qualify(self, profile, *, timeout=900, operation_id=None):
        if type(timeout) not in (int, float) or not 0 < timeout <= 3600:
            raise ValueError("Use a qualification timeout up to one hour.")
        current = self.client.call(
            "/local-ai/models/" + profile + "/qualify", {"operation_id": operation_id or str(uuid4())}
        )
        entity = current["id"]
        deadline = time.monotonic() + timeout
        try:
            while current["state"] not in {"succeeded", "failed", "cancelled", "unknown", "interrupted"}:
                if time.monotonic() >= deadline:
                    self.client.call("/local-ai/qualifications/" + entity + "/cancel", {})
                    raise TimeoutError(
                        "Qualification timed out; cancellation was requested. Check its saved END status."
                    )
                time.sleep(0.05)
                current = self.client.call("/local-ai/qualifications/" + entity)
        except KeyboardInterrupt:
            self.client.call("/local-ai/qualifications/" + entity + "/cancel", {})
            raise
        return current

    def chat_info(self, profile="auto"):
        context = getattr(self.client, "context", {})
        selected = context.get("chat_profile") if profile == "auto" else profile
        info = context.get("chat_profiles", {}).get(selected)
        if info is None:
            raise ModelGenerationError(
                {"error_code": "task_model_scope", "error": "No approved chat profile is pinned for this Function."}
            )
        from copy import deepcopy

        return deepcopy(info)

    def generate(self, prompt, *, schema=None, thinking="off", profile=None, max_tokens=512, timeout=2400):
        if thinking not in ("on", "off"):
            raise ValueError("thinking must be on or off.")
        if type(timeout) not in (int, float) or not 0 < timeout <= 86400:
            raise ValueError("Use a finite model timeout of at most 24 hours.")
        value = {"prompt": prompt, "thinking": thinking, "max_tokens": max_tokens}
        if schema is not None:
            value["schema"] = schema
        if profile is not None:
            value["profile_id"] = profile
        current = self.client.call("/local-ai/generate", value)
        entity = current["id"]
        deadline = time.monotonic() + timeout
        try:
            while current["state"] not in {"succeeded", "failed", "cancelled", "unknown", "interrupted"}:
                if time.monotonic() >= deadline:
                    self.client.call("/local-ai/generations/" + entity + "/cancel", {})
                    raise ModelGenerationError(
                        {
                            **current,
                            "error": "Model request timed out; cancellation was requested. Polling is required to prove END.",
                        }
                    )
                time.sleep(0.03)
                current = self.client.call("/local-ai/generations/" + entity)
        except KeyboardInterrupt:
            self.client.call("/local-ai/generations/" + entity + "/cancel", {})
            raise
        if current["state"] != "succeeded" or not current.get("request_end_confirmed"):
            raise ModelGenerationError(current)
        return current["result"] if schema is not None else current["text"]


class ImageTasks:
    def __init__(self, models):
        self.models = models

    def generate(
        self,
        prompt,
        *,
        negative_prompt="",
        width=512,
        height=512,
        count=1,
        seed=None,
        steps=None,
        guidance=None,
        profile="auto",
        **kwargs,
    ):
        options = {"width": width, "height": height, "count": count}
        if seed is not None:
            options["seed"] = seed
        if steps is not None:
            options["steps"] = steps
        if guidance is not None:
            options["guidance"] = guidance
        return self.models.task(
            "image.generate",
            {"prompt": prompt, **({"negative_prompt": negative_prompt} if negative_prompt else {})},
            profile=profile,
            options=options,
            **kwargs,
        )

    def edit(
        self,
        image,
        prompt,
        *,
        mask=None,
        references=None,
        seed=None,
        steps=None,
        strength=None,
        profile="auto",
        **kwargs,
    ):
        value = {"image": str(image), "prompt": prompt}
        if mask is not None:
            value["mask"] = str(mask)
        if references is not None:
            value["references"] = [str(r) for r in references]
        options = {k: v for k, v in {"seed": seed, "steps": steps, "strength": strength}.items() if v is not None}
        return self.models.task("image.edit", value, profile=profile, options=options, **kwargs)

    def upscale(self, image, *, scale=2, profile="auto", **kwargs):
        return self.models.task(
            "image.upscale", {"image": str(image)}, profile=profile, options={"scale": scale}, **kwargs
        )

    def remove_background(self, image, *, output="cutout", profile="auto", **kwargs):
        value = {"images": [str(i) for i in image]} if isinstance(image, (list, tuple)) else {"image": str(image)}
        return self.models.task("image.remove_background", value, profile=profile, options={"output": output}, **kwargs)


class TaskHandle:
    def __init__(self, client, current):
        self.client = client
        self.current = current
        self.id = current["id"]

    def status(self):
        self.current = self.client.call("/task-models/" + self.id)
        return self.current

    def cancel(self):
        self.current = self.client.call("/task-models/" + self.id + "/cancel", {})
        return self.current

    def result(self, *, timeout=7200):
        if type(timeout) not in (int, float) or not 0 < timeout <= 86400:
            raise ValueError("Choose a finite timeout up to 24 hours.")
        deadline = time.monotonic() + timeout
        try:
            while not self.current.get("end_confirmed", self.current.get("request_end_confirmed", False)):
                if self.current["state"] == "unknown":
                    raise ModelGenerationError(self.current)
                if time.monotonic() >= deadline:
                    self.cancel()
                    raise TimeoutError("The task timed out. Cancellation was requested; inspect its END status.")
                time.sleep(0.05)
                self.status()
        except KeyboardInterrupt:
            self.cancel()
            raise
        if self.current["state"] != "succeeded":
            raise ModelGenerationError(self.current)
        return self.current["result"]


class MediaRef(str):
    def __new__(cls, value, metadata=None):
        result = super().__new__(cls, value)
        result.metadata = metadata or {}
        return result


class MediaClient:
    def __init__(self, home=None, *, transport=None):
        self.client = transport if transport is not None else ModelClient(home).client

    def upload(self, path_or_bytes, media_type=None, *, operation_id=None):
        if isinstance(path_or_bytes, (bytes, bytearray)):
            stream = io.BytesIO(path_or_bytes)
            name = "media"
            size = len(path_or_bytes)
        else:
            path = Path(path_or_bytes)
            stream = path.open("rb")
            name = path.name
            size = path.stat().st_size
        try:
            upload = self.client.call(
                "/media/uploads", {"operation_id": operation_id or str(uuid4()), "filename": name, "bytes": size}
            )
            whole = hashlib.sha256()
            offset = 0
            while chunk := stream.read(8 << 20):
                whole.update(chunk)
                if offset + len(chunk) > upload["offset"]:
                    if upload["offset"] > offset:
                        chunk = chunk[upload["offset"] - offset :]
                        offset = upload["offset"]
                    self.client.put_bytes(
                        "/media/uploads/" + upload["id"] + "/chunks?offset=" + str(offset),
                        chunk,
                        hashlib.sha256(chunk).hexdigest(),
                    )
                offset = stream.tell()
            result = self.client.call("/media/uploads/" + upload["id"] + "/finish", {"sha256": whole.hexdigest()})
            if media_type is not None and result["media_type"] != media_type:
                raise ValueError("The detected media signature differs from media_type.")
            return MediaRef(result["media_ref"], result)
        finally:
            stream.close()

    def download(self, ref, path):
        from urllib.parse import quote

        target = Path(path)
        with target.open("xb") as stream:
            self.client.download_bytes("/media/" + quote(str(ref), safe=""), stream)
        return target


def private_json(path, *, limit=262144):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("Task model control data exceeds its supported bounds.")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Task model control data exceeds its supported bounds.")

    def invalid(_):
        raise ValueError("Nonfinite JSON is unavailable.")

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate JSON keys are unavailable.")
            result[key] = value
        return result

    return json.loads(raw, parse_constant=invalid, object_pairs_hook=pairs)


def write_private(path, value):
    temporary = path.with_name("." + path.name + "-" + uuid4().hex)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(value, stream, allow_nan=False, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


class TaskTransport:
    def __init__(self, context):
        self.context = context
        self.operations = set()
        self.lock = threading.Lock()

    def call(self, path, body=None):
        context = self.context
        if not context:
            raise ModelGenerationError(
                {
                    "error": "Approve Function model access before calling a model. Functions must not load models directly."
                }
            )
        root = Path(context["directory"])
        if path in {"/local-ai/generate", "/task-models/run"} and isinstance(body, dict):
            with self.lock:
                if len(self.operations) >= 64:
                    raise ModelGenerationError(
                        {"error": "The task model operation limit is64. No further request was accepted."}
                    )
                entity = str(uuid4())
                folder = root / entity
                folder.mkdir(mode=0o700)
                self.operations.add(entity)
            request = {
                "operation_id": entity,
                "capability": context["capability"],
                "value": body,
                "main_thread": threading.current_thread() is threading.main_thread(),
            }
            # A broker sees only completed request.json files, never half a write.
            write_private(folder / "request.json", request)
            self.operations.add(entity)
            return {"id": entity, "state": "queued"}
        prefix = "/task-models/" if path.startswith("/task-models/") else "/local-ai/generations/"
        if not path.startswith(prefix):
            raise ValueError("Task model access exposes generation, status and cancellation only.")
        parts = path[len(prefix) :].split("/")
        entity = parts[0]
        if entity not in self.operations:
            raise ValueError("This model operation is outside the current task scope.")
        folder = root / entity
        if len(parts) == 2 and parts[1] == "cancel" and body == {}:
            write_private(folder / "cancel.json", {"capability": context["capability"]})
            return {"id": entity, "state": "cancelling"}
        if len(parts) != 1 or body is not None:
            raise ValueError("Unsupported task model operation.")
        try:
            return private_json(folder / "response.json", limit=8 << 20 if path.startswith("/task-models/") else 262144)
        except FileNotFoundError:
            return {"id": entity, "state": "queued"}
