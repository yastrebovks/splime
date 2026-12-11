from .test_local_python import python_service as python_service
from threading import Event
import pytest
from spl.personal.task_rerank import checked, result, token_budget
from spl.personal.task_catalog import load_catalog
from spl.personal.local_python.service import PythonFailure


def profile():
    return next(p for p in load_catalog()["profiles"] if p["id"] == "qwen3-reranker-0.6b-q8")


def test_original_indices_and_probabilities_are_preserved():
    assert result(
        {
            "results": [
                {"index": 0, "relevance_score": 0.1},
                {"index": 2, "relevance_score": 0.2},
                {"index": 1, "relevance_score": 0.9},
            ]
        },
        3,
    ) == {"results": [{"index": 1, "score": 0.9}, {"index": 2, "score": 0.2}, {"index": 0, "score": 0.1}]}
    assert result([{"index": 0, "score": 0.5}], 1) == {"results": [{"index": 0, "score": 0.5}]}


@pytest.mark.parametrize(
    "rows",
    [
        [{"index": 0, "score": 0.1}, {"index": 0, "score": 0.8}],
        [{"index": 0, "score": float("nan")}, {"index": 1, "score": 0.8}],
        [{"index": 0, "score": True}, {"index": 1, "score": 0.8}],
        [{"index": 0, "score": 1.1}, {"index": 1, "score": 0.8}],
        [{"index": False, "score": 0.2}, {"index": 1, "score": 0.8}],
        [{"index": 0, "score": 0.1}],
    ],
)
def test_incomplete_or_invalid_scores_never_become_success(rows):
    with pytest.raises(PythonFailure) as error:
        result(rows, 2)
    assert error.value.code == "runtime_invalid_output"


def test_rerank_bounds_template_markers_and_access_limits():
    p = profile()
    assert checked({"query": "capital", "documents": ["Paris"]}, p) == 12
    for value, limits in [
        ({"query": "", "documents": ["Paris"]}, {}),
        ({"query": "{document}", "documents": ["Paris"]}, {}),
        ({"query": "q", "documents": ["a", "b"]}, {"max_documents": 1}),
        ({"query": "q", "documents": ["a" * 8193]}, {}),
        ({"query": "q", "documents": ["abc"]}, {"max_characters": 2}),
    ]:
        with pytest.raises(PythonFailure):
            checked(value, p, limits)


def test_pair_context_total_allowance_and_cancel_checked_before_inference():
    class Runtime:
        loaded = {"context_tokens": 16}

        def profile(self, id):
            return profile()

        def _json(self, *args):
            return {"tokens": list(range(17))}

    r = Runtime()
    value = {"profile_id": "profile", "query": "q", "documents": ["one", "two"]}
    cancel = Event()
    with pytest.raises(PythonFailure) as error:
        token_budget(r, value, cancel, None)
    assert error.value.code == "task_input_too_large"
    r._json = lambda *a: {"tokens": [1] * 8}
    value["_max_total_tokens"] = 20
    with pytest.raises(PythonFailure) as error:
        token_budget(r, value, cancel, None)
    assert error.value.code == "task_limit_exceeded"
    cancel.set()
    r._json = lambda *a: pytest.fail("Cancelled request reached tokenizer")
    with pytest.raises(PythonFailure) as error:
        token_budget(r, value, cancel, None)
    assert error.value.code == "task_cancelled"


def test_approved_rerank_access_requires_documents_and_character_budgets():
    from spl.personal.model_task_calls import checked_tasks

    class AI:
        def profile(self, id):
            return profile()

    rule = {"profiles": ["auto"], "max_calls": 1, "max_documents": 4, "max_characters": 8192, "max_tokens": 8192}
    assert checked_tasks(AI(), {"text.rerank": rule})["text.rerank"] == rule
    for field in ("max_documents", "max_characters"):
        bad = {k: v for k, v in rule.items() if k != field}
        with pytest.raises(PythonFailure) as error:
            checked_tasks(AI(), {"text.rerank": bad})
        assert error.value.code == "model_access_invalid"


def test_first_rerank_request_uses_dedicated_instance_not_recursive_root(python_service, monkeypatch):
    root = python_service.service.local_ai
    runtime = root.runtime_for("qwen3-reranker-0.6b-q8")
    assert runtime is not root and runtime.model_owner is root and root.bound_profile is None
    calls = []

    def accept(value, *args, **kwargs):
        calls.append((value, kwargs))
        return {"id": "queued"}

    monkeypatch.setattr(runtime, "_accept", accept)
    result = root.rerank_async({"profile_id": "qwen3-reranker-0.6b-q8", "query": "capital", "documents": ["Paris"]})
    assert (
        result == {"id": "queued"}
        and len(calls) == 1
        and calls[0][0]["_rerank"] is True
        and calls[0][1]["embedding"] is True
    )


def test_qualification_checks_relevance_scores_without_an_image_fixture():
    from types import SimpleNamespace
    from threading import RLock
    from spl.personal.task_qualification import run

    rows = []

    def task(value, **kwargs):
        assert value["task"] == "text.rerank" and value["input"]["query"] and len(value["input"]["documents"]) == 3
        row = {
            "id": "task-" + str(len(rows)),
            "state": "succeeded",
            "end_confirmed": True,
            "result": {
                "results": [{"index": 1, "score": 0.95}, {"index": 0, "score": 0.02}, {"index": 2, "score": 0.01}]
            },
        }
        rows.append(row)
        return row

    service = SimpleNamespace(task_models=SimpleNamespace(list=lambda: [], run=task))
    root = SimpleNamespace(service=service, lock=RLock(), pin_lock=RLock(), pins={})
    job = {"profile_id": "rerank", "task": "text.rerank"}
    manager = SimpleNamespace(
        owner=root,
        jobs={"qual": job},
        cancels={"qual": Event()},
        closing=False,
        active={},
        identity=lambda *a, **kw: ("identity", {"hardware": {}, "configuration": {}, "runtime": {}, "model": {}}),
    )
    manager._update = lambda id, **changes: job.update(changes)
    run(manager, "qual")
    assert job["state"] == "succeeded" and len(rows) == 2
    assert {p["language"] for p in job["metrics"]["probes"]} == {"en", "ru"}
    assert all(p["best_index"] == 1 for p in job["metrics"]["probes"])


def test_function_rerank_accounts_native_cpu_once_and_has_no_parser_container(python_service, monkeypatch):
    from .test_task_saved_results import saved
    from spl.personal import chat_settings

    service = python_service.service
    tasks = service.task_models
    row = saved(
        service,
        task="text.rerank",
        profile_id="qwen3-reranker-0.6b-q8",
        engine="llama.cpp",
        placement="docker",
        state="queued",
        end_confirmed=False,
        result=None,
        input={"query": "capital", "documents": ["Paris"]},
        input_media=[],
        usage={},
    )
    tasks.cancels[row["id"]] = Event()
    monkeypatch.setattr(service.local_ai, "model", lambda _: {})
    monkeypatch.setattr(chat_settings, "runtime_plan", lambda *a, **kw: {"memory_demand": {"memory_bytes": 1}})
    observed = []

    def admitted(entity, demand):
        observed.append(demand)
        tasks.holds[entity] = demand

    monkeypatch.setattr(tasks, "_admit", admitted)

    def execute(entity, row):
        hold = tasks.holds[entity]
        assert hold["cpu_millicores"] == hold["processes"] == 0 and "docker_memory_bytes" not in hold
        return {"results": [{"index": 0, "score": 0.9}]}

    monkeypatch.setattr(tasks, "_rerank", execute)
    tasks._run(row["id"], None)
    final = tasks.status(row["id"])
    assert final["state"] == "succeeded" and final["end_confirmed"] and len(observed) == 1
    assert row["id"] not in tasks.holds


def test_remembered_unloaded_profiles_do_not_accumulate_idle_threads(python_service):
    root = python_service.service.local_ai
    assert root.watcher.is_alive() and root.embedding.watcher is None
    for profile in ("qwen3-reranker-0.6b-q8", "qwen3.5-4b", "glm-ocr", "qwen3-embedding-0.6b"):
        runtime = root.runtime_for(profile)
        if runtime is not root:
            assert runtime.loaded is None and runtime.watcher is None


def test_child_idle_owner_retires_after_unload_and_restarts_for_next_load(python_service, monkeypatch):
    import time

    runtime = python_service.service.local_ai.runtime_for("qwen3-reranker-0.6b-q8")
    ended = []
    threads = []

    def unload():
        ended.append(True)
        runtime.loaded = None
        return {"exit_confirmed": True}

    monkeypatch.setattr(runtime, "_unload", unload)
    for _ in range(2):
        with runtime.lock:
            runtime.loaded = {
                "state": "loaded",
                "profile_id": "qwen3-reranker-0.6b-q8",
                "last_used": time.monotonic() - 1,
                "idle_seconds": 0,
            }
            runtime._start_idle()
            thread = runtime.watcher
            threads.append(thread)
            runtime.maintenance.set()
        thread.join(2)
        assert not thread.is_alive() and runtime.watcher is None and runtime.loaded is None
    assert len(ended) == 2 and threads[0] is not threads[1]
