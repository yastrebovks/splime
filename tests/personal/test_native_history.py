import pytest
from spl.personal.native_history import page
from spl.personal.database import encode
from spl.personal.local_python.service import PythonFailure
from .test_local_python import python_service as python_service


def test_history_pages_ties_kind_status_metadata_and_old_results_without_private_content_search(python_service):
    s = python_service.service
    ids = []
    with s.store.transaction() as conn:
        for i in range(125):
            entity = f"history-{i:03d}"
            ids.append(entity)
            row = {
                "id": entity,
                "kind": "studio",
                "task": "asr.transcribe",
                "profile_id": "whisper-base",
                "profile_title": "Whisper Base",
                "name": "Совещание " + str(i),
                "state": "succeeded" if i % 2 else "partial",
                "created_at": 1000.0,
                "end_confirmed": True,
                "result": {"text": "PRIVATE-CONTENT-DO-NOT-INDEX"},
                "input": {"text": "PRIVATE-INPUT"},
            }
            conn.execute("INSERT INTO task_model_runs VALUES(?,?,?)", (entity, entity, encode(row)))
        conn.execute(
            "INSERT INTO python_tasks VALUES(?,?)",
            (
                "function-history",
                encode(
                    {
                        "id": "function-history",
                        "name": "Saved function",
                        "function": "square",
                        "state": "succeeded",
                        "created_at": 1000.0,
                        "exit_confirmed": True,
                    }
                ),
            ),
        )
    result = page(s, {"limit": "50"})
    seen = [r["id"] for r in result["tasks"]]
    while result["next_cursor"]:
        result = page(s, {"limit": "50", "cursor": result["next_cursor"]})
        seen.extend(r["id"] for r in result["tasks"])
    assert len(seen) == 126 and len(set(seen)) == 126 and seen == sorted(seen, reverse=True)
    assert page(s, {"kind": "function"})["tasks"][0]["function"] == "square"
    assert page(s, {"q": "СОВЕЩАНИЕ 1", "kind": "studio", "status": "partial"})["tasks"]
    assert page(s, {"q": "Whisper", "status": "succeeded"})["tasks"]
    assert page(s, {"q": "history-000"})["tasks"][0]["id"] == "history-000"
    assert not page(s, {"q": "PRIVATE-CONTENT"})["tasks"] and not page(s, {"q": "PRIVATE-INPUT"})["tasks"]
    assert s.task_models.status("history-000")["result"]["text"] == "PRIVATE-CONTENT-DO-NOT-INDEX"
    cursor = page(s, {"limit": "1"})["next_cursor"]
    with pytest.raises(PythonFailure):
        page(s, {"q": "different", "cursor": cursor})
    oldest = page(s, {"sort": "oldest", "limit": 100})
    assert oldest["tasks"][0]["id"] == "function-history"
    assert not page(s, {"q": "missing", "kind": "agent"})["tasks"]


def test_preset_summary_and_search_keep_model_identity_without_decoding_inputs(python_service):
    s = python_service.service
    row = {
        "id": "pinned-run",
        "kind": "preset",
        "name": "Text preset",
        "state": "succeeded",
        "created_at": 2000,
        "snapshot": {
            "config": {"kind": "text"},
            "models": [{"profile": "custom-nemo", "revision": "exact-revision", "placement": "host"}],
            "inputs": {"private": "DO-NOT-INDEX"},
        },
        "steps": [{"result": {"text": "DO-NOT-INDEX"}}],
    }
    with s.store.transaction() as c:
        c.execute("INSERT INTO experience VALUES(?,?)", ("studio-run/pinned-run", encode(row)))
    result = page(s, {"view": "summary", "q": "custom-nemo"})["tasks"][0]
    assert result["model_pins"] == row["snapshot"]["models"] and result["execution_kind"] == "text"
    assert "snapshot" not in result and "steps" not in result
    assert page(s, {"q": "DO-NOT-INDEX", "view": "summary"})["tasks"] == []
