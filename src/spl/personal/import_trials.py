"""Explicit, finite reservations for owner trial runs of imported GGUF data."""

from .local_python.service import PythonFailure
from .local_python.environment import write_json


def configure(service, entity, value):
    p = service.local_ai.profile(entity)
    if p.get("origin") != "imported" or p.get("engine", {}).get("id", "llama.cpp") != "llama.cpp":
        raise PythonFailure("trial_unavailable", 422, "Trial reservations apply to imported llama.cpp GGUF models.")
    if not isinstance(value, dict) or set(value) != {"memory_bytes", "confirm"} or value["confirm"] is not True:
        raise PythonFailure("trial_consent", 422, "Review and confirm this trial reservation.")
    n = value["memory_bytes"]
    limits = service.host.policy()["limits"]
    context = limits.get("model_context_tokens", 4096)
    lower = p["bytes"] + (p.get("kv_bytes_per_token") or 0) * context * limits.get("model_slots", 1)
    if type(n) is not int or not lower <= n <= limits["memory_cap_bytes"]:
        raise PythonFailure(
            "trial_memory",
            422,
            f"Trial reservation must be at least {lower} bytes for the known weights/KV lower bound and at most the Resources memory budget ({limits['memory_cap_bytes']} bytes). This is an experiment; actual runtime allocation can fail or exceed the reservation.",
        )
    owner = service.local_ai.owner
    with owner.lock:
        data = owner.models.get(entity)
        if data is None:
            raise PythonFailure("model_not_ready", 409, "Verify and set up this import first.")
        if any(r.loaded and r.loaded["profile_id"] == entity for r in owner._members()):
            raise PythonFailure("model_busy", 409, "Unload this model before changing its trial budget.")
        data["trial_memory_bytes"] = n
        write_json(owner.root / ("model-" + entity + ".json"), data)
    return {
        "memory_bytes": n,
        "notice": "Explicit trial reservation saved. Actual allocation and compatibility are unproven; existing runtime/process and memory guards remain active.",
    }


def load_failure(server, profile, runtime):
    """Closed diagnostics from bounded native logs; never expose argv or keys."""
    import os

    if server is None:
        return None
    try:
        fd = os.open(server.directory / "stderr.log", os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(65536).decode("utf-8", errors="replace").lower()
    except (OSError, ValueError):
        return None
    reasons = [
        (
            "unknown model architecture",
            "model_architecture_unsupported",
            "the pinned runtime does not support this GGUF architecture",
        ),
        (
            "unsupported model architecture",
            "model_architecture_unsupported",
            "the pinned runtime does not support this GGUF architecture",
        ),
        (
            "wrong number of tensors",
            "model_tensors_invalid",
            "the tensor table does not match the declared architecture",
        ),
        ("unexpected end of file", "model_tensors_truncated", "the GGUF tensor data is truncated"),
        ("failed to read tensor", "model_tensors_truncated", "the runtime could not read the declared tensor data"),
        ("invalid magic", "model_format_invalid", "the native runtime rejected the file signature"),
        (
            "unsupported gguf version",
            "model_version_unsupported",
            "the pinned runtime does not support this GGUF version",
        ),
    ]
    for marker, code, reason in reasons:
        if marker in raw:
            return PythonFailure(
                code,
                409,
                "Runtime "
                + str(runtime.get("release", "llama.cpp"))
                + " could not load architecture "
                + str(profile.get("metadata", {}).get("architecture", "unknown"))
                + ": "
                + reason
                + ". The managed import is kept. Personal remains available; no replacement model was used.",
            )
    return None
