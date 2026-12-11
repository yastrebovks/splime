#!/usr/bin/env python3
"""Official clients: stdio compatibility and scoped loopback HTTP, no fake tools."""

import asyncio
import json
import httpx2 as httpx
import sys
import subprocess
import os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from support import Personal, main, operation


async def use(read, write, *, expected=49):
    async with ClientSession(read, write) as client:
        await client.initialize()
        names = [x.name for x in (await client.list_tools()).tools]
        assert "square" in names and "hidden" not in names
        sync = await client.call_tool("square", {"n": 7})
        assert not sync.is_error and json.loads(sync.content[0].text)["result"] == expected
        key = operation()
        started = await client.call_tool("splime_start", {"operation_id": key, "name": "square", "arguments": {"n": 8}})
        assert not started.is_error, started
        value = json.loads(started.content[0].text)
        assert value["id"]
        repeated = await client.call_tool(
            "splime_start", {"operation_id": key, "name": "square", "arguments": {"n": 8}}
        )
        assert json.loads(repeated.content[0].text)["id"] == value["id"]
        deadline = asyncio.get_running_loop().time() + 20
        while True:
            result = await client.call_tool("splime_result", {"handle": value["id"]})
            body = json.loads(result.content[0].text)
            if body["state"] == "succeeded":
                assert body["result"] == 64
                break
            assert asyncio.get_running_loop().time() < deadline, body
            await asyncio.sleep(0.05)
        denied = await client.call_tool("hidden", {"n": 1})
        assert denied.is_error


def check():
    with Personal() as app:
        app.setup()
        s = app.approve(app.solution("def square(n: int) -> int:\n    return n * n\n"))
        app.solution("def hidden(n: int) -> int:\n    return n\n")
        canonical = app.request("/registry/mcp/config")
        server = canonical["mcpServers"]["splime-functions"]
        runtime_python = os.environ.get("SPL_GOLDEN_PERSONAL_PYTHON", sys.executable)
        service_python = subprocess.check_output(
            [runtime_python, "-c", "import sys; print(sys.executable)"], text=True, timeout=10
        ).strip()
        assert server["command"] == service_python, (
            "The HTTP configuration must identify the actual Personal interpreter"
        )
        assert server["args"][:2] == ["-m", "spl.personal.registry_mcp"]
        for client_name in ("claude-desktop", "cursor"):
            command = [
                sys.executable,
                "-m",
                "spl.personal.registry_mcp",
                "config",
                "--client",
                client_name,
                "--home",
                str(app.home),
                "--python",
                service_python,
            ]
            printed = json.loads(subprocess.check_output(command, text=True, timeout=10))
            assert printed == canonical
            target = app.root / (client_name + ".json")
            original = {
                "mcpServers": {"unrelated": {"command": "keep-me"}},
                "other": 42,
                "private": "synthetic-client-secret",
            }
            target.write_text(json.dumps(original))
            install = [
                sys.executable,
                "-m",
                "spl.personal.registry_mcp",
                "install",
                "--client",
                client_name,
                "--home",
                str(app.home),
                "--config-path",
                str(target),
                "--python",
                service_python,
            ]
            refused = subprocess.run(install, input="no\n", text=True, capture_output=True, timeout=10)
            assert json.loads(target.read_text()) == original and refused.returncode != 0
            accepted = subprocess.run(install, input="yes\n", text=True, capture_output=True, timeout=10)
            assert accepted.returncode == 0, accepted.stderr
            assert "synthetic-client-secret" not in accepted.stdout + accepted.stderr
            installed = json.loads(target.read_text())
            assert (
                installed["other"] == 42 and installed["mcpServers"]["unrelated"] == original["mcpServers"]["unrelated"]
            )
            assert installed["mcpServers"]["splime-functions"] == server
            assert any(json.loads(p.read_text()) == original for p in app.root.glob(client_name + ".json.backup-*"))
        config = app.request("/python/mcp/config")["mcpServers"]["splime-approved-solutions"]

        async def stdio():
            async with stdio_client(
                StdioServerParameters(command=config["command"], args=config["args"], env=app.env)
            ) as (read, write):
                await use(read, write)

        asyncio.run(stdio())
        connection = app.request(
            "/registry/mcp/connections",
            {"operation_id": operation(), "name": "golden", "exports": [s["function_ref"]], "expires_seconds": 120},
        )
        assert connection["id"] in [c["id"] for c in app.request("/registry/mcp/connections")]
        assert all("token_hash" not in c and "secret_ref" not in c for c in app.request("/registry/mcp/connections"))
        config = app.request("/registry/mcp/connections/" + connection["id"] + "/config")

        async def web():
            async with httpx.AsyncClient(headers=config["headers"]) as http:
                for n in range(64):
                    bad = await http.post(
                        config["url"], json={"jsonrpc": "2.0", "id": n, "method": "initialize", "params": {}}
                    )
                    assert bad.status_code == 200 and bad.json()["error"]["code"] == -32602
                    assert "Mcp-Session-Id" not in bad.headers
            async with httpx.AsyncClient(headers=config["headers"]) as http:
                async with streamable_http_client(config["url"], http_client=http) as (read, write):
                    await use(read, write)
            async with httpx.AsyncClient() as http:
                bad = await http.post(
                    config["url"], json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
                )
                assert bad.status_code == 401
                bad = await http.post(
                    config["url"],
                    headers={**config["headers"], "Origin": "https://evil.invalid"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                )
                assert bad.status_code == 403
            app.request("/registry/mcp/connections/" + connection["id"] + "/revoke", {"operation_id": operation()})
            async with httpx.AsyncClient(headers=config["headers"]) as http:
                bad = await http.post(config["url"], json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
                assert bad.status_code == 401

        asyncio.run(web())
        slow = app.approve(
            app.solution(
                "import time\ndef pause(seconds: float = 30.0) -> int:\n    time.sleep(seconds)\n    return 1\n"
            )
        )
        ca = app.request(
            "/registry/mcp/connections",
            {
                "operation_id": operation(),
                "name": "cancel owner",
                "exports": [slow["function_ref"]],
                "expires_seconds": 120,
            },
        )
        cb = app.request(
            "/registry/mcp/connections",
            {
                "operation_id": operation(),
                "name": "other scope",
                "exports": [slow["function_ref"]],
                "expires_seconds": 120,
            },
        )

        async def cancellation():
            config_a = app.request("/registry/mcp/connections/" + ca["id"] + "/config")
            config_b = app.request("/registry/mcp/connections/" + cb["id"] + "/config")
            async with (
                httpx.AsyncClient(headers=config_a["headers"]) as ha,
                httpx.AsyncClient(headers=config_b["headers"]) as hb,
            ):
                async with (
                    streamable_http_client(config_a["url"], http_client=ha) as (ra, wa),
                    streamable_http_client(config_b["url"], http_client=hb) as (rb, wb),
                ):
                    async with ClientSession(ra, wa) as a, ClientSession(rb, wb) as b:
                        await a.initialize()
                        await b.initialize()
                        response = await a.call_tool(
                            "splime_start", {"operation_id": operation(), "name": "pause", "arguments": {}}
                        )
                        assert not response.is_error, response
                        task = json.loads(response.content[0].text)
                        for method in ["splime_status", "splime_result", "splime_cancel"]:
                            denied = await b.call_tool(method, {"handle": task["id"]})
                            assert denied.is_error, denied
                        ack = await a.call_tool("splime_cancel", {"handle": task["id"]})
                        assert not ack.is_error, ack
                        until = asyncio.get_running_loop().time() + 5
                        while True:
                            saved = json.loads(
                                (await a.call_tool("splime_status", {"handle": task["id"]})).content[0].text
                            )
                            if saved["state"] == "cancelled":
                                assert saved["exit_confirmed"] is True
                                break
                            assert saved["state"] == "cancelling", saved
                            assert asyncio.get_running_loop().time() < until, saved
                            await asyncio.sleep(0.05)
                        app.request("/registry/mcp/connections/" + ca["id"] + "/revoke", {"operation_id": operation()})
                        # Existing HTTP session cannot outlive its binding.
                        revoked = await ha.post(
                            config_a["url"],
                            headers={"Mcp-Session-Id": "any"},
                            json={"jsonrpc": "2.0", "id": 99, "method": "ping"},
                        )
                        assert revoked.status_code == 401

        asyncio.run(cancellation())
        assert len(app.request("/python/tasks")) == 5, "Tool retries duplicated a task"


if __name__ == "__main__":
    main(14, check)
