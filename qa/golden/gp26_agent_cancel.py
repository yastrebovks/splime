#!/usr/bin/env python3
import json
import psutil
from support import Personal, main, wait, operation
from cluster_support import Services
from agent_support import setup, publish, run, finish


def check():
    with Personal() as app:
        setup(app)
        marker = app.root / "active-agent-process"
        source = (
            "def pause() -> int:\n    import os, time\n    from pathlib import Path\n    Path("
            + repr(str(marker))
            + ").write_text(str(os.getpid()))\n    time.sleep(120)\n    return 1\n"
        )
        fn = app.approve(app.solution(source))
        agent = publish(
            app,
            [{"name": "pause", "engine": "native", "function_ref": fn["function_ref"], "approval": "auto"}],
            name="cancel",
            instructions="You MUST call pause immediately, then answer.",
        )
        task = run(app, agent, "Call pause now.")
        wait(marker.exists, bool, seconds=60)
        pid = int(marker.read_text())
        assert psutil.pid_exists(pid)
        ack = app.request("/agents/runs/" + task["id"] + "/cancel", {})
        assert ack["state"] == "cancelling"
        done = finish(app, task, "cancelled", seconds=10)
        assert done["end_confirmed"] and not psutil.pid_exists(pid)


def worker_pause(marker: str) -> int:
    import os
    import time
    from pathlib import Path

    Path(marker).write_text(str(os.getpid()))
    time.sleep(120)
    return 1


def worker_check():
    with Personal() as app, Services() as cluster:
        setup(app)
        cluster.central()
        author = cluster.connected("author")
        cluster.connected("worker")
        record = author.publish(worker_pause, name="agent_worker_pause")
        connection = app.request(
            "/registry/mcp/connections",
            {
                "operation_id": operation(),
                "name": "agent worker",
                "exports": [],
                "expires_seconds": 600,
                "worker": {
                    "daemon_home": str(cluster.root / "author"),
                    "functions": ["agent_worker_pause"],
                    "target": "worker",
                },
            },
        )
        pin = connection["worker_pins"]["agent_worker_pause"]["version_id"]
        agent = publish(
            app,
            [
                {
                    "name": "pause",
                    "engine": "worker",
                    "connection_id": connection["id"],
                    "function_name": "agent_worker_pause",
                    "version_id": pin,
                    "approval": "auto",
                }
            ],
            name="worker cancel",
            instructions="You MUST call pause with the exact marker provided, then answer.",
        )
        marker = cluster.root / "agent-worker-pid"
        task = run(app, agent, "Call pause with marker " + str(marker))
        wait(marker.exists, bool, seconds=60)
        pid = int(marker.read_text())
        assert psutil.pid_exists(pid)
        assert app.request("/agents/runs/" + task["id"] + "/cancel", {})["state"] == "cancelling"
        done = finish(app, task, "cancelled", seconds=15)
        assert done["end_confirmed"] and not psutil.pid_exists(pid)
        assert any(e["type"] == "tool_start" and e.get("engine") == "worker" for e in done["trace"])


def all_checks():
    check()
    worker_check()


if __name__ == "__main__":
    main(26, all_checks)
