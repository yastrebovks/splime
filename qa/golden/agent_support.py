"""Frozen public owner Agent cases; no model response fixtures."""

from support import operation, wait
from model_support import prepare, PROFILE


def setup(app):
    app.setup()
    prepare(app)
    fn = app.approve(app.solution("def add(a: int, b: int) -> int:\n    return a + b\n"))
    return fn


def tool(fn, policy="auto"):
    return {"name": "add", "engine": "native", "function_ref": fn["function_ref"], "approval": policy}


def publish(app, tools, *, name="calculator", delegates=None, budgets=None, instructions=None, wait_timeouts=None):
    definition = {
        "name": name,
        "model_profile": PROFILE,
        "instructions": instructions
        or "You MUST use the supplied Functions for arithmetic. Never invent a Function result. Answer in English with the numeric result.",
        "tools": tools,
        "delegates": delegates or [],
        "repair_attempts": 1,
        "budgets": {
            "steps": 8,
            "tokens": 8192,
            "seconds": 120,
            "tool_calls": 6,
            "depth": 2,
            "fanout": 2,
            **(budgets or {}),
        },
    }
    if wait_timeouts is not None:
        definition["wait_timeouts"] = wait_timeouts
    saved = app.request("/agents", {"operation_id": operation(), "agent_id": None, "definition": definition})
    assert saved["state"] == "draft" and saved["agent_ref"] and saved["version"] >= 1
    return app.request(
        "/agents/" + saved["id"] + "/approve",
        {"operation_id": operation(), "definition_digest": saved["definition_digest"]},
    )


def run(app, agent, prompt="Use add to calculate 17 + 25."):
    return app.request("/agents/runs", {"operation_id": operation(), "agent_id": agent["id"], "prompt": prompt})


def status(app, task):
    return app.request("/agents/runs/" + task["id"])


def finish(app, task, expected="succeeded", seconds=120):
    final = wait(
        lambda: status(app, task),
        lambda x: (
            x["state"]
            in {
                "succeeded",
                "failed",
                "denied",
                "revoked",
                "cancelled",
                "unknown",
                "budget_steps",
                "budget_tokens",
                "budget_time",
                "budget_tool_calls",
                "budget_depth",
                "budget_fanout",
                "interrupted",
                "queue_timeout",
                "answer_timeout",
            }
        ),
        seconds=seconds,
    )
    assert final["state"] == expected, final
    return final


def pending(app, task):
    return wait(lambda: status(app, task), lambda x: x["state"] == "waiting_for_answer", seconds=60)


def decide(app, task, decision):
    current = status(app, task)
    p = current["pending"]
    return app.request(
        "/agents/runs/" + task["id"] + "/decision",
        {
            "operation_id": operation(),
            "expected_revision": current["revision"],
            "pending_id": p["id"],
            "pending_digest": p["digest"],
            "decision": decision,
        },
    )
