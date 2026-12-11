"""Real rerank conversion/flags/probability sanity and scoped facade checks."""

from support import operation, wait
from task_models_support import setup, run, qualify, denied


def check_rerank(app, placement="host"):
    profile = "qwen3-reranker-0.6b-q8"
    setup(app, profile, placement=placement)
    qualification = qualify(app, profile, "text.rerank")
    probes = qualification["metrics"]["probes"]
    assert len(probes) == 2 and all(
        p["best_index"] == 1 and p["scores"][0] > 0.01 and p["scores"][0] - p["scores"][1] > 0.01 for p in probes
    )
    from spl import SPLClient

    client = SPLClient(personal_home=app.home)
    docs = ["Bananas are a yellow fruit.", "Paris is the capital of France.", "The Pacific Ocean is very large."]
    handle = client.models.rerank("What is the capital of France?", docs, profile=profile, wait=False)
    result = handle.result(timeout=120)
    assert handle.current["end_confirmed"] and result["results"][0]["index"] == 1
    before = len(app.request("/task-models"))
    denied(
        lambda: app.request(
            "/task-models/run",
            {"task": "text.rerank", "profile": profile, "input": {"query": "capital", "documents": ["a"] * 65}},
        ),
        "task_limit_exceeded",
    )
    assert len(app.request("/task-models")) == before
    oversized = app.request(
        "/task-models/run",
        {"task": "text.rerank", "profile": profile, "input": {"query": "capital", "documents": ["\U0010ffff" * 8192]}},
    )
    oversized = wait(lambda: app.request("/task-models/" + oversized["id"]), lambda r: r["end_confirmed"], seconds=60)
    assert oversized["state"] == "failed" and oversized["error_code"] == "task_input_too_large", {
        k: oversized.get(k) for k in ("state", "error_code", "error")
    }
    generation = app.request("/local-ai/generations/" + oversized["generation_id"])
    assert generation["native_dispatch_started"] is False
    app.setup()
    recipe = app.request("/recipes/rerank/add", {"operation_id": operation()})
    assert recipe["state"] == "draft"
    recipe = app.approve(recipe)
    row = app.run(recipe, {"query": "What is the capital of France?", "documents": docs}, timeout=120)
    row = wait(lambda: app.task(row), lambda t: t.get("exit_confirmed"), seconds=120)
    assert row["state"] == "succeeded" and row["result"]["results"][0]["index"] == 1, {
        "state": row["state"],
        "error": row.get("error"),
    }
    return {
        "placement": placement,
        "qualification": qualification,
        "sdk_wait_false": "PASS",
        "reviewed_task_function": "PASS",
        "index_probability_mapping": "PASS",
        "document_allowance_predispatch": "PASS",
        "actual_tokenizer_context_predispatch": "PASS",
        "end_confirmed": True,
        "native_linux_cuda": "NOT_RUN",
    }
