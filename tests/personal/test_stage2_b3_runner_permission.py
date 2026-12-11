"""Draft actual minimal-venv worker refusal: not a missing splime_task dependency."""

from uuid import uuid4
import time
from .test_local_python import python_service as python_service, source


def test_unapproved_model_sdk_access_fails_actionably_in_the_real_worker(python_service):
    p = python_service
    p.setup({"operation_id": str(uuid4())})
    f = p.save(
        source(
            source='from splime_task import client\ndef public() -> str:\n    return client.models.generate("Hello")\n'
        )
    )
    f = p.approve(f["id"], {"operation_id": str(uuid4()), "source_digest": f["source_digest"]})
    task = p.run({"operation_id": str(uuid4()), "solution_id": f["id"], "arguments": {}, "timeout_seconds": 20})
    deadline = time.monotonic() + 30
    while task["state"] not in {"succeeded", "failed", "cancelled", "timed_out", "unknown", "interrupted"}:
        assert time.monotonic() < deadline, "Worker did not return a definitive permission refusal"
        time.sleep(0.02)
        task = p.task(task["id"])
    assert task["state"] == "failed" and task["exit_confirmed"], task
    assert "model access" in task["error"]["message"].lower(), task
    assert "Add splime_task to Dependencies" not in task["error"]["message"]
    assert not task.get("model_calls")
    assert not p.service.local_ai.generations
