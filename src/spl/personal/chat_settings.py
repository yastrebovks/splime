"""Bounded per-conversation settings; native load planning reuses product estimates."""

from copy import deepcopy
import math
from .local_python.service import PythonFailure

SAMPLING = {
    "temperature",
    "top_p",
    "top_k",
    "min_p",
    "repeat_penalty",
    "presence_penalty",
    "frequency_penalty",
    "seed",
    "stop",
}
REMOTE = {
    "temperature",
    "top_p",
    "presence_penalty",
    "frequency_penalty",
    "seed",
    "stop",
    "context_tokens",
    "max_tokens",
}
LOCAL = REMOTE | {"top_k", "min_p", "repeat_penalty", "run_on", "gpu_layers", "thinking"}


def invalid(message):
    raise PythonFailure("invalid_chat_settings", 422, message)


def maximum_context(profile):
    return profile.get("context_tokens") or 4096


def defaults(profile, backend):
    context = min(8192, maximum_context(profile)) if backend == "local" else 8192
    result = dict(
        context_tokens=context,
        max_tokens=min(2048, context // 3),
        temperature=0.7,
        top_p=0.95,
        presence_penalty=0.0,
        frequency_penalty=0.0,
        seed=-1,
        stop=[],
    )
    if backend == "local":
        result.update(top_k=40, min_p=0.05, repeat_penalty=1.0, run_on="auto", gpu_layers=-1)
        name = profile.get("id", "")
        # Publisher non-thinking general-task guidance. Source links are in the report.
        if name.startswith("qwen3.5-"):
            result.update(temperature=0.7, top_p=0.8, top_k=20, min_p=0.0, presence_penalty=1.5)
        if name.startswith("qwen3.6-"):
            result.update(temperature=0.6, top_p=0.95, top_k=20, min_p=0.0)
        if profile.get("thinking_supported"):
            result["thinking"] = "off"
    result.update({k: v for k, v in profile.get("recommended_sampling", {}).items() if k in result})
    return result


def checked_settings(value, profile, backend, base=None):
    if not isinstance(value, dict) or set(value) - (LOCAL if backend == "local" else REMOTE):
        invalid("This backend does not support one of these settings.")
    result = {**(base or defaults(profile, backend)), **deepcopy(value)}
    if "thinking" in value and not profile.get("thinking_supported"):
        invalid("This model template does not expose a thinking switch.")
    for key, lo, hi in [
        ("temperature", 0, 2),
        ("top_p", 0.000001, 1),
        ("min_p", 0, 1),
        ("repeat_penalty", 0, 2),
        ("presence_penalty", -2, 2),
        ("frequency_penalty", -2, 2),
    ]:
        if key in result and (
            type(result[key]) not in (int, float) or not math.isfinite(result[key]) or not lo <= result[key] <= hi
        ):
            invalid(key + " is outside the supported range.")
    for key, lo, hi in [
        ("top_k", 0, 1000),
        ("seed", -1, 2147483647),
        ("context_tokens", 512, maximum_context(profile) if backend == "local" else 9007199254740991),
        ("max_tokens", 1, maximum_context(profile) - 1 if backend == "local" else result["context_tokens"] - 1),
        ("gpu_layers", -1, 65536),
    ]:
        if key in result and (type(result[key]) is not int or not lo <= result[key] <= hi):
            invalid(key + " is outside the supported range.")
    if result["max_tokens"] >= result["context_tokens"]:
        invalid("Output tokens must be fewer than context tokens.")
    if "run_on" in result and result["run_on"] not in {"auto", "cpu", "gpu"}:
        invalid("Choose Auto, GPU or CPU.")
    if "thinking" in result and result["thinking"] not in {"off", "on"}:
        invalid("Choose thinking on or off.")
    if (
        not isinstance(result["stop"], list)
        or len(result["stop"]) > 4
        or any(not isinstance(s, str) or not 1 <= len(s.encode()) <= 128 for s in result["stop"])
    ):
        invalid("Use up to four stop sequences, one per line.")
    return result


def configuration(settings):
    return {k: settings[k] for k in ("context_tokens", "run_on", "gpu_layers")}


def checked_configuration(value, profile):
    if not isinstance(value, dict) or set(value) - {"context_tokens", "run_on", "gpu_layers"}:
        invalid("Choose a bounded context, Auto/GPU/CPU and GPU layer count.")
    return configuration(
        checked_settings(
            {**value, "max_tokens": 1}, {**profile, "context_tokens": profile.get("context_tokens") or 262144}, "local"
        )
    )


def sampling(settings, *, remote=False):
    return {
        k: v
        for k, v in settings.items()
        if k in SAMPLING and not (k == "stop" and not v) and not (remote and k == "seed" and v == -1)
    }


def capture_configuration(service, profile):
    # Another Chat's resident configuration is not this caller's saved policy.
    # Read pinned GGUF facts even while unloaded; unknown is not a 4096 maximum.
    limits = service.host.policy()["limits"]
    p = service.chats._profile(profile)
    context = limits.get("model_context_tokens", 4096)
    if p.get("context_tokens"):
        context = min(context, p["context_tokens"])
    return {
        "context_tokens": context,
        "run_on": {"off": "cpu", "on": "gpu"}.get(limits.get("gpu_use"), "auto"),
        "gpu_layers": limits.get("gpu_layers", -1),
    }


def runtime_plan(service, model, settings):
    from .local_ai import estimate, runtime_profile
    from .gpu import selected_gpu, offload_plan

    ai = service.local_ai.runtime_for(model)
    profile = ai.profile(model)
    host = ai.hardware_view()
    limits = service.host.policy()["limits"]
    gpu = selected_gpu(host, limits.get("gpu_device", -1))
    ready = bool(gpu and gpu.get("available"))
    use = {"cpu": "off", "gpu": "on", "auto": limits.get("gpu_use", "auto")}[settings["run_on"]]
    installed = getattr(ai.owner, "models", {}).get(model, {})
    profile = runtime_profile(profile, installed)
    fit = estimate(
        profile, host, settings["context_tokens"], limits.get("model_slots", 1), use, limits.get("gpu_device", -1)
    )
    plan = offload_plan(profile, fit, gpu, use, settings["gpu_layers"])
    docker = installed.get("placement") == "docker"
    demand = {
        "profile_id": model,
        "configuration": configuration(settings),
        "memory_bytes": plan["ram_bytes"] + (128 << 20 if docker else 0),
        "memory_terms": fit["terms"],
        **({"docker_memory_bytes": plan["ram_bytes"]} if docker else {}),
    }
    from .memory_admission import assessment

    memory = assessment(service, demand)
    loaded = ai.loaded
    wanted = configuration(settings)
    current = (
        loaded.get(
            "configuration",
            {
                "context_tokens": loaded["context_tokens"],
                "run_on": "cpu" if loaded.get("backend") == "CPU" else "auto",
                "gpu_layers": -1,
            },
        )
        if loaded
        else None
    )
    reload = bool(loaded and current != wanted)
    held = bool(
        loaded and (getattr(ai.owner, "hard_pinned", ai.owner.pinned)(model) or any(s["busy"] for s in ai.slots))
    )
    holders = ai.owner.holders(model) if hasattr(ai.owner, "holders") else []
    seconds = round(loaded.get("load_seconds", 0), 1) if loaded else None
    return {
        "fit": fit,
        "memory_bytes": demand["memory_bytes"],
        "memory_assessment": memory,
        "memory_demand": demand,
        "requires_reload": reload,
        "reload_seconds": seconds,
        "notice": f"Requires reloading the model (≈{seconds} s)."
        if reload and seconds
        else "Requires reloading the model; load time has not been measured."
        if reload
        else "Applies from the next message; cannot change mid-generation.",
        "blocked": reload and held,
        "holders": holders,
        "reason": (
            "; ".join(h["message"] + " · Open · " + h["actions"][-1] for h in holders)
            or "An Agent or conversation is generating. Open its run and Stop before changing context or backend."
        )
        if reload and held
        else "",
        "gpu_ready": ready,
        "gpu_reason": (gpu or {}).get("reason") or "No ready GPU. Open Setup → Graphics.",
        "stopping": bool(loaded and loaded.get("state") in {"unknown", "stopping"}),
        "backend": (loaded or {}).get("backend"),
        "offloaded_layers": (loaded or {}).get("offloaded_layers"),
    }
