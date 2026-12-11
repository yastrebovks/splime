#!/usr/bin/env python3
import asyncio
import json
import sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from support import Personal, main, operation
from mcp.client.streamable_http import streamable_http_client
import httpx2 as httpx
from mcp.shared.exceptions import MCPError
from agent_support import setup, tool, publish


def check():
    with Personal() as app:
        fn = setup(app)
        agent = publish(app, [tool(fn)])

        async def call():
            async with stdio_client(
                StdioServerParameters(
                    command=sys.executable,
                    args=["-m", "spl.personal.registry_mcp", "--home", str(app.home)],
                    env=app.env,
                )
            ) as (r, w):
                async with ClientSession(r, w) as client:
                    await client.initialize()
                    tools = (await client.list_tools()).tools
                    name = next(t.name for t in tools if t.name.startswith("agent_"))
                    result = await client.call_tool(name, {"prompt": "Use add to calculate 17 + 25."})
                    assert not result.is_error, result
                    done = json.loads(result.content[0].text)
                    assert done["state"] == "succeeded" and "42" in done["answer"]

        asyncio.run(call())

        async def legacy():
            async with stdio_client(
                StdioServerParameters(
                    command=sys.executable,
                    args=["-m", "spl.personal.local_python.mcp", "--home", str(app.home)],
                    env=app.env,
                )
            ) as (r, w):
                async with ClientSession(r, w) as client:
                    await client.initialize()
                    assert not any(t.name.startswith("agent_") for t in (await client.list_tools()).tools)

        asyncio.run(legacy())
        scope = app.request(
            "/registry/mcp/connections",
            {
                "operation_id": operation(),
                "name": "agent only",
                "exports": [agent["agent_ref"]],
                "expires_seconds": 300,
            },
        )
        config = app.request("/registry/mcp/connections/" + scope["id"] + "/config")

        async def scoped():
            async with httpx.AsyncClient(headers=config["headers"]) as transport:
                async with streamable_http_client(config["url"], http_client=transport) as (r, w):
                    async with ClientSession(r, w) as client:
                        await client.initialize()
                        names = [t.name for t in (await client.list_tools()).tools]
                        agents = [n for n in names if n.startswith("agent_")]
                        assert len(agents) == 1 and "add" not in names
                        result = await client.call_tool(
                            "splime_start",
                            {
                                "operation_id": operation(),
                                "name": agents[0],
                                "arguments": {"prompt": "Use add to calculate 17 + 25."},
                            },
                        )
                        assert not result.is_error, result
                        handle = json.loads(result.content[0].text)["id"]
                        app.request(
                            "/registry/mcp/connections/" + scope["id"] + "/revoke", {"operation_id": operation()}
                        )
                        try:
                            result = await client.call_tool("splime_status", {"handle": handle})
                        except MCPError as exc:
                            assert exc.code == -32603 and exc.message == "Server returned an error response"
                            response = await transport.post(
                                config["url"], json={"jsonrpc": "2.0", "id": 99, "method": "tools/list"}
                            )
                            assert response.status_code == 401
                        else:
                            assert result.is_error, result

        asyncio.run(scoped())


if __name__ == "__main__":
    main(27, check)
