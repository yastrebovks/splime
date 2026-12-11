"""Only positive exact native END retires recovered queue capacity; no replay."""

import json
import sys
import time
from uuid import uuid4
from .test_local_python import python_service as python_service
from spl.personal.local_ai import LocalAI
from spl.personal.local_python.supervisor import OwnedProcess


def record(root, identity=None, *, dispatched=True):
    value = {
        "id": str(uuid4()),
        "state": "generating" if dispatched else "queued",
        "profile_id": "qwen3.5-4b",
        "created_at": time.time(),
        "request_end_confirmed": False,
        "native_dispatch_started": dispatched,
    }
    if identity:
        value["process_identity"] = identity
    (root / ("generation-" + value["id"] + ".json")).write_text(json.dumps(value))
    return value["id"]


def test_recovered_never_dispatched_request_has_positive_end_without_replay(python_service):
    s = python_service.service
    entity = record(s.local_ai.root, dispatched=False)
    recovered = LocalAI(s)
    try:
        g = recovered.generation(entity)
        assert g["state"] == "interrupted" and g["request_end_confirmed"] and not g["native_dispatch_started"]
        assert not recovered.threads and recovered.reservation()["memory_bytes"] == 0
    finally:
        recovered.close()


def test_recovered_dispatched_request_needs_matching_process_end(python_service):
    s = python_service.service
    root = s.local_ai.root
    process = OwnedProcess(
        root / "process-b6-recovery", [sys.executable, "-c", "import time;time.sleep(60)"], timeout=90
    )
    checkpoint = {
        "state": "loaded",
        "profile_id": "qwen3.5-4b",
        "memory_bytes": 3 << 30,
        "threads": 4,
        "process_identity": process.identity,
        "process_directory": str(process.directory),
        "exit_confirmed": False,
    }
    (root / "runtime.json").write_text(json.dumps(checkpoint))
    exact = record(root, process.identity)
    different = record(root, {**process.identity, "started_at": process.identity["started_at"] - 100})
    missing = record(root)
    recovered = LocalAI(s)
    try:
        assert not recovered.generation(exact)["request_end_confirmed"]
        assert recovered.reservation()["memory_bytes"] == 3 << 30
        assert process.close()
        deadline = time.monotonic() + 3
        while not recovered.runtime()["exit_confirmed"] and time.monotonic() < deadline:
            time.sleep(0.025)
        assert recovered.runtime()["exit_confirmed"]
        g = recovered.generation(exact)
        assert g["state"] == "interrupted" and g["request_end_confirmed"] and g["process_exit_confirmed"]
        assert not recovered.generation(different)["request_end_confirmed"]
        assert not recovered.generation(missing)["request_end_confirmed"]
        assert not recovered.threads
    finally:
        recovered.close()
        assert process.close()
