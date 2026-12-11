from .test_local_python import python_service as python_service
from spl.personal.model_qualification import Qualifications
from spl.personal.validation import new_id, digest
from types import SimpleNamespace
import time
import json
import gc
import tracemalloc


def test_new_home_reads_only_exact_successful_qualification(python_service, tmp_path):
    ai = python_service.service.local_ai
    ai.cache = tmp_path / "cache"
    ai.cache.mkdir()
    q = Qualifications(ai)
    entity = new_id()
    key, _ = q.identity("qwen3.5-4b")
    q.jobs[entity] = {
        "id": entity,
        "revision": 0,
        "profile_id": "qwen3.5-4b",
        "created_at": time.time(),
        "identity_digest": key,
        "state": "checking",
        "end_confirmed": False,
        "status": None,
    }
    q._update(entity, state="succeeded", end_confirmed=True, status="Runs well", metrics={"ttft_seconds": 0.2})
    other = SimpleNamespace(
        **{
            k: getattr(ai, k)
            for k in ["cache", "lock", "profile", "service", "snapshot", "resident_limit", "hardware_view"]
        }
    )
    other.root = tmp_path / "other-home"
    other.root.mkdir()
    shared = Qualifications(other).summary("qwen3.5-4b")
    assert shared and shared["id"] == entity and not shared["stale"] and shared["shared_on_computer"]
    limits = {**ai.service.host.policy()["limits"], "model_context_tokens": 32768}
    assert Qualifications(other).summary("qwen3.5-4b", limits=limits) is None


def test_legacy_shared_measurements_keep_latest_exact_match_without_retaining_checks(
    python_service, tmp_path, monkeypatch
):
    ai = python_service.service.local_ai
    ai.cache = tmp_path / "cache"
    ai.cache.mkdir()
    other = SimpleNamespace(
        **{
            k: getattr(ai, k)
            for k in ["cache", "lock", "profile", "service", "snapshot", "resident_limit", "hardware_view"]
        }
    )
    other.root = tmp_path / "other-home"
    other.root.mkdir()
    q = Qualifications(other)
    current, identity = q.identity("qwen3.5-4b")
    monkeypatch.setattr(q, "identity", lambda *args, **kwargs: (current, identity))
    record = {
        "state": "succeeded",
        "end_confirmed": True,
        "status": "Runs well",
        "task": None,
        "hardware_fingerprint": digest(identity["hardware"]),
        "runtime": {**identity["runtime"], "old_extra": True},
        "model_identity": identity["model"],
        "configuration": {**identity["configuration"], "old_pool_ceiling": 10},
        "checks": "x" * (1 << 20),
    }

    def write(n):
        (q.shared / (str(n) + ".json")).write_text(
            json.dumps({**record, "id": new_id(), "created_at": n, "metrics": {"version": n}})
        )

    for n in range(3):
        write(n)
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        found = q.summary("qwen3.5-4b")
        assert found["metrics"]["version"] == 2 and found["checks"] == record["checks"]
        del found
        gc.collect()
        assert tracemalloc.get_traced_memory()[0] - before < 256000, "Catalog retained full historical check payloads"
    finally:
        if not tracing:
            tracemalloc.stop()
    write(4)
    assert q.summary("qwen3.5-4b")["metrics"]["version"] == 4
    changed = {**identity, "configuration": {**identity["configuration"], "model_context_tokens": 32768}}
    monkeypatch.setattr(q, "identity", lambda *args, **kwargs: (current + "changed", changed))
    assert q.summary("qwen3.5-4b") is None
