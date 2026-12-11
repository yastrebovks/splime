#!/usr/bin/env python3
import asyncio
import sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from support import Personal, main


def check():
    with Personal() as app:
        app.setup()
        saved = app.solution("def square(n: int) -> int:\n    return n * n\n")
        app.approve(saved)
        hidden = app.solution("def unapproved(n: int) -> int:\n    return n\n")

        async def use():
            config = app.request("/python/mcp/config")["mcpServers"]["splime-approved-solutions"]
            params = StdioServerParameters(command=config["command"], args=config["args"], env=app.env)
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    initialized = await session.initialize()
                    assert initialized.server_info.name == "splime-approved-solutions"
                    tools = (await session.list_tools()).tools
                    assert {t.name for t in tools} == {
                        "square",
                        "splime_start",
                        "splime_status",
                        "splime_result",
                        "splime_cancel",
                        "splime_operation",
                    }
                    assert tools[0].input_schema["properties"]["n"]["type"] == "integer"
                    result = await session.call_tool("square", {"n": 7})
                    assert not result.is_error and any("49" in getattr(c, "text", "") for c in result.content)

        asyncio.run(use())
        tasks = app.request("/python/tasks")
        assert len(tasks) == 1 and tasks[0]["source"] == "MCP" and tasks[0]["result"] == 49


if __name__ == "__main__":
    main(7, check)
