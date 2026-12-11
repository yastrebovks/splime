#!/usr/bin/env python3
"""Durable questions, owner SDK answer and exact scoped MCP answers."""

import asyncio
import json
import os
import secrets
import time
from pathlib import Path
import httpx2 as httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from support import Personal, main, operation, wait
from model_support import prepare, PROFILE
from agent_support import pending, finish


def question_agent(app, name="Question reader"):
    a = app.request(
        "/agents",
        {
            "operation_id": operation(),
            "agent_id": None,
            "definition": {
                "name": name,
                "model_profile": PROFILE,
                "instructions": "First call ask_user once to ask for my complete confirmation code as a text string. Do not guess. After receiving it, quote the entire answer unchanged, including all hyphens and digits, and finish. /no_think",
                "tools": [],
                "delegates": [],
                "ask_user": True,
                "repair_attempts": 1,
                "budgets": {"steps": 8, "tokens": 8192, "seconds": 120, "tool_calls": 4, "depth": 2, "fanout": 2},
            },
        },
    )
    return app.request(
        "/agents/" + a["id"] + "/approve", {"operation_id": operation(), "definition_digest": a["definition_digest"]}
    )


async def scoped(app, agent):
    scopes = [
        app.request(
            "/registry/mcp/connections",
            {"operation_id": operation(), "name": name, "exports": [agent["agent_ref"]], "expires_seconds": 300},
        )
        for name in ["question scope", "other scope"]
    ]
    configs = [app.request("/registry/mcp/connections/" + s["id"] + "/config") for s in scopes]
    async with httpx.AsyncClient(headers=configs[0]["headers"]) as transport:
        async with streamable_http_client(configs[0]["url"], http_client=transport) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                names = [t.name for t in (await client.list_tools()).tools]
                assert "splime_answer" in names
                name = next(n for n in names if n.startswith("agent_"))
                result = await client.call_tool(
                    "splime_start",
                    {
                        "operation_id": operation(),
                        "name": name,
                        "arguments": {"prompt": "Ask for my complete confirmation code before replying."},
                    },
                )
                assert not result.is_error, result
                run = json.loads(result.content[0].text)
                deadline = time.monotonic() + 60
                while run["state"] != "waiting_for_answer":
                    assert run["state"] not in {"failed", "unknown", "cancelled", "succeeded", "revoked"}, run
                    assert time.monotonic() < deadline, "Scoped Agent did not ask its question"
                    await asyncio.sleep(0.05)
                    result = await client.call_tool("splime_status", {"handle": run["id"]})
                    assert not result.is_error
                    run = json.loads(result.content[0].text)
                q = run["pending_question"]
                answer = "amber-" + secrets.token_hex(4)
                args = {
                    "operation_id": operation(),
                    "handle": run["id"],
                    "question_id": q["id"],
                    "pending_digest": q["digest"],
                    "text": answer,
                }
                async with httpx.AsyncClient(headers=configs[1]["headers"]) as other_transport:
                    async with streamable_http_client(configs[1]["url"], http_client=other_transport) as (r, w):
                        async with ClientSession(r, w) as other:
                            await other.initialize()
                            denied = await other.call_tool("splime_answer", args)
                            assert denied.is_error and "pending_question" not in json.loads(denied.content[0].text)
                assert app.request("/agents/runs/" + run["id"])["state"] == "waiting_for_answer"
                accepted = await client.call_tool("splime_answer", args)
                assert not accepted.is_error, accepted
                duplicate = await client.call_tool("splime_answer", args)
                assert not duplicate.is_error, duplicate
                final = await asyncio.to_thread(finish, app, run)
                assert answer in final["answer"] and final["usage"]["tool_calls"] == 1
                assert len([e for e in final["trace"] if e["type"] == "question_answered"]) == 1
                return {"before": run, "final": final, "wrong_connection_refused": True, "duplicate_answer_once": True}


def check():
    from spl import SPLClient

    with Personal() as app:
        prepare(app)
        agent = question_agent(app)
        run = app.request(
            "/agents/runs",
            {"operation_id": operation(), "agent_id": agent["id"], "prompt": "Ask for my complete confirmation code."},
        )
        before = pending(app, run)
        assert before["pending"]["kind"] == "question"
        assert before["usage"]["tool_calls"] == 1 and before["pending_question"]["id"] == before["pending"]["id"]
        app.stop()
        app.start()
        restored = app.request("/agents/runs/" + run["id"])
        assert restored["state"] == "waiting_for_answer" and restored["pending"] == before["pending"]
        assert restored["duration_seconds"] == before["duration_seconds"]
        assert restored["waiting_seconds"]["answer"] > before["waiting_seconds"]["answer"]
        client = SPLClient(personal_home=app.home)
        answer = "violet-" + secrets.token_hex(4)
        client.agents.answer(run, answer)
        final = finish(app, run)
        out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "gp36-observed.json").write_text(
            json.dumps({"expected_answer": answer, "before": before, "restored": restored, "final": final}, indent=2)
        )
        assert answer in final["answer"] and final["usage"]["tool_calls"] == 1
        assert (
            len([e for e in final["trace"] if e["type"] == "question_requested"])
            == len([e for e in final["trace"] if e["type"] == "question_answered"])
            == 1
        )
        mcp = asyncio.run(scoped(app, agent))
        out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "gp36-questions.json").write_text(
            json.dumps({"before": before, "restored": restored, "final": final, "mcp": mcp}, indent=2)
        )


if __name__ == "__main__":
    main(36, check)
