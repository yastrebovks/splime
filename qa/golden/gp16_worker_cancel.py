#!/usr/bin/env python3
"""Real server/worker cancellation: queued, confirmed END and lost contact."""

import os
import json
import asyncio
import signal
import time
from pathlib import Path
import psutil
from cluster_support import Services
from support import Personal, main, wait, operation
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import httpx2 as httpx


def pause(marker: str) -> int:
    import os
    import time
    import json
    import subprocess
    import sys
    from pathlib import Path

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    Path(marker).write_text(json.dumps({"pid": os.getpid(), "child": child.pid}))
    time.sleep(120)
    return 1


def check():
    with Personal() as app, Services() as cluster:
        cluster.central()
        author = cluster.connected("author")
        cluster.connected("worker")
        author.publish(pause, name="cancellable_pause")
        worker_process = cluster.children[-1]
        os.kill(worker_process.pid, signal.SIGTERM)
        worker_process.wait(timeout=10)
        queued = author.submit(
            "cancellable_pause",
            target_machine="worker",
            kwargs={"marker": str(cluster.root / "never-started")},
            timeout_seconds=120,
        )
        assert queued.status == "queued"
        assert author.cancel(queued)["status"] == "cancelled"
        assert not (cluster.root / "never-started").exists()
        cluster.local("worker", register=False)
        marker = cluster.root / "running-pid"
        running = author.submit(
            "cancellable_pause", target_machine="worker", kwargs={"marker": str(marker)}, timeout_seconds=120
        )
        wait(lambda: marker.exists(), bool, seconds=30, message="Running function never started")
        pids = json.loads(marker.read_text())
        pid = pids["pid"]
        assert psutil.pid_exists(pid)
        ack = author.cancel(running)
        assert ack["status"] == "cancelling", ack
        done = wait(
            running.refresh,
            lambda r: r["status"] == "cancelled",
            seconds=15,
            message="Worker END acknowledgement did not arrive",
        )
        assert done["status"] == "cancelled"
        assert not psutil.pid_exists(pid), "Server reported cancelled while worker Python was alive"
        wait(
            lambda: psutil.pid_exists(pids["child"]),
            lambda live: not live,
            seconds=5,
            message="Cancelled worker left its child alive",
        )
        # Suspension removes worker acknowledgements while its child stays alive.
        marker2 = cluster.root / "unknown-pid"
        unknown = author.submit(
            "cancellable_pause", target_machine="worker", kwargs={"marker": str(marker2)}, timeout_seconds=120
        )
        wait(lambda: marker2.exists(), bool, seconds=30, message="Second worker function never started")
        suspended = cluster.children[-1]
        os.kill(suspended.pid, signal.SIGSTOP)
        try:
            assert author.cancel(unknown)["status"] == "cancelling"
            state = wait(
                unknown.refresh,
                lambda r: r["status"] == "cancel_unknown",
                seconds=20,
                message="Lost worker did not become cancel_unknown",
            )
            assert state["status"] == "cancel_unknown"
            assert psutil.pid_exists(json.loads(marker2.read_text())["pid"])
        finally:
            os.kill(suspended.pid, signal.SIGCONT)
        # Suspension outlived the existing six-second connection lease. Restore
        # the channel through the ordinary explicit owner reconnect, preserving
        # the original claim and queued END report; do not replay the Function.
        cluster.clients["worker"]._daemon.connect_server(
            machine_token=cluster.machine_tokens["worker"],
            user_token=cluster.token,
            server_url=cluster.server,
            machine_id="worker",
            heartbeat_interval_seconds=2,
        )
        # One bounded wait covers the existing 15-second sync transport timeout
        # and connection recovery. No Function submission is retried.
        wait(
            unknown.refresh,
            lambda r: r["status"] == "cancelled",
            seconds=45,
            message="Late worker END did not reconcile cancel_unknown after owner reconnect",
        )

        connection = app.request(
            "/registry/mcp/connections",
            {
                "operation_id": operation(),
                "name": "worker cancel",
                "exports": [],
                "expires_seconds": 120,
                "worker": {
                    "daemon_home": str(cluster.root / "author"),
                    "functions": ["cancellable_pause"],
                    "target": "worker",
                },
            },
        )
        configuration = app.request("/registry/mcp/connections/" + connection["id"] + "/config")

        async def mcp_cancel():
            async with httpx.AsyncClient(headers=configuration["headers"]) as transport:
                async with streamable_http_client(configuration["url"], http_client=transport) as (read, write):
                    async with ClientSession(read, write) as client:
                        await client.initialize()
                        marker3 = cluster.root / "mcp-pids"
                        response = await client.call_tool(
                            "splime_start",
                            {
                                "operation_id": operation(),
                                "name": "cancellable_pause",
                                "arguments": {"marker": str(marker3)},
                            },
                        )
                        assert not response.is_error, response
                        task = json.loads(response.content[0].text)
                        deadline = asyncio.get_running_loop().time() + 30
                        while not marker3.exists():
                            observed = await client.call_tool("splime_status", {"handle": task["id"]})
                            assert not observed.is_error, observed
                            current = json.loads(observed.content[0].text)
                            assert current["state"] not in {"failed", "cancelled", "cancel_unknown", "stale"}, current
                            assert asyncio.get_running_loop().time() < deadline, ("MCP worker did not start", current)
                            await asyncio.sleep(0.05)
                        response = await client.call_tool("splime_cancel", {"handle": task["id"]})
                        assert not response.is_error, response
                        assert json.loads(response.content[0].text)["state"] == "cancelling"
                        deadline = asyncio.get_running_loop().time() + 15
                        while True:
                            response = await client.call_tool("splime_status", {"handle": task["id"]})
                            assert not response.is_error, response
                            state = json.loads(response.content[0].text)
                            if state["state"] == "cancelled":
                                break
                            assert asyncio.get_running_loop().time() < deadline, state
                            await asyncio.sleep(0.05)
                        assert not psutil.pid_exists(json.loads(marker3.read_text())["pid"])

        asyncio.run(mcp_cancel())


if __name__ == "__main__":
    main(16, check)
