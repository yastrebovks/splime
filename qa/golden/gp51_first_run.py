#!/usr/bin/env python3
from support import Personal, main
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import json


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        assert self.path == "/api/connections/connect"
        json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(
            json.dumps(
                {
                    "id": "remote-fixture",
                    "machine_id": "machine-fixture",
                    "owner_id": "owner-fixture",
                    "display_name": "Fixture",
                    "capabilities": {},
                    "heartbeat_interval_seconds": 30,
                }
            ).encode()
        )

    def do_GET(self):
        assert self.path in {"/api/whoami", "/api/version"}
        good = self.headers.get("Authorization") in {"Bearer worker-fixture", "Bearer account-fixture"}
        self.send_response(200 if good else 401)
        self.end_headers()
        self.wfile.write(b"{}")


def check():
    with Personal() as app:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            data = {
                "server_url": f"http://127.0.0.1:{server.server_port}/api",
                "user_token": "account-fixture",
                "machine_token": "worker-fixture",
                "machine_id": "",
                "display_name": "Test computer",
            }
            assert app.request("/experience/server/test", data)["ok"]
            linked = app.request("/experience/server/connect", data)
            assert linked["ok"] and linked["connection_id"]
            assert len(app.request("/fleet/v1/console/connections")["connections"]) == 1
            assert not app.request("/experience/server/test", {**data, "machine_token": "invalid-fixture"})["ok"]
            assert all(b"account-fixture" not in p.read_bytes() for p in app.home.glob("*.sqlite*"))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)
        state = app.request("/experience/setup/offer", {})
        assert state["open"] and state["offered"]
        assert not app.request("/experience/setup/offer", {})["open"]
        app.request("/experience/setup", {"step": 4, "action": "skip"})
        app.stop()
        app.start()
        state = app.request("/experience/setup")
        assert state["offered"] and 4 in state["skipped"]
        assert not app.request("/experience/setup/offer", {})["open"]
        app.request("/experience/setup", {"step": 5, "action": "finish"})
        assert app.request("/experience/setup")["completed"]
        app.request("/experience/setup", {"step": 5, "action": "dismiss"})
        assert app.request("/experience/setup")["dismissed"]


if __name__ == "__main__":
    main(51, check)
