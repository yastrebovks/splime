"""Bounded data-only recovery of an existing completed Core result. No Popen."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .dispatch_contract import validate_result
from .dispatch_process import process_argv, read_bytes, read_json
from .dispatch_argv import same_argv
from .errors import ErrorCode, PersonalError
from .validation import canonical, digest


def same_process(left: Any, right: Any) -> bool:
    """Compare durable identity, allowing the executable's canonical ps alias.

    macOS ps can replace the venv executable with its framework target after
    startup. All arguments and the nonce must still match exactly.
    """
    a, b = process_argv(left), process_argv(right)
    if a is None or b is None:
        return False
    if not all(left[k] == right[k] for k in ("pid", "pgid", "ppid", "start", "nonce", "boot")):
        return False
    return same_argv(a, b) and left["nonce"] in a and right["nonce"] in b


def completed_result(
    store: Any, registry: Any, admission: Any, d: dict[str, Any], row: dict[str, Any], lease: dict[str, Any]
) -> dict[str, Any]:
    """Called only under host dual-ended fence and current control-writer claim.

    Missing/corrupt evidence raises a typed refusal; callers may persist an
    uncertain observation. Current permission is deliberately not a new start
    authorization. This function neither executes YAML nor publishes artifacts.
    """

    def require(condition: Any) -> None:
        if not condition:
            raise PersonalError(ErrorCode.RESULT_INVALID)

    doc = d["document"]
    task = store.task(d["task_id"])
    profile = store.profile(d["profile_digest"], authorized=False)
    require(row["document"] == doc and row["digest"] == d["digest"] == digest(doc))
    require(doc["task_id"] == task["id"] and doc["attempt_id"] == d["attempt_id"] == row["key"])
    require(doc["context"] == task["context"] and doc["accepted_epoch"] == d["epoch"] == row["accepted_epoch"])
    require(row["run_id"] == d["run_id"] and row["start_permitted"])
    require(profile["core_version_id"] == doc["core_version_id"] and profile["core_sha256"] == doc["core_sha256"])
    require(profile["tool_digest"] == doc["tool_digest"])
    child = row["child_identity"]
    supervisor = row["supervisor_identity"]
    require(process_argv(child) is not None and process_argv(supervisor) is not None)
    require(same_process(child, json.loads(lease["process"])) and same_process(supervisor, json.loads(lease["prep"])))
    run = registry.get_run(d["run_id"])
    require(run["object_version_id"] == doc["core_version_id"])
    require(run["input"].get("kwargs") == doc["arguments"] and not run["input"].get("args"))
    run_dir = Path(run["run_dir"])
    marker = read_json(run_dir / "personal-dispatch.json", 4096)
    require(marker == {"scope_digest": digest(admission.scope), "key": d["attempt_id"], "digest": d["digest"]})
    core = registry.get_object_version(doc["core_version_id"], include_yaml=False)
    require(core["yaml_sha256"] == doc["core_sha256"])
    require(hashlib.sha256(read_bytes(run_dir / "personal-object.yaml", 131072)).hexdigest() == doc["core_sha256"])
    ready = read_json(run_dir / "personal-ready.json")
    require(set(ready) == {"nonce", "attempt_id", "process"})
    require(
        ready["nonce"] == child["nonce"]
        and ready["attempt_id"] == d["attempt_id"]
        and same_process(ready["process"], child)
    )
    start = read_json(run_dir / "personal-start.json")
    require(set(start) == {"nonce", "boot", "monotonic_ns"})
    require(start["nonce"] == child["nonce"] and start["boot"] == child["boot"])
    require(type(start["monotonic_ns"]) is int and 0 < start["monotonic_ns"] <= 2**63 - 1)
    done = read_json(run_dir / "personal-core-done.json")
    require(set(done) == {"nonce", "started", "returncode", "active_ms", "raw_sha256"})
    require(done["nonce"] == child["nonce"] and done["started"] is True)
    require(isinstance(done["raw_sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", done["raw_sha256"]) is not None)
    require(type(done["returncode"]) is int and done["returncode"] == 0)
    require(type(done["active_ms"]) is int and 0 <= done["active_ms"] <= profile["reserved_active_ms"])
    raw_bytes = read_bytes(run_dir / "result.json", profile["max_result_bytes"])
    require(hashlib.sha256(raw_bytes).hexdigest() == done["raw_sha256"])
    raw = read_json(run_dir / "result.json", profile["max_result_bytes"])
    require(set(raw) == {"result", "artifacts"} and raw["artifacts"] == {})
    # Two bounded reads must refer to exactly the same canonical JSON value.
    from .validation import loads

    require(loads(raw_bytes, max_bytes=profile["max_result_bytes"]) == raw)
    validate_result(profile["result_schema"], raw["result"])
    value_bytes = canonical(raw["result"])
    value_hash = hashlib.sha256(value_bytes).hexdigest()
    with store.transaction() as conn:
        published = conn.execute(
            "SELECT a.id FROM artifacts a JOIN artifact_roots r ON r.artifact_id=a.id "
            "WHERE r.kind='task_output' AND r.root_id=? AND a.state='ready' AND a.expected_hash=? ORDER BY a.id",
            (task["id"], value_hash),
        ).fetchall()
    require(len(published) == 1)
    artifact = store.artifact(published[0][0])
    require(store.read_artifact(artifact["id"]) == value_bytes)
    from .task_tools import validate_artifact

    validation = validate_artifact(store, task["id"], raw["result"], artifact)
    return {
        "run_id": d["run_id"],
        "epoch": d["epoch"],
        "status": "succeeded",
        "reason": "validated_result",
        "active_ms": done["active_ms"],
        "returncode": 0,
        "value": raw["result"],
        "artifact": artifact,
        "validation": validation,
        "core_version_id": doc["core_version_id"],
    }
