#!/usr/bin/env python3
"""Export the same Personal Object to a real server/worker; invoke via MCP."""

import asyncio
import json
import sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
import httpx2 as httpx
from support import Personal, main, operation
from cluster_support import Services, http


def check():
    with Personal() as app, Services() as cluster:
        app.setup()
        ranged = app.approve(
            app.solution("def locked_value() -> int:\n    return 5\n", dependencies=["packaging>=24,<27"])
        )
        plan = app.request("/functions/" + ranged["id"] + "/dependency-lock", {"operation_id": operation()})
        assert any(r.startswith("packaging==") for r in plan["dependencies"])
        assert "jsonschema==4.26.0" in plan["dependencies"] and plan["lock_digest"]
        locked = app.request(
            "/functions/" + ranged["id"] + "/dependency-lock/confirm",
            {"operation_id": operation(), "plan_id": plan["id"], "lock_digest": plan["lock_digest"]},
        )
        assert locked["state"] == "draft" and locked["function_id"] == ranged["function_id"]
        assert locked["source"] == ranged["source"] and locked["dependencies"] == plan["dependencies"]
        locked = app.approve(locked)
        assert app.request("/functions/" + locked["id"] + "/export")["function_ref"] == locked["function_ref"]
        function = app.approve(
            app.solution(
                "def прибавить(value: int, definition: int = 0, execute_definition: int = 0, locals: int = 0) -> int:\n    return value + 1 + definition + execute_definition + locals\n"
            )
        )
        exported = app.request("/functions/" + function["id"] + "/export")
        cluster.central()
        author = cluster.connected("author")
        cluster.connected("worker")
        published = author.publish_yaml(exported["yaml"], name="round_a_increment", entrypoint=exported["entrypoint"])

        async def invoke():
            args = [
                "-m",
                "spl.personal.registry_mcp",
                "--daemon-home",
                str(cluster.root / "author"),
                "--function",
                "round_a_increment",
                "--target",
                "worker",
            ]
            async with stdio_client(StdioServerParameters(command=sys.executable, args=args, env=app.env)) as (
                read,
                write,
            ):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    tools = (await client.list_tools()).tools
                    assert any(t.name == "round_a_increment" for t in tools)
                    result = await client.call_tool("round_a_increment", {"value": 41})
                    assert not result.is_error, result
                    value = json.loads(result.content[0].text)
                    assert value["result"] == 42 and value["target"] == "worker"

        asyncio.run(invoke())
        connection = app.request(
            "/registry/mcp/connections",
            {
                "operation_id": operation(),
                "name": "worker HTTP",
                "exports": [],
                "expires_seconds": 120,
                "worker": {
                    "daemon_home": str(cluster.root / "author"),
                    "functions": ["round_a_increment"],
                    "target": "worker",
                },
            },
        )
        config = app.request("/registry/mcp/connections/" + connection["id"] + "/config")

        async def remote_http():
            async with httpx.AsyncClient(headers=config["headers"]) as http:
                async with streamable_http_client(config["url"], http_client=http) as (read, write):
                    async with ClientSession(read, write) as client:
                        await client.initialize()
                        key = operation()
                        started = await client.call_tool(
                            "splime_start",
                            {"operation_id": key, "name": "round_a_increment", "arguments": {"value": 99}},
                        )
                        assert not started.is_error, started
                        body = json.loads(started.content[0].text)
                        again = await client.call_tool(
                            "splime_start",
                            {"operation_id": key, "name": "round_a_increment", "arguments": {"value": 99}},
                        )
                        assert json.loads(again.content[0].text)["id"] == body["id"]
                        until = asyncio.get_running_loop().time() + 60
                        while True:
                            response = await client.call_tool("splime_result", {"handle": body["id"]})
                            outcome = json.loads(response.content[0].text)
                            if outcome.get("state") == "succeeded":
                                assert outcome["result"] == 100 and outcome["target"] == "worker"
                                break
                            assert outcome.get("state") not in {"failed", "cancelled", "unknown", "stale"}, outcome
                            assert asyncio.get_running_loop().time() < until, outcome
                            await asyncio.sleep(0.05)

        asyncio.run(remote_http())
        history = app.request("/function-tasks")["tasks"]
        assert any(t["engine"] == "worker" and t["result"] == 42 for t in history), (
            "stdio/SDK worker Run is absent from unified history"
        )
        worker_task = next(t for t in history if t["engine"] == "worker" and t["result"] == 100)
        assert worker_task["target"] == "worker" and worker_task["sdk_run_id"]
        assert app.request("/function-tasks/" + worker_task["id"])["result"] == 100
        before = len(http(cluster.server + "/runs?type=remote", cluster.token))

        async def concurrent_processes():
            args = [
                "-m",
                "spl.personal.registry_mcp",
                "--daemon-home",
                str(cluster.root / "author"),
                "--function",
                "round_a_increment",
                "--target",
                "worker",
            ]
            params = StdioServerParameters(command=sys.executable, args=args, env=app.env)
            async with stdio_client(params) as (ra, wa), stdio_client(params) as (rb, wb):
                async with ClientSession(ra, wa) as a, ClientSession(rb, wb) as b:
                    await a.initialize()
                    await b.initialize()
                    request = {"operation_id": operation(), "name": "round_a_increment", "arguments": {"value": 777}}
                    responses = await asyncio.gather(
                        a.call_tool("splime_start", request), b.call_tool("splime_start", request)
                    )
                    assert all(not r.is_error for r in responses), responses
                    tasks = [json.loads(r.content[0].text) for r in responses]
                    assert tasks[0]["id"] == tasks[1]["id"], "Separate MCP processes accepted duplicate effects"
                    until = asyncio.get_running_loop().time() + 60
                    while True:
                        result = await a.call_tool("splime_result", {"handle": tasks[0]["id"]})
                        assert not result.is_error, result
                        task = json.loads(result.content[0].text)
                        if task["state"] == "succeeded":
                            assert task["result"] == 778
                            break
                        assert task["state"] not in {"failed", "cancelled", "stale"}, task
                        assert asyncio.get_running_loop().time() < until, task
                        await asyncio.sleep(0.05)

        asyncio.run(concurrent_processes())
        assert len(http(cluster.server + "/runs?type=remote", cluster.token)) == before + 1, (
            "Server journal contains duplicate submissions"
        )


if __name__ == "__main__":
    main(15, check)
