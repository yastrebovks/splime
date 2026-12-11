#!/usr/bin/env python3
import sys
import json
import os
from pathlib import Path
from support import Personal, main, wait
from model_support import prepare
from agent_support import run
from agent_support import setup, tool, publish, finish


def checkpoint(app, name, result):
    out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
    out.mkdir(parents=True, exist_ok=True)
    tasks = [
        {
            k: t.get(k)
            for k in (
                "id",
                "name",
                "state",
                "result",
                "error",
                "exit_confirmed",
                "source",
                "engine",
                "function_ref",
                "agent_run_id",
                "root_run_id",
                "parent_run_id",
                "caller",
            )
        }
        for t in app.request("/function-tasks")["tasks"]
        if t.get("agent_run_id") == result["id"]
    ]
    (out / ("gp22-" + name + ".json")).write_text(json.dumps({"run": result, "tasks": tasks}, indent=2))


def finish_recorded(app, task, name):
    from agent_support import status

    result = wait(
        lambda: status(app, task),
        lambda x: (
            x["state"]
            in {
                "succeeded",
                "failed",
                "cancelled",
                "unknown",
                "budget_time",
                "budget_tokens",
                "budget_steps",
                "budget_tool_calls",
            }
        ),
        seconds=120,
    )
    checkpoint(app, name, result)
    assert result["state"] == "succeeded", result
    return result


def check():
    from spl import SPLClient

    with Personal() as app:
        fn = setup(app)
        agent = publish(
            app,
            [tool(fn)],
            instructions="Call add exactly once with a=17 and b=25. After its result, answer in English with the numeric result. Do not make verification calls or repeat the tool.",
        )
        client = SPLClient(personal_home=app.home)
        task = client.agents.run(agent["id"], "Use add to calculate 17 + 25.")
        done = finish_recorded(app, task, "arithmetic")
        assert "42" in done["answer"] and done["usage"]["tool_calls"] == 1
        assert done["usage"]["tokens"] > 0 and done["usage"]["steps"] >= 2
        types = [e["type"] for e in done["trace"]]
        assert all(t in types for t in ["model", "tool_start", "tool_result", "answer"])
        calls = [t for t in app.request("/function-tasks")["tasks"] if t.get("agent_run_id") == task["id"]]
        assert len(calls) == 1 and calls[0]["result"] == 42
        expected_caller = {"kind": "sdk", "owner_id": app.session["owner_id"]}
        correlation = {
            "agent": {k: done.get(k) for k in ("id", "root_run_id", "parent_run_id", "caller")},
            "task": {k: calls[0].get(k) for k in ("id", "agent_run_id", "root_run_id", "parent_run_id", "caller")},
            "expected_caller": expected_caller,
        }
        assert done["root_run_id"] == task["id"] and done["parent_run_id"] is None, correlation
        assert done["caller"] == expected_caller, correlation
        assert calls[0]["agent_run_id"] == task["id"], correlation
        assert calls[0]["root_run_id"] == task["id"] and calls[0]["parent_run_id"] == task["id"], correlation
        assert calls[0]["caller"] == done["caller"] == expected_caller, correlation
        assert client.agents.status(task["id"])["state"] == "succeeded"
        prepare(app, "qwen3-embedding-0.6b")
        helper = (
            "from spl.personal.local_python.mcp import PersonalClient;import json;print(len(PersonalClient("
            + repr(str(app.home))
            + ').call("/local-ai/embeddings",{"profile_id":"qwen3-embedding-0.6b","texts":["approved corpus query"]})["vectors"][0]))'
        )
        src = (
            "def embedding_dimensions() -> int:\n    import subprocess\n    r=subprocess.run("
            + repr([sys.executable, "-I", "-c", helper])
            + ",capture_output=True,text=True,timeout=30,check=True)\n    return int(r.stdout)\n"
        )
        embedding = app.approve(app.solution(src))
        agent = publish(
            app,
            [
                {
                    "name": "embedding_dimensions",
                    "engine": "native",
                    "function_ref": embedding["function_ref"],
                    "approval": "auto",
                }
            ],
            name="lookup admission",
            instructions="Call embedding_dimensions exactly once and report the returned dimension. Do not guess.",
        )
        result = finish_recorded(app, run(app, agent, "Call embedding_dimensions."), "embedding")
        events = [e for e in result["trace"] if e["type"] == "tool_result"]
        assert (
            len(events) == 1
            and events[0]["tool_view"]["is_error"] is False
            and events[0]["tool_view"]["content"] == "1024"
        )


if __name__ == "__main__":
    main(22, check)
