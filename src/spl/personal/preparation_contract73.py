"""Closed trusted-environment input plan. OCI/physical identities are OUTPUTS."""

import copy
import re
from pathlib import PurePosixPath
from .validation import digest
from .sandbox_adapter12 import BackendError

STEPS = (
    "stage_inputs",
    "create_vm",
    "start_vm",
    "stage_guest",
    "prepare_guest",
    "start_engine",
    "forward_engine",
    "materialize_image",
)
SHA = re.compile("[a-f0-9]{64}")
PLATFORM74 = "lima-2.0.3-vz-ubuntu24.04-arm64-engine27.5.1-api1.47-containerd1.7.36-runc1.3.7"


def checked(plan, *, expected_digest, owner, installation, authority, prefix, profile_digest, generation):
    fields = {
        "schema_version",
        "id",
        "owner_id",
        "installation_id",
        "authority_id",
        "prefix",
        "generation",
        "profile_digest",
        "inputs",
        "steps",
        "limits",
        "platform",
        "artifacts",
        "predecessor_plan",
        "command_cap_ms",
        "max_actions",
    }
    if (
        type(plan) is not dict
        or set(plan) != fields
        or type(plan["schema_version"]) is not int
        or plan["schema_version"] not in {2, 3}
        or digest(plan) != expected_digest
    ):
        raise BackendError("preparation_plan_changed")
    if any(
        plan[k] != v
        for k, v in dict(
            owner_id=owner,
            installation_id=installation,
            authority_id=authority,
            generation=generation,
            profile_digest=profile_digest,
            prefix="task-owned/environment73",
        ).items()
    ):
        raise BackendError("preparation_plan_foreign")
    if (
        type(profile_digest) is not str
        or type(generation) is not str
        or type(plan["id"]) is not str
        or not SHA.fullmatch(profile_digest)
        or not re.fullmatch("[a-zA-Z0-9-]{1,16}", generation)
        or not re.fullmatch("[a-z0-9-]{1,64}", plan["id"])
        or plan["steps"] != list(STEPS)
        or plan["platform"]
        != ("lima-2.0.3-vz-ubuntu24.04-arm64-engine27.5.1-api1.47" if plan["schema_version"] == 2 else PLATFORM74)
    ):
        raise BackendError("preparation_plan_schema")
    if plan["predecessor_plan"] is not None and (
        type(plan["predecessor_plan"]) is not str or not SHA.fullmatch(plan["predecessor_plan"])
    ):
        raise BackendError("preparation_lineage")
    if (
        type(plan["command_cap_ms"]) is not int
        or not 100 <= plan["command_cap_ms"] <= 120000
        or type(plan["max_actions"]) is not int
        or not 8 <= plan["max_actions"] <= 32
    ):
        raise BackendError("preparation_budget")
    l = plan["limits"]
    if (
        type(l) is not dict
        or set(l) != {"memory_bytes", "cpu_millicores", "processes", "disk_bytes", "control_bytes"}
        or any(type(v) is not int or v <= 0 for v in l.values())
        or l["control_bytes"] > l["memory_bytes"]
    ):
        raise BackendError("preparation_limits")
    floors = dict(
        memory_bytes=2560 << 20, cpu_millicores=2000, processes=32, disk_bytes=24 << 30, control_bytes=256 << 20
    )
    if any(l[k] < v for k, v in floors.items()) or plan["max_actions"] < 24:
        raise BackendError("preparation_recipe_underreserved")
    for group in ("inputs", "artifacts"):
        values = plan[group]
        if type(values) is not dict or not 1 <= len(values) <= 128:
            raise BackendError("preparation_input_schema")
        for name, pin in values.items():
            if (
                type(name) is not str
                or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name)
                or type(pin) is not dict
                or set(pin) != {"sha256", "bytes"}
                or type(pin["sha256"]) is not str
                or not SHA.fullmatch(pin["sha256"])
                or type(pin["bytes"]) is not int
                or not 1 <= pin["bytes"] <= 2 << 30
            ):
                raise BackendError("preparation_input_schema")
    if not {
        "lima.yaml",
        "guest_prepare73.py",
        "guest_control73.py",
        "recipe.json",
        "daemon.json",
        "GUEST_LOCK.json",
        "requirements-linux-aarch64.lock",
    } <= set(plan["inputs"]):
        raise BackendError("preparation_recipe_incomplete")
    if generation.startswith(("prep82", "prep83", "prep85")) and (
        generation not in {"prep82a", "prep82b", "prep82c", "prep83a", "prep83b", "prep85a", "prep85b", "prep85c"}
        or not {"engine_profile82.json", "qualification_profile82.py"} <= set(plan["inputs"])
    ):
        raise BackendError("preparation_engine_profile82_missing")
    required = {"lima.tar.gz", "ubuntu.img", "python.tar.gz", "docker-ce.deb", "docker-ce-cli.deb", "sdk.whl"} | (
        {"containerd.deb"} if plan["schema_version"] == 2 else {"containerd.tar.gz", "runc.arm64"}
    )
    if not required <= set(plan["artifacts"]):
        raise BackendError("preparation_artifact_closure")
    if plan["schema_version"] == 3 and not {"runc.arm64.asc", "runc.keyring"} <= set(plan["inputs"]):
        raise BackendError("preparation_signature_inputs_missing")
    return copy.deepcopy(plan)
