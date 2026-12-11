"""Versioned, local-only task contracts shared by all entry points."""

from copy import deepcopy
from functools import lru_cache
from importlib.resources import files
import json
import math

from jsonschema import Draft202012Validator, FormatChecker
from spl.personal.local_python.service import PythonFailure

ERROR_CODES = frozenset(
    "task_model_missing task_model_not_ready task_unsupported_input task_input_too_large task_pages_exceeded task_language_unsupported placement_consent_required docker_unavailable docker_gpu_unavailable runtime_unavailable resource_wait resource_wait_expired task_cancelled task_end_unknown media_missing media_scope_denied license_ack_required task_scope_denied".split()
)


@lru_cache(maxsize=1)
def _contracts():
    result = {}
    for path in files(__package__).iterdir():
        if path.name.endswith(".v1.json"):
            schema = json.loads(path.read_text())
            Draft202012Validator.check_schema(schema)
            result[path.name[:-8]] = schema
    return result


def contracts():
    return deepcopy(_contracts())


def contract(task):
    if not isinstance(task, str) or task not in _contracts():
        raise PythonFailure("task_unsupported_input", 422, "Choose a supported task.")
    return deepcopy(_contracts()[task])


def _finite(value, depth=0):
    if depth > 32:
        return False
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _finite(v, depth + 1) for k, v in value.items())
    if isinstance(value, list):
        return all(_finite(v, depth + 1) for v in value)
    return value is None or type(value) in (str, int, bool)


def validate_request(value):
    if not isinstance(value, dict) or not _finite(value):
        raise PythonFailure("task_unsupported_input", 422, "Provide a bounded JSON task request.")
    schema = contract(value.get("task"))
    if next(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(value), None):
        # Never put request values (OCR text, transcripts or paths) in errors.
        raise PythonFailure("task_unsupported_input", 422, "The input or options do not match this task contract.")
    options = value.get("options", {})
    if value["task"] == "tts.speak":
        from spl.personal.task_speech import fragments

        fragments(value["input"]["text"])
    if value["task"] == "ocr.document":
        validate_pages(options.get("pages", "all"))

    def local_schema(node):
        if isinstance(node, dict):
            return all(
                (key not in {"$ref", "$dynamicRef"} or isinstance(child, str) and child.startswith("#"))
                and local_schema(child)
                for key, child in node.items()
            )
        return all(local_schema(child) for child in node) if isinstance(node, list) else True

    if not local_schema(options.get("schema", {})):
        raise PythonFailure(
            "task_unsupported_input", 422, "Structured output schemas may reference only local definitions."
        )
    if "schema" in options:
        from spl.personal.inference_adapter import output_schema
        from spl.personal.model_catalog import ModelError
        from spl.personal.errors import PersonalError

        try:
            output_schema(options["schema"])
        except (ModelError, PersonalError):
            raise PythonFailure(
                "task_unsupported_input",
                422,
                "Choose a bounded local object schema with finite arrays and no external references.",
            ) from None
    if options.get("min_speakers", 1) > options.get("max_speakers", 20):
        raise PythonFailure("task_unsupported_input", 422, "Minimum speakers must not exceed maximum speakers.")
    return deepcopy(value)


def validate_pages(value, total=None, maximum=1000):
    """Use the worker's bounded pure-Python selection before any dispatch."""
    from spl.personal.task_media_worker import selected_pages

    try:
        if value == "all":
            if total is not None and total > maximum:
                raise ValueError("task_pages_exceeded")
            return total
        pages = selected_pages(value, 100000 if total is None else total)
        if len(pages) > maximum:
            raise ValueError("task_pages_exceeded")
        return len(pages)
    except (ValueError, TypeError):
        boundary = (
            (
                " This document has "
                + str(total)
                + (" page" if total == 1 else " pages")
                + "; use pages 1–"
                + str(total)
                + "."
            )
            if total is not None
            else " Choose a range within the document page count."
        )
        error = PythonFailure(
            "task_pages_exceeded",
            422,
            "Pages: choose ascending ranges such as 1-3,5." + boundary + " Select at most " + str(maximum) + " pages.",
        )
        error.details = {"field": "options.pages", **({"page_count": total} if total is not None else {})}
        raise error from None


def validate_media_input(task, obj, options, limits):
    kind = obj["media_type"]
    if task in {"asr.transcribe", "audio.diarize"} and not kind.startswith(("audio/", "video/")):
        message = "Choose an audio or video file. For a PDF or image, choose Read text instead."
        field = "input.audio"
    elif task == "ocr.document" and kind != "application/pdf" and not kind.startswith("image/"):
        message = "Choose a PDF or image. For audio or video, choose Transcribe instead."
        field = "input.document"
    elif task in {"vision.describe", "image.edit", "image.upscale", "image.remove_background"} and not kind.startswith(
        "image/"
    ):
        message = "Choose an image. Use Read text for PDF documents or Transcribe for audio."
        field = "input.images" if task == "vision.describe" else "input.image"
    else:
        if task == "ocr.document":
            validate_pages(
                options.get("pages", "all"),
                obj.get("pages") if kind == "application/pdf" else 1,
                limits.get("max_pages", 1000),
            )
        return
    error = PythonFailure("task_unsupported_input", 422, message)
    error.details = {"field": field}
    raise error


def validate_output(task, value):
    schema = contract(task)["$defs"]["output"]
    if not _finite(value) or next(Draft202012Validator(schema).iter_errors(value), None):
        raise PythonFailure("runtime_invalid_output", 422, "The runtime returned an invalid task result.")
    return deepcopy(value)
