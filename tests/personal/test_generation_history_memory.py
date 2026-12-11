"""Durable historical payloads do not occupy the live admission cache."""

from threading import RLock
from types import SimpleNamespace
import json
import pytest
from spl.personal.local_ai import LocalAI


def runtime(tmp_path):
    r = LocalAI.__new__(LocalAI)
    r.root = tmp_path
    r.lock = RLock()
    r.service = SimpleNamespace()
    r.generations = {}
    r.model_owner = object()
    return r


def test_large_completed_payload_and_identity_survive_compaction_and_late_metadata(tmp_path):
    r = runtime(tmp_path)
    record = {
        "id": "saved",
        "state": "succeeded",
        "request_end_confirmed": True,
        "text": "report " * 100000,
        "vectors": [[0.123] * 1024],
        "diagnostic": {"rendered_prompt": "input " * 100000},
        "model_identity": {"status": "recorded", "profile_revision": "original", "engine": {"release": "pinned"}},
    }
    r.generations["saved"] = record
    r._generation("saved")
    assert len(json.dumps(r.generations["saved"])) < 512
    assert r.generation("saved") == record
    r._generation("saved", process_exit_confirmed=True)
    assert r.generation("saved") == {**record, "process_exit_confirmed": True}
    assert "_history_payload_on_disk" not in (tmp_path / "generation-saved.json").read_text()
    # Restart retains the lifecycle summary, with exact payload still on disk.
    other = runtime(tmp_path)
    other.generations["saved"] = other._history_summary(json.loads((tmp_path / "generation-saved.json").read_text()))
    assert other.generation("saved")["diagnostic"] == record["diagnostic"]
    assert other.generation("saved")["model_identity"] == record["model_identity"]


def test_unconfirmed_end_and_active_payload_are_never_compacted(tmp_path):
    r = runtime(tmp_path)
    for state in ["generating", "unknown", "interrupted"]:
        record = {"id": state, "state": state, "request_end_confirmed": False, "text": "partial", "vectors": [[1.0]]}
        r.generations[state] = record
        r._generation(state)
        assert r.generations[state] == record
        assert "_history_payload_on_disk" not in r.generations[state]


def test_model_api_snapshot_reads_exact_durable_response_not_live_summary(tmp_path):
    from spl.personal.model_api import ModelAPI

    r = runtime(tmp_path)
    r.generations["saved"] = {
        "id": "saved",
        "state": "succeeded",
        "request_end_confirmed": True,
        "text": "Exact final report",
        "model_identity": {"profile_revision": "pinned"},
    }
    r._generation("saved")
    r._members = lambda: [r]
    api = ModelAPI.__new__(ModelAPI)
    api.service = SimpleNamespace(local_ai=r)
    assert api.snapshot({"generation_id": "saved"})["text"] == "Exact final report"
    assert api.snapshot({"generation_id": "saved"})["model_identity"]["profile_revision"] == "pinned"


def test_completed_markers_stay_durable_without_retaining_their_live_graph(tmp_path):
    r = runtime(tmp_path)
    markers = [
        {"id": str(i), "properties": {"actual_model": {"engine": {"release": "pinned"}}, "usage": {"total_tokens": i}}}
        for i in range(24)
    ]
    record = {
        "id": "saved",
        "state": "succeeded",
        "request_end_confirmed": True,
        "text": "Exact response",
        "telemetry_markers_v1": markers,
        "model_identity": {"status": "recorded", "profile_revision": "original"},
    }
    r.generations["saved"] = record
    r._generation("saved")
    assert "telemetry_markers_v1" not in r.generations["saved"]
    assert "model_identity" not in r.generations["saved"]
    assert r.generation("saved") == record
    assert json.loads((tmp_path / "generation-saved.json").read_text()) == record
    r._generation("saved", process_exit_confirmed=True)
    assert "telemetry_markers_v1" not in r.generations["saved"]
    assert r.generation("saved") == {**record, "process_exit_confirmed": True}
    restored = runtime(tmp_path)
    restored.generations["saved"] = restored._history_summary(
        json.loads((tmp_path / "generation-saved.json").read_text())
    )
    assert restored.generation("saved") == {**record, "process_exit_confirmed": True}


def test_active_and_unconfirmed_end_keep_live_markers(tmp_path):
    r = runtime(tmp_path)
    for state, confirmed in [
        ("generating", False),
        ("generating", True),
        ("unknown", False),
        ("interrupted", False),
        ("succeeded", False),
    ]:
        entity = f"{state}-{confirmed}"
        record = {
            "id": entity,
            "state": state,
            "request_end_confirmed": confirmed,
            "telemetry_markers_v1": [{"id": "unconfirmed", "properties": {"status": state}}],
        }
        r.generations[entity] = record
        r._generation(entity)
        assert r.generations[entity] == record
        assert r.generation(entity)["telemetry_markers_v1"] == record["telemetry_markers_v1"]


def test_terminal_lifecycle_index_does_not_scale_with_nested_identity_or_settings(tmp_path):
    from spl.personal.generation_identity import loaded, resolved

    r = runtime(tmp_path)
    profile = {
        "id": "custom",
        "revision": "pinned",
        "files": [{"name": str(i), "sha256": "a" * 64, "bytes": i} for i in range(500)],
    }
    record = {
        "id": "saved",
        "profile_id": profile["id"],
        "state": "succeeded",
        "request_end_confirmed": True,
        "model_identity": loaded(profile, {"release": "exact", "sha256": "b" * 64}, backend="CPU", placement="host"),
        "resolved_model_identity": resolved(profile),
        "effective_configuration": {"extension": list(range(1000))},
        "text": "Exact complete response",
        "queue_timeout_seconds": 123,
        "submitted_monotonic": 456,
    }
    r.generations["saved"] = record
    r._generation("saved")
    assert r.generations["saved"] == {
        "id": "saved",
        "profile_id": "custom",
        "state": "succeeded",
        "request_end_confirmed": True,
        "_history_payload_on_disk": True,
    }
    assert len(json.dumps(r.generations["saved"])) < 256
    assert r.generation("saved") == record
    r._generation("saved", process_exit_confirmed=True, late_metadata={"exact": "kept"})
    expected = {**record, "process_exit_confirmed": True, "late_metadata": {"exact": "kept"}}
    assert r.generation("saved") == expected
    other = runtime(tmp_path)
    other.generations["saved"] = other._history_summary(json.loads((tmp_path / "generation-saved.json").read_text()))
    assert other.generation("saved") == expected
    assert other._generation_record("saved")["queue_timeout_seconds"] == 123
    assert other._generation_record("saved")["submitted_monotonic"] == 456


@pytest.mark.parametrize("loaded_runtime", [False, True])
def test_late_confirmed_end_profile_check_uses_saved_pin_not_legacy_fallback(tmp_path, loaded_runtime):
    from spl.personal.generation_identity import loaded, resolved
    from spl.personal.local_python.service import PythonFailure

    r = runtime(tmp_path)
    profile = {"id": "custom", "revision": "accepted", "files": []}
    record = {
        "id": "saved",
        "profile_id": "custom",
        "state": "cancelled",
        "request_end_confirmed": True,
        "resolved_model_identity": resolved(profile),
        "model_identity": loaded(profile, {"release": "exact"}, backend="CPU", placement="host"),
    }
    (tmp_path / "generation-saved.json").write_text(json.dumps(record))
    r.generations["saved"] = {
        "id": "saved",
        "profile_id": "custom",
        "state": "cancelled",
        "request_end_confirmed": True,
        "_history_payload_on_disk": True,
    }
    changed = {**profile, "revision": "changed"}
    r.profile = lambda _: changed
    r.loaded = {"model_identity": loaded(changed, {"release": "exact"}, backend="CPU", placement="host")}
    with pytest.raises(PythonFailure) as error:
        r._check_generation_profile("saved", loaded=loaded_runtime)
    assert error.value.code == "model_profile_changed"
    assert r.generation("saved") == record
