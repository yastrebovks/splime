import pytest
from spl.personal.database import encode
from spl.personal.function_tasks import list_tasks
from spl.personal.native_history import page
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from .test_local_python import python_service as python_service
from .test_chat_ui2 import js


def test_history_summary_keeps_metadata_and_full_addressed_result(python_service, monkeypatch):
    s = python_service.service
    marker = "PRIVATE LARGE RESULT " * 10000
    row = {
        "id": "summary-studio",
        "task": "asr.transcribe",
        "profile_id": "whisper-base",
        "name": "A saved transcript",
        "state": "succeeded",
        "created_at": 1000,
        "end_confirmed": True,
        "input": {"text": marker},
        "result": {"text": marker},
    }
    with s.store.transaction() as conn:
        conn.execute("INSERT INTO task_model_runs VALUES(?,?,?)", (row["id"], row["id"], encode(row)))
    import spl.personal.native_history as history

    original = history.decode

    def metadata_only(raw):
        assert marker not in raw
        return original(raw)

    monkeypatch.setattr(history, "decode", metadata_only)
    summary = page(s, {"view": "summary", "q": "summary-studio"})["tasks"][0]
    assert summary["name"] == row["name"] and summary["end_confirmed"]
    assert "result" not in summary and "input" not in summary
    monkeypatch.setattr(history, "decode", original)
    assert page(s, {"q": "summary-studio"})["tasks"][0]["result"] == row["result"]
    assert s.task_models.status(row["id"])["input"] == row["input"]
    with pytest.raises(PythonFailure):
        page(s, {"view": "unknown"})


def test_home_summary_does_not_read_full_histories_or_resolve_agent_media(python_service, monkeypatch):
    s = python_service.service
    row = {
        "id": new_id(),
        "name": "Saved function",
        "function": "notes",
        "engine": "native",
        "state": "succeeded",
        "created_at": 1000,
        "exit_confirmed": True,
        "arguments": {"transcript": "private " * 10000},
        "result": {"notes": "private " * 10000},
        "limit_reason": {"kind": "function_budget"},
    }
    with s.store.transaction() as conn:
        conn.execute("INSERT INTO python_tasks VALUES(?,?)", (row["id"], encode(row)))
    agent = {
        "id": new_id(),
        "name": "Waiting Agent",
        "kind": "agent",
        "engine": "agent",
        "state": "waiting_for_answer",
        "created_at": 1000,
        "parent_run_id": None,
        "revision": 3,
        "usage": {"tokens": 13},
        "allocation": {"tokens": 4},
        "budgets": {"tokens": 100},
        "pending": {
            "kind": "question",
            "id": "question",
            "digest": "pinned",
            "question": "Which colour?",
            "options": ["Blue"],
        },
        "trace": [{"private": "secret " * 10000}],
        "pinned": {"private": "secret " * 10000},
        "messages": [],
    }
    with s.store.transaction() as conn:
        conn.execute("INSERT INTO agent_runs(id,body) VALUES(?,?)", (agent["id"], encode(agent)))

    def no_history(*args, **kwargs):
        raise AssertionError("Table loaded full historical content")

    with monkeypatch.context() as patches:
        patches.setattr(s.local_python, "list", no_history)
        patches.setattr(s.agents, "history", no_history)
        patches.setattr(s.task_models, "list", no_history)
        patches.setattr(s.agents, "owner_results", no_history)
        result = list_tasks(s, summary=True)
    saved = next(t for t in result["tasks"] if t["id"] == row["id"])
    assert saved["name"] == row["name"] and saved["limit_reason"] == row["limit_reason"]
    assert "arguments" not in saved and "result" not in saved
    a = next(t for t in result["tasks"] if t["id"] == agent["id"])
    assert a["wait_kind"] == "answer" and a["pending_question"]["question"] == "Which colour?"
    assert a["token_accounting"]["remaining_tokens"] == 83 and a["reserved_for_children"]["tokens"] == 4
    assert "trace" not in a and "pinned" not in a and "owner_results" not in a
    assert s.local_python._get("tasks", row["id"])["arguments"] == row["arguments"]


def test_task_detail_fetches_complete_selected_task_after_metadata_list():
    js("""const {PythonScreen}=await import(ROOT_URI+'/python.js');
globalThis.document={visibilityState:'hidden'};
const calls=[],summary={id:'saved',name:'Notes',state:'succeeded'},full={...summary,arguments:{transcript:'kept'},result:{notes:'complete'}};
const client={session:{installation_id:'one'},isSessionLoss:()=>false,call:async path=>{
calls.push(path);if(path==='/python/environment')return {state:'ready'};if(path==='/functions')return [];
if(path==='/function-tasks?view=summary')return {tasks:[summary]};if(path==='/function-tasks/saved')return full;throw Error(path);
}};
const s=new PythonScreen(client,{owner:()=>1,owns:()=>true,registry:()=>true,query:()=>new URLSearchParams(),render:()=>{}});
await s.enter('task/saved');if(s.error||s.tasks.length!==1||s.task.result.notes!=='complete'||s.task.arguments.transcript!=='kept')throw Error('Selected result/inputs lost behind metadata list');
if(calls.filter(p=>p==='/function-tasks/saved').length!==1)throw Error('Selected detail not read exactly once');s.retire();""")


from .test_local_control import local as local, login


@pytest.mark.asyncio
async def test_history_http_summary_is_explicit_and_default_keeps_results(local):
    service, auth, _, app = local
    row = {
        "id": new_id(),
        "name": "Saved transcript",
        "state": "succeeded",
        "created_at": 1000,
        "end_confirmed": True,
        "task": "asr.transcribe",
        "profile_id": "whisper-base",
        "result": {"text": "retained result"},
        "input": {"text": "retained input"},
    }
    with service.store.transaction() as conn:
        conn.execute("INSERT INTO task_model_runs VALUES(?,?,?)", (row["id"], row["id"], encode(row)))
    client, headers = await login(app, auth)
    for path in ["/function-tasks", "/native-task-history"]:
        response = await client.get("/personal/v1" + path + "?view=summary", headers=headers)
        assert response.status_code == 200
        item = next(t for t in (await response.get_json())["data"]["tasks"] if t["id"] == row["id"])
        assert item["name"] == row["name"] and "result" not in item and "input" not in item
        full = await client.get("/personal/v1" + path, headers=headers)
        item = next(t for t in (await full.get_json())["data"]["tasks"] if t["id"] == row["id"])
        assert item["result"] == row["result"] and item["input"] == row["input"]
        invalid = await client.get("/personal/v1" + path + "?view=summary&view=summary", headers=headers)
        assert invalid.status_code == 400
