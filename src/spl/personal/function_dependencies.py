"""Reviewable native-environment dependency resolution, never code approval."""

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from packaging.requirements import Requirement

from .local_python.environment import write_json
from .local_python.service import PythonFailure, operation_id
from .registry_functions import execution_digest
from .validation import digest


def prepare(functions, entity, value):
    functions.python._mutation()
    if set(value) != {"operation_id"}:
        raise PythonFailure("invalid_schema", 400, "Provide an operation ID.")
    operation_id(value["operation_id"])
    saved = functions.get(entity)
    if saved["state"] != "approved" or saved["provenance"] != "owner":
        raise PythonFailure(
            "approval_required", 403, "Approve the original Function before resolving its worker dependencies."
        )
    path = functions.store.home / ("dependency-lock-" + value["operation_id"] + ".json")
    if path.exists():
        prior = json.loads(path.read_text())
        if prior["function_id"] != entity or prior["execution_digest"] != execution_digest(saved):
            raise PythonFailure("idempotency_conflict", 409, "This resolution ID belongs to another Function.")
        return prior
    environment = functions.python.environment.status()
    uv = shutil.which("uv")
    if not uv or environment["state"] != "ready":
        raise PythonFailure(
            "dependency_resolver_unavailable", 409, "Set up Python and install uv to resolve a worker dependency lock."
        )
    with tempfile.TemporaryDirectory(prefix="function-lock-", dir=functions.python.environment.root) as temporary:
        root = Path(temporary)
        requirements = root / "requirements.in"
        requirements.write_text("\n".join([*saved["dependencies"], "jsonschema==4.26.0"]) + "\n")
        output = root / "requirements.txt"
        try:
            subprocess.run(
                [
                    uv,
                    "pip",
                    "compile",
                    "--python",
                    environment["python"],
                    "--no-header",
                    "--no-annotate",
                    "--output-file",
                    str(output),
                    str(requirements),
                ],
                capture_output=True,
                timeout=90,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise PythonFailure(
                "dependency_resolution_failed",
                422,
                "uv could not resolve this Function for the prepared Python environment. Review dependency constraints and network access.",
            ) from exc
        dependencies = [
            line.strip()
            for line in output.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
    if len(dependencies) > 32:
        raise PythonFailure(
            "dependency_lock_too_large", 422, "The resolved lock exceeds the current 32-package Function limit."
        )
    for line in dependencies:
        parsed = Requirement(line)
        specs = list(parsed.specifier)
        if (
            parsed.url
            or parsed.marker
            or parsed.extras
            or len(specs) != 1
            or specs[0].operator != "=="
            or "*" in specs[0].version
        ):
            raise PythonFailure(
                "dependency_lock_unsupported",
                422,
                "The resolved worker lock must contain exact PyPI pins without markers or extras.",
            )
    plan = {
        "id": value["operation_id"],
        "function_id": entity,
        "execution_digest": execution_digest(saved),
        "dependencies": dependencies,
        "python_version": environment["version"],
        "expires_at": time.time() + 86400,
        "notice": "Resolved for this Python environment. Confirming creates an unapproved version; review and approve its code and exact lock before export.",
    }
    plan["lock_digest"] = digest(plan)
    write_json(path, plan)
    path.chmod(0o600)
    return plan


def confirm(functions, entity, value):
    functions.python._mutation()
    if set(value) != {"operation_id", "plan_id", "lock_digest"}:
        raise PythonFailure("invalid_schema", 400, "Confirm the plan ID and exact lock digest.")
    operation_id(value["operation_id"])
    operation_id(value["plan_id"])
    path = functions.store.home / ("dependency-lock-" + value["plan_id"] + ".json")
    if not path.is_file():
        raise PythonFailure("dependency_lock_missing", 404, "Resolve the dependencies before confirming a lock.")
    plan = json.loads(path.read_text())
    saved = functions.get(entity)
    if (
        plan["function_id"] != entity
        or plan["execution_digest"] != execution_digest(saved)
        or plan["lock_digest"] != value["lock_digest"]
        or digest({k: v for k, v in plan.items() if k != "lock_digest"}) != plan["lock_digest"]
        or plan["expires_at"] <= time.time()
        or saved["state"] != "approved"
    ):
        raise PythonFailure(
            "dependency_lock_changed",
            409,
            "The Function or lock changed, expired or lost approval. Resolve and review it again.",
        )
    request = {k: saved[k] for k in ("source", "filename", "entrypoint", "name", "provenance")}
    return functions.python.save(
        {**request, "operation_id": value["operation_id"], "dependencies": plan["dependencies"]},
        function_id=saved["function_id"],
    )
