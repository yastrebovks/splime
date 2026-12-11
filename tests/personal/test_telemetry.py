"""Targeted local invariants; PostgreSQL acceptance is a separate real DB check."""

import json
import threading
from uuid import uuid4

import pytest

from spl.personal.database import Database, encode
from spl.personal.telemetry import Telemetry
from spl.personal.telemetry_generation import marker, reconcile
from spl.personal.validation import new_id
from spl.personal.local_python.service import PythonFailure
from spl.telemetry_contract import TelemetryValidationError, validate_event


@pytest.fixture
def env(tmp_path):
    db = Database(tmp_path.resolve() / "home", *[new_id() for _ in range(3)], reserve_bytes=0)
    t = Telemetry(db, ledger_root=tmp_path.resolve() / "ledger")
    db.telemetry_committed = t.committed
    yield db, t
    t.close()
    db.close()


def test_default_on_without_account_and_future_only_off(env):
    db, t = env
    assert t.status()["enabled"] and not t.status()["explicit"] and t.status()["notice_pending"]
    t.record("personal_started", "process", {"startup": "successful"})
    events = t.preview()["events"]
    assert len(events) == 1
    t.privacy({"enabled": False, "expected_revision": 1})
    assert not t.preview()["events"]
    t.record("personal_started", "off-process", {"startup": "successful"})
    assert not t.preview()["events"]
    assert sum(row["count"] for row in t.status()["counters"]) == 2
    t.privacy({"enabled": True, "expected_revision": 2})
    assert not t.preview()["events"]
    t.record("personal_started", "future-process", {"startup": "successful"})
    assert len(t.preview()["events"]) == 1


def test_committed_transition_atomic_and_no_duplicate_state_poll(env):
    db, t = env
    identity = new_id()
    with pytest.raises(RuntimeError):
        with db.transaction() as c:
            c.execute(
                "INSERT INTO python_tasks VALUES(?,?)",
                (
                    identity,
                    encode(
                        {"state": "queued", "source": "CANARY /private/file", "arguments": {"secret": "PROMPT-CANARY"}}
                    ),
                ),
            )
            raise RuntimeError("crash")
    assert not t.preview()["events"]
    with db.transaction() as c:
        c.execute(
            "INSERT INTO python_tasks VALUES(?,?)",
            (identity, encode({"state": "queued", "arguments": {"secret": "CANARY"}})),
        )
    with db.transaction() as c:
        c.execute(
            "UPDATE python_tasks SET body=? WHERE id=?",
            (encode({"state": "queued", "arguments": {"secret": "other"}}), identity),
        )
    events = t.preview()["events"]
    assert len(events) == 2
    assert {event["event_type"] for event in events} == {"function_call", "request_transition"}
    assert {event["properties"]["status"] for event in events} == {"queued"}
    assert not t.status()["gaps"]
    raw = json.dumps(t.preview())
    assert "CANARY" not in raw and "private/file" not in raw
    with db.transaction() as c:
        c.execute(
            "UPDATE python_tasks SET body=? WHERE id=?",
            (encode({"state": "succeeded", "exit_confirmed": True}), identity),
        )
    assert t.preview()["events"][-1]["properties"]["end_confirmed"] is True


def test_marker_json_crash_reconciliation_and_private_identity(env):
    db, t = env
    g = {
        "id": new_id(),
        "state": "succeeded",
        "profile_id": "/private/SECRET.gguf",
        "model_identity": {
            "status": "recorded",
            "origin": "import",
            "profile_id": "/private/SECRET.gguf",
            "artifacts": [{"sha256": "f" * 64}],
        },
        "request_end_confirmed": True,
        "usage_confirmed": True,
        "input_tokens": 10,
        "output_tokens": 20,
        "prompt": "SECRET",
        "response": "SECRET",
    }
    marker(g, t)
    saved = json.loads(json.dumps(g))
    reconcile(saved, t)
    reconcile(saved, t)
    assert len(t.preview()["events"]) == 2
    event = next(e for e in t.preview()["events"] if e["event_type"] == "generation_transition")
    assert event["properties"]["usage"]["total_tokens"] == 30
    assert event["properties"]["actual_model"]["pseudonym"]
    assert "SECRET" not in json.dumps(event) and "f" * 64 not in json.dumps(event)
    assert "not_collected" == t.status()["coverage"]["history_before_capture"]


def test_startup_replays_durable_generation_markers_one_at_a_time_and_acks_once(env, tmp_path):
    from threading import RLock
    from types import SimpleNamespace
    from spl.personal.local_ai import LocalAI
    from spl.personal.local_service import _reconcile_generation_history
    from spl.personal.native_inference import NativeInference

    db, t = env
    owner = LocalAI.__new__(LocalAI)
    owner.root = tmp_path / "generations"
    owner.root.mkdir()
    owner.lock = RLock()
    owner.generations = {}
    owner.service = SimpleNamespace()
    records = []
    for _ in range(2):
        record = {
            "id": new_id(),
            "state": "succeeded",
            "request_end_confirmed": True,
            "usage_confirmed": True,
            "input_tokens": 10,
            "output_tokens": 20,
            "text": "Private durable response",
            "model_identity": {"status": "unknown"},
        }
        marker(record, t)
        (owner.root / ("generation-" + record["id"] + ".json")).write_text(json.dumps(record))
        # The process lost its ACK after persisting END. The recovered live
        # lifecycle cache need not retain markers or response payloads.
        owner.generations[record["id"]] = {
            k: v for k, v in LocalAI._history_summary(record).items() if k != "telemetry_markers_v1"
        }
        records.append(record)
    assert not t.preview()["events"]
    loaded = []
    read = owner.generation

    def read_next(entity):
        if loaded:
            previous = next(record for record in records if record["id"] == loaded[-1])
            with db.transaction() as c:
                assert all(
                    c.execute("SELECT 1 FROM telemetry_markers WHERE marker=?", ("json:" + item["id"],)).fetchone()
                    for item in previous["telemetry_markers_v1"]
                )
        loaded.append(entity)
        return read(entity)

    owner.generation = read_next
    _reconcile_generation_history(owner, t)
    assert loaded == [record["id"] for record in records]
    assert len(t.preview()["events"]) == 4
    first_events = t.preview()["events"]
    first_counters = t.status()["counters"]
    _reconcile_generation_history(owner, t)
    assert t.preview()["events"] == first_events and t.status()["counters"] == first_counters
    assert all("telemetry_markers_v1" not in saved for saved in owner.generations.values())
    assert all(read(record["id"]) == record for record in records)
    # The same startup path continues to accept the legacy owner's public
    # generation reader without requiring a LocalAI cache implementation.
    legacy = NativeInference.__new__(NativeInference)
    legacy.lock = RLock()
    legacy.generations = {records[0]["id"]: records[0]}
    _reconcile_generation_history(legacy, t)
    assert t.preview()["events"] == first_events and t.status()["counters"] == first_counters


def test_strict_canary_unknown_field_and_private_hash(env):
    db, t = env
    t.record("personal_started", "p", {"startup": "successful"})
    event = t.preview()["events"][0]
    for changed in (
        {**event, "prompt": "CANARY"},
        {**event, "properties": {"startup": "successful", "path": "CANARY"}},
    ):
        with pytest.raises(TelemetryValidationError):
            validate_event(changed)
    event["event_type"] = "generation_transition"
    event["properties"] = {
        "role": "generation",
        "status": "succeeded",
        "modality": "text",
        "actual_model": {"scope": "private", "revision": "f" * 64},
    }
    with pytest.raises(TelemetryValidationError):
        validate_event(event)


def test_bounded_queue_failure_preserves_main_operation(env, monkeypatch):
    import spl.personal.telemetry as module

    db, t = env
    monkeypatch.setattr(module, "MAX_QUEUE_EVENTS", 1)
    for i in range(3):
        with db.transaction() as c:
            c.execute("INSERT INTO python_tasks VALUES(?,?)", (new_id(), encode({"state": "queued"})))
    assert t.status()["delivery"]["pending_count"] == 1
    # Three standalone requests each have a root and a Function-call fact.
    assert next(g for g in t.status()["gaps"] if g["reason"] == "overflow")["count"] == 5
    with db.transaction() as c:
        assert c.execute("SELECT count(*) FROM python_tasks").fetchone()[0] == 3


def test_no_idle_exporter_or_probe(env):
    db, t = env
    before = set(threading.enumerate())
    t.kick()
    assert t.worker is None
    assert before == set(threading.enumerate())
    t.privacy({"enabled": False, "expected_revision": 1})
    assert t.worker is None


@pytest.mark.parametrize("enabled,expected_delivery", [(True, "pending"), (False, "disabled")])
def test_configuring_collector_preserves_sharing_and_disabled_delivery(env, enabled, expected_delivery):
    _, t = env
    if not enabled:
        t.privacy({"enabled": False, "expected_revision": t.status()["revision"]})
    before = t.status()
    configured = t.configure({"collector_origin": "https://collector.example"})
    assert configured["collector_origin"] == "https://collector.example"
    assert configured["delivery"]["state"] == expected_delivery
    assert {key: configured[key] for key in ("enabled", "explicit", "revision", "privacy_epoch")} == {
        key: before[key] for key in ("enabled", "explicit", "revision", "privacy_epoch")
    }
    assert configured["delivery"]["pending_count"] == 0 and t.worker is None
    assert not t.credentials


@pytest.mark.parametrize("delivery_state,expected", [("pending", "disabled"), ("needs_attention", "needs_attention")])
def test_restart_repairs_only_legacy_off_pending_and_preserves_policy(env, delivery_state, expected):
    db, t = env
    t.privacy({"enabled": False, "expected_revision": t.status()["revision"]})
    with db.transaction() as c:
        saved = t._read(c)
        saved.update(delivery_state=delivery_state, delivery_reason="preserved_reason", fenced=True)
        t._write(c, saved)
    t.close()
    restarted = Telemetry(db, ledger_root=t.ledger_root)
    try:
        with db.transaction() as c:
            actual = restarted._read(c)
        assert actual == {**saved, "delivery_state": expected}
        assert restarted.status()["enabled"] is False
        assert restarted.status()["delivery"]["pending_count"] == 0 and restarted.worker is None
    finally:
        restarted.close()


def test_old_on_snapshot_does_not_override_external_off(env):
    db, t = env
    with db.transaction() as c:
        old = t._read(c)
    t.privacy({"enabled": False, "expected_revision": 1})
    t.close()
    with db.transaction() as c:
        t._write(c, old)
    t2 = Telemetry(db, ledger_root=t.ledger_root)
    try:
        assert t2.status()["enabled"] is False and t2.status()["explicit"] is True
    finally:
        t2.close()


def test_cloned_home_fenced_and_explicit_reset_keeps_off(env, tmp_path):
    db, t = env
    ids = (db.installation_id, db.project_id, db.owner_id)
    with db.transaction() as c:
        state = t._read(c)
    other = Database(tmp_path.resolve() / "copy", *ids, reserve_bytes=0)
    with other.transaction() as c:
        t._write(c, state)
    clone = Telemetry(other, ledger_root=t.ledger_root)
    try:
        assert clone.status()["fenced"] and not clone.status()["enabled"]
        with pytest.raises(PythonFailure, match="producer_fenced"):
            clone.privacy({"enabled": True, "expected_revision": clone.status()["revision"]})
        clone.reset({"expected_revision": clone.status()["revision"]})
        assert not clone.status()["fenced"] and not clone.status()["enabled"]
        with other.transaction() as c:
            assert clone._read(c)["telemetry_installation_id"] != state["telemetry_installation_id"]
    finally:
        clone.close()
        other.close()


def test_generation_usage_not_parent_aggregate(env):
    db, t = env
    parent = {
        "id": new_id(),
        "state": "succeeded",
        "end_confirmed": True,
        "root_run_id": new_id(),
        "usage": {"tokens": 99999},
    }
    with db.transaction() as c:
        c.execute("INSERT INTO agent_runs VALUES(?,?)", (parent["id"], encode(parent)))
    event = t.preview()["events"][0]
    assert "usage" not in event["properties"] and "99999" not in json.dumps(event)
    # Repeated END confirmation is one logical successful milestone.
    t.record("request_transition", parent["id"], event["properties"])
    counters = t.status()["counters"]
    assert next(r for r in counters if r["status"] == "succeeded")["count"] == 1


def test_unified_memory_single_pool(env):
    db, t = env
    t.record("personal_started", "p", {"startup": "successful"})
    event = t.preview()["events"][0]
    event["event_type"] = "hardware_snapshot"
    event["properties"] = {
        "snapshot_id": str(uuid4()),
        "measured_at": event["occurred_at"],
        "source": "existing_measurement",
        "scope": "host",
        "os": "macos",
        "arch": "arm64",
        "reason": None,
        "ram_bytes": 128 * 2**30,
        "unified_bytes": 128 * 2**30,
        "dedicated_gpu_bytes": [],
    }
    validate_event(event)
    event["properties"]["dedicated_gpu_bytes"] = [128 * 2**30]
    with pytest.raises(TelemetryValidationError):
        validate_event(event)


def test_revisions_count_separately_and_import_origin(env):
    db, t = env
    family = new_id()
    with t.creation_origin("import"):
        with db.transaction() as c:
            for _ in range(2):
                c.execute("INSERT INTO agent_versions VALUES(?,?,?,?)", (new_id(), family, new_id(), encode({})))
    counts = t.status()["counters"]
    assert next(r for r in counts if r["event_type"] == "entity_created")["count"] == 1
    assert next(r for r in counts if r["event_type"] == "entity_revision_created")["count"] == 2
    assert all(e["properties"]["origin"] == "import" for e in t.preview()["events"])


def test_legacy_personal_receipts_off_and_epoch_queue_fence(env, monkeypatch):
    import spl.embedded as embedded
    from spl.personal.telemetry import private_json

    db, t = env
    path = db.home / "telemetry-receipts-policy.json"
    monkeypatch.setenv("SPL_PERSONAL_TELEMETRY_POLICY", str(path))
    assert embedded._run_receipts_enabled(None)
    old = embedded._personal_receipt_policy()[1]
    t.privacy({"enabled": False, "expected_revision": 1})
    assert not embedded._run_receipts_enabled(True)
    t.privacy({"enabled": True, "expected_revision": 2})
    assert embedded._personal_receipt_policy()[1] != old
    assert embedded._run_receipts_enabled(None)
    private_json(path, {"enabled": False, "privacy_epoch": "next"})
    assert not embedded._run_receipts_enabled(None)


def test_telemetry_channel_depth_budget_not_product_budget(env):
    _, t = env
    t.record("personal_started", "p", {"startup": "successful"})
    event = t.preview()["events"][0]
    deep = {}
    cursor = deep
    for _ in range(30):
        cursor["nest"] = {}
        cursor = cursor["nest"]
    event["extra"] = deep
    with pytest.raises(TelemetryValidationError):
        validate_event(event)


def test_analytics_validation_failure_records_gap_and_keeps_main_mutation(env):
    db, t = env
    identity = new_id()
    with db.transaction() as c:
        c.execute("INSERT INTO python_tasks VALUES(?,?)", (identity, encode({"state": "queued"})))
        t.record("personal_started", "bad", {"startup": "successful", "secret": "CANARY"}, conn=c)
    with db.transaction() as c:
        assert c.execute("SELECT 1 FROM python_tasks WHERE id=?", (identity,)).fetchone()
    assert next(g for g in t.status()["gaps"] if g["reason"] == "invalid")["count"] == 1
    assert "CANARY" not in json.dumps(t.preview())


def test_function_child_and_standalone_root_and_late_end(env):
    db, t = env
    child = new_id()
    root = new_id()
    standalone = new_id()
    with db.transaction() as c:
        c.execute(
            "INSERT INTO python_tasks VALUES(?,?)",
            (child, encode({"state": "succeeded", "agent_run_id": root, "root_run_id": root, "exit_confirmed": False})),
        )
        c.execute(
            "INSERT INTO python_tasks VALUES(?,?)",
            (standalone, encode({"state": "succeeded", "exit_confirmed": False})),
        )
    events = t.preview()["events"]
    assert len([e for e in events if e["event_type"] == "request_transition"]) == 1
    assert len([e for e in events if e["event_type"] == "function_call"]) == 2
    with db.transaction() as c:
        c.execute(
            "UPDATE python_tasks SET body=? WHERE id=?",
            (encode({"state": "succeeded", "exit_confirmed": True}), standalone),
        )
    counts = {(r["event_type"], r["status"]): r["count"] for r in t.status()["counters"]}
    assert counts["function_call", "succeeded"] == 2 and counts["request_transition", "succeeded"] == 1
    assert counts["function_call", "end_confirmed"] == 1 and counts["request_transition", "end_confirmed"] == 1
    assert not t.status()["gaps"]


def test_task_wrapper_has_one_root_and_only_actual_generation(env):
    db, t = env
    wrapper = new_id()
    image = new_id()
    base = {"task": "ocr.document", "state": "queued", "dispatched": False, "end_confirmed": False}
    with db.transaction() as c:
        c.execute("INSERT INTO task_model_runs VALUES(?,?,?)", (wrapper, new_id(), encode(base)))
        c.execute(
            "UPDATE task_model_runs SET body=? WHERE id=?",
            (
                encode(
                    {**base, "state": "succeeded", "dispatched": True, "generation_id": new_id(), "end_confirmed": True}
                ),
                wrapper,
            ),
        )
        c.execute(
            "INSERT INTO task_model_runs VALUES(?,?,?)", (image, new_id(), encode({**base, "task": "image.generate"}))
        )
        c.execute(
            "UPDATE task_model_runs SET body=? WHERE id=?",
            (
                encode(
                    {
                        **base,
                        "task": "image.generate",
                        "state": "succeeded",
                        "dispatched": True,
                        "end_confirmed": True,
                        "result": {"images": [{"private": "CANARY"}]},
                    }
                ),
                image,
            ),
        )
    events = t.preview()["events"]
    generations = [e for e in events if e["event_type"] == "generation_transition"]
    assert len(generations) == 1 and generations[0]["properties"]["usage"]["images"] == 1
    assert "CANARY" not in json.dumps(events)
    assert not t.status()["gaps"]


def test_capture_overflow_exact_boundary(env):
    db, t = env
    # Pause flushing within one genuine transaction to reach the channel boundary.
    capture = db.telemetry_capture
    db.telemetry_capture = None
    try:
        with db.transaction() as c:
            for _ in range(513):
                c.execute("INSERT INTO python_tasks VALUES(?,?)", (new_id(), encode({"state": "queued"})))
            assert c.execute("SELECT count(*) FROM telemetry_capture").fetchone()[0] == 1024
            assert c.execute("SELECT count FROM telemetry_gaps WHERE reason='capture_overflow'").fetchone()[0] == 2
            assert c.execute("SELECT count(*) FROM python_tasks").fetchone()[0] == 513
    finally:
        db.telemetry_capture = capture
    with db.transaction():
        pass
    assert t.status()["delivery"]["pending_count"] == 1024


def test_chat_turns_are_requests_not_container_or_token_updates(env):
    db, t = env
    chat = new_id()
    message = new_id()
    saved = {"id": chat, "messages": []}
    with db.transaction() as c:
        c.execute("INSERT INTO chats VALUES(?,?)", (chat, encode(saved)))
    saved["messages"] = [
        {"id": new_id(), "role": "user", "content": "PROMPT-CANARY"},
        {"id": message, "role": "assistant", "state": "queued", "content": ""},
    ]
    with db.transaction() as c:
        c.execute("UPDATE chats SET body=? WHERE id=?", (encode(saved), chat))
    saved["messages"][-1]["content"] = "SECRET streamed fragment"
    with db.transaction() as c:
        c.execute("UPDATE chats SET body=? WHERE id=?", (encode(saved), chat))
    events = t.preview()["events"]
    assert len(events) == 1
    assert events[0]["source"] == "chat" and events[0]["properties"]["role"] == "root"
    assert "CANARY" not in json.dumps(events) and "fragment" not in json.dumps(events)
    saved["messages"][-1].update(state="succeeded", end_confirmed=True)
    with db.transaction() as c:
        c.execute("UPDATE chats SET body=? WHERE id=?", (encode(saved), chat))
    assert t.preview()["events"][-1]["properties"]["end_confirmed"] is True
    assert not t.status()["gaps"]


def test_generation_frozen_technical_settings_and_confirmed_usage_without_end(env):
    db, t = env
    g = {
        "id": new_id(),
        "state": "unknown",
        "native_dispatch_started": True,
        "request_end_confirmed": False,
        "model_identity": {
            "status": "recorded",
            "origin": "catalog",
            "profile_id": "qwen3.6-35b-a3b",
            "profile_revision": "a" * 40,
            "technical_facts": {"family": "qwen3.6", "quantization": "Q4_K_M"},
            "engine": {"id": "llama.cpp", "backend": "Metal", "runtime_sha256": "b" * 64},
        },
        "requested_configuration": {"context_tokens": 16384, "max_output_tokens": 2048, "thinking": "off"},
        "effective_configuration": {"context_tokens": 16384, "max_output_tokens": 2048, "thinking": "off"},
        "usage_confirmed": True,
        "input_tokens": 11,
        "output_tokens": 7,
        "offloaded_layers": 41,
        "runtime_concurrency": 1,
    }
    marker(g, t)
    reconcile(g, t)
    event = next(e for e in t.preview()["events"] if e["event_type"] == "generation_transition")
    actual = event["properties"]["actual_model"]
    assert actual["backend"] == "metal" and actual["architecture"] == "qwen" and actual["quantization"] == "Q4_K_M"
    assert actual["offload_layers"] == 41 and actual["concurrency"] == 1
    assert event["properties"]["usage"]["total_tokens"] == 18
    assert event["properties"]["end_confirmed"] is False
    assert not t.status()["gaps"]


def test_analytics_only_constraint_failure_is_gap_not_primary_rollback(env):
    db, t = env
    with db.transaction() as c:
        c.execute(
            "CREATE TRIGGER damaged_analytics BEFORE INSERT ON telemetry_outbox BEGIN SELECT RAISE(ABORT,'ANALYTICS-ONLY-CANARY'); END"
        )
    identity = new_id()
    with db.transaction() as c:
        c.execute("INSERT INTO python_tasks VALUES(?,?)", (identity, encode({"state": "queued"})))
    with db.transaction() as c:
        assert c.execute("SELECT id FROM python_tasks WHERE id=?", (identity,)).fetchone()
    assert t.status()["gaps"][0]["reason"] == "storage" and t.status()["gaps"][0]["count"] == 2
    assert not t.preview()["events"]
    assert "CANARY" not in json.dumps(t.export_local())
    # A constraint on primary work is still an error and rolls back.
    from spl.personal import PersonalError, ErrorCode

    with pytest.raises(PersonalError) as error:
        with db.transaction() as c:
            c.execute("INSERT INTO python_tasks VALUES(?,?)", (identity, encode({"state": "queued"})))
    assert error.value.code == ErrorCode.STORAGE_IO
