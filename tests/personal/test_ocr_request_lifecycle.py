"""Per-page OCR processes retain all existing request, pin and END fences."""

from copy import deepcopy
import sys
import time

import pytest
from spl.personal.local_python.service import PythonFailure
from spl.personal.local_python.supervisor import OwnedProcess
from .test_local_python import python_service as python_service
from .test_runtime_recovery import wait_for


@pytest.mark.parametrize("mode", ["idle", "same_fresh_process", "busy", "hard_pin", "end_unknown"])
def test_fresh_request_retires_only_an_idle_proven_process(python_service, monkeypatch, mode):
    owner = python_service.service.local_ai
    runtime = owner.runtime_for("qwen3.5-4b")
    ready = runtime.root / "page-ready"
    process = OwnedProcess(
        runtime.root / "process-page",
        [sys.executable, "-c", f"import time;from pathlib import Path;Path({str(ready)!r}).touch();time.sleep(60)"],
        stop_grace=1,
    )
    wait_for(ready.exists)
    close = process.close
    runtime.server = process
    runtime.loaded = {
        "state": "loaded",
        "profile_id": "qwen3.5-4b",
        "memory_bytes": 32 << 20,
        "threads": 1,
        "last_used": time.monotonic(),
        "idle_seconds": 3600,
        "process_identity": process.identity,
        "context_tokens": 4096,
        "configuration": {"context_tokens": 4096, "run_on": "cpu", "gpu_layers": 0},
    }
    runtime.slots = [{"busy": mode == "busy", "namespace": None}]
    mark = (deepcopy(process.identity), runtime.loaded["last_used"]) if mode == "same_fresh_process" else None
    if mode == "hard_pin":
        monkeypatch.setattr(owner, "hard_pinned", lambda _: True)
    if mode == "end_unknown":
        monkeypatch.setattr(process, "close", lambda **_: False)
    try:
        with runtime.request_lock:
            if mode in {"busy", "hard_pin", "end_unknown"}:
                with pytest.raises(PythonFailure) as caught:
                    runtime._fresh_request_runtime("qwen3.5-4b", mark)
                assert caught.value.code == "resource_wait" and runtime.loaded is not None
                assert not process.ended() and runtime._own_reservation()["memory_bytes"] == 32 << 20
            else:
                assert runtime._fresh_request_runtime("qwen3.5-4b", mark) == mark
                if mode == "idle":
                    assert runtime.loaded is None and process.ended()
                else:
                    assert runtime.loaded is not None and not process.ended()
    finally:
        with runtime.lock:
            runtime.server = runtime.loaded = None
            runtime.slots = []
        assert close(force=True)


def test_ocr_request_mode_is_catalog_bound_and_changes_measurement_identity(python_service, monkeypatch):
    owner = python_service.service.local_ai
    runtime = owner.runtime_for("glm-ocr")
    monkeypatch.setattr(runtime, "_accept", lambda value, *args, **kwargs: value)
    value = {
        "profile_id": "glm-ocr",
        "session_id": "studio:fixture",
        "messages": [{"role": "user", "content": "Read text"}],
        "tools": [],
        "max_tokens": 128,
        "cache": False,
    }
    accepted = runtime.chat(value, task_kind="ocr.document")
    assert accepted["_fresh_runtime"] is True
    _, identity = owner.qualifications.identity("glm-ocr", task="ocr.document")
    assert identity["model"]["task_configuration"]["request_mode"] == "one_shot"
