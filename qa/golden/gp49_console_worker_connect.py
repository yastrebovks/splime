#!/usr/bin/env python3
"""A Console Worker detail read cannot block another HTTP server process."""

import json
import urllib.error
import urllib.request
from cluster_support import Services, http, port
from support import main


def check():
    with Services() as cluster:
        cluster.central()
        enrolled = http(
            cluster.server + "/daemon-enrollment",
            cluster.token,
            {"machine_id": "console-worker-smoke", "display_name": "Console Worker", "server_url": cluster.server},
            "POST",
        )
        second_port = port()
        process = cluster.start(
            "second-api",
            [
                "-m",
                "daemon_server",
                "serve",
                "--development",
                "--host",
                "127.0.0.1",
                "--port",
                str(second_port),
                "--home",
                str(cluster.root / "server"),
            ],
        )
        second = "http://127.0.0.1:" + str(second_port)

        def ready():
            try:
                return http(second + "/health")["ok"]
            except urllib.error.URLError:
                return False

        cluster.ready(ready, process)
        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer " + enrolled["machine_token"]["token"],
            "X-SPL-User-Token": cluster.token,
        }
        request = urllib.request.Request(
            second + "/connections/connect",
            data=json.dumps(
                {"machine_id": "console-worker-smoke", "display_name": "Console Worker", "capabilities": {}}
            ).encode(),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            assert response.status == 201
        assert http(cluster.server + "/machines/console-worker-smoke", cluster.token)["id"] == "console-worker-smoke"
        with urllib.request.urlopen(request, timeout=10) as response:
            assert response.status == 201
            connection = json.load(response)
        request = urllib.request.Request(
            second + "/connections/heartbeat",
            data=json.dumps({"machine_id": "console-worker-smoke", "connection_id": connection["id"]}).encode(),
            headers={"Content-Type": "application/json", "Authorization": headers["Authorization"]},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            assert response.status == 200 and json.load(response)["status"] == "connected"


if __name__ == "__main__":
    main(49, check)
