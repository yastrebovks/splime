"""Official source templates. Adding one creates an unapproved Function draft."""

from copy import deepcopy
import hashlib
from importlib.resources import files

from ..local_python.service import PythonFailure


CATALOG = [
    {
        "id": "transcribe",
        "name": "Transcribe",
        "description": "Transcribe an audio or video media reference.",
        "tasks": ["asr.transcribe"],
        "filename": "transcribe.py",
    },
    {
        "id": "find-speakers",
        "name": "Find speakers",
        "description": "Find speaker turns in an audio or video file.",
        "tasks": ["audio.diarize"],
        "filename": "find_speakers.py",
    },
    {
        "id": "read-text",
        "name": "Read text",
        "description": "Read selected pages from a PDF or image.",
        "tasks": ["ocr.document"],
        "filename": "read_text.py",
    },
    {
        "id": "describe-image",
        "name": "Describe image",
        "description": "Describe a set of images with an approved local model.",
        "tasks": ["vision.describe"],
        "filename": "describe_image.py",
    },
    {
        "id": "meeting-notes",
        "name": "Meeting notes",
        "description": "Transcribe, label speakers and prepare structured meeting notes.",
        "tasks": ["asr.transcribe", "audio.diarize", "chat"],
        "filename": "meeting_notes.py",
    },
    {
        "id": "document-markdown",
        "name": "Document to Markdown",
        "description": "Read a document page by page and join the completed text.",
        "tasks": ["ocr.document"],
        "filename": "document_markdown.py",
    },
    {
        "id": "image-alt-text",
        "name": "Image alt text",
        "description": "Write concise alt text for a collection of images.",
        "tasks": ["vision.describe"],
        "filename": "image_alt_text.py",
    },
    {
        "id": "read-aloud",
        "name": "Read aloud",
        "description": "Turn text into a local WAV with a fixed English or Russian voice.",
        "tasks": ["tts.speak"],
        "filename": "read_aloud.py",
    },
    {
        "id": "remove-background",
        "name": "Remove background",
        "description": "Produce transparent PNG cutouts and masks from images.",
        "tasks": ["image.remove_background"],
        "filename": "remove_background.py",
    },
    {
        "id": "create-image",
        "name": "Create image",
        "description": "Create local image variants from a prompt.",
        "tasks": ["image.generate"],
        "filename": "create_image.py",
    },
    {
        "id": "edit-image",
        "name": "Edit image",
        "description": "Edit a reference image with a local instruction.",
        "tasks": ["image.edit"],
        "filename": "edit_image.py",
    },
    {
        "id": "upscale-image",
        "name": "Upscale image",
        "description": "Increase image resolution while preserving transparency.",
        "tasks": ["image.upscale"],
        "filename": "upscale_image.py",
    },
    {
        "id": "rerank",
        "name": "Rerank",
        "description": "Rank documents by their relevance to a text query.",
        "tasks": ["text.rerank"],
        "filename": "rerank.py",
    },
]


def manifest(entry):
    source = files(__package__).joinpath(entry["filename"]).read_text()
    permissions = {}
    for task in entry["tasks"]:
        if task == "chat":
            continue
        rule = {"profiles": ["auto"], "max_calls": 4 if task == "vision.describe" else 2}
        rule.update(
            {"max_audio_seconds": 7200}
            if task in {"asr.transcribe", "audio.diarize"}
            else {"max_pages": 200}
            if task == "ocr.document"
            else {"max_characters": 32768}
            if task == "tts.speak"
            else {"max_documents": 64, "max_characters": 65536, "max_tokens": 262144}
            if task == "text.rerank"
            else {"max_images": 16, "max_pixels": 67108864}
            if task.startswith("image.")
            else {"max_images": 16}
        )
        permissions[task] = rule
    access = {
        "tasks": permissions,
        "max_calls": sum(r["max_calls"] for r in permissions.values()) + 2,
        "max_tokens": 262144
        if any(t in {"ocr.document", "vision.describe", "text.rerank"} for t in entry["tasks"])
        else 8192,
    }
    if "chat" in entry["tasks"]:
        access.update(profiles=["auto"], max_calls=64, max_tokens=262144)
    return {
        **deepcopy(entry),
        "source": source,
        "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
        "model_access": access,
    }


class Recipes:
    def __init__(self, service):
        self.service = service

    def list(self):
        functions = self.service.local_python.list("solutions")
        result = []
        for entry in CATALOG:
            value = manifest(entry)
            previous = [
                f
                for f in functions
                if isinstance(f.get("generated_by"), dict) and f["generated_by"].get("recipe_id") == entry["id"]
            ]
            current = [f for f in previous if f["generated_by"].get("source_sha256") == value["source_sha256"]]
            approved = next((f for f in reversed(current) if f["state"] == "approved"), None)
            value["approved_function_id"] = approved["id"] if approved else None
            value["draft_function_id"] = next((f["id"] for f in reversed(current) if f["state"] == "draft"), None)
            value["update_available"] = bool(
                previous and all(f["generated_by"].get("source_sha256") != value["source_sha256"] for f in previous)
            )
            result.append(value)
        return result

    def add(self, entity, value):
        if type(value) is not dict or set(value) != {"operation_id"}:
            raise PythonFailure("invalid_schema", 422, "Add one official recipe as a new draft.")
        entry = next((r for r in CATALOG if r["id"] == entity), None)
        if entry is None:
            raise PythonFailure("missing_entity", 404, "The recipe was not found.")
        m = manifest(entry)
        previous = next(
            (
                f
                for f in reversed(self.service.local_python.list("solutions"))
                if isinstance(f.get("generated_by"), dict) and f["generated_by"].get("recipe_id") == entity
            ),
            None,
        )
        return self.service.local_python.save(
            {
                "operation_id": value["operation_id"],
                "source": m["source"],
                "filename": m["filename"],
                "entrypoint": None,
                "name": m["name"],
                "dependencies": [],
                "provenance": "owner",
                "side_effects": False,
                "model_access": m["model_access"],
            },
            function_id=previous["function_id"] if previous else None,
            _generated_by={"name": "splime-official", "recipe_id": entity, "source_sha256": m["source_sha256"]},
        )
