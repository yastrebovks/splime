"""Launch preferences are admission settings, never operating-system hard caps."""

import platform

from .model_catalog import ModelError


def defaults(limits):
    from .resource_defaults import performance_cores

    cores = performance_cores()
    # Leave the existing 100-millicore preparation owner within the same budget.
    return dict(
        model_cpu_threads=max(1, min(cores, (limits["cpu_millicores"] - 100) // 1000)),
        gpu_use="auto",
        gpu_layers=-1,
        gpu_device=-1,
        model_storage_quota_bytes=64 << 30,
        model_context_tokens=4096,
        model_slots=1,
        model_resident_limit=0,
    )


def preferences(limits):
    return {key: limits.get(key, value) for key, value in defaults(limits).items()}


def resolve(limits, entry):
    settings = preferences(limits)
    accelerator = entry["technical"]["runtime"]["platform"]["accelerator"]
    supports_gpu = accelerator == "metal" and platform.system() == "Darwin"
    if settings["gpu_use"] == "on" and not supports_gpu:
        raise ModelError("gpu_runtime_unsupported")
    layers = settings["gpu_layers"] if supports_gpu and settings["gpu_use"] != "off" else 0
    return dict(
        cpu_threads=settings["model_cpu_threads"],
        gpu_layers=layers,
        gpu_use=settings["gpu_use"],
        memory_kind="shared" if supports_gpu else "system",
    )


def command_arguments(settings):
    return [
        "--threads",
        str(settings["cpu_threads"]),
        "--threads-batch",
        str(settings["cpu_threads"]),
        "--n-gpu-layers",
        str(settings["gpu_layers"]),
    ]
