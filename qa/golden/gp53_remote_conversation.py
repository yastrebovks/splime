#!/usr/bin/env python3
"""Loopback-only OpenAI-compatible provider. No external API or real credential."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import json
from support import Personal, main, wait

KEY = "golden-local-stub-key-do-not-export"


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        assert self.path == "/v1/models"
        assert self.headers["Authorization"] == "Bearer " + KEY
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"data":[{"id":"stub-chat"}]}')

    def do_POST(self):
        assert self.path == "/v1/chat/completions"
        value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert value["model"] == "stub-chat" and value["stream"] and "tools" not in value
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if value["messages"][-1]["content"] == "length-test":
            self.wfile.write(
                b'data: {"choices":[{"delta":{"content":"Partial answer"},"finish_reason":"length"}]}\n\ndata: [DONE]\n\n'
            )
            return
        self.wfile.write(
            b'data: {"choices":[{"delta":{"content":"Hello safely"},"finish_reason":null}]}\n\ndata: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
        )


def check():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with Personal() as app:
            p = app.request(
                "/chat-providers",
                {"name": "Loopback", "base_url": f"http://127.0.0.1:{server.server_port}/v1", "api_key": KEY},
            )
            assert app.request("/chat-providers/" + p["id"] + "/test", {})["models"] == ["stub-chat"]
            c = app.request(
                "/chats", {"backend": "remote", "provider_id": p["id"], "model": "stub-chat", "system_prompt": ""}
            )
            app.request("/chats/" + c["id"] + "/send", {"text": "Hello"})
            c = wait(lambda: app.request("/chats/" + c["id"]), lambda c: not c.get("active"), seconds=15)
            assert c["messages"][-1]["content"] == "Hello safely" and c["messages"][-1]["end_confirmed"], c
            assert KEY not in json.dumps(c) + json.dumps(app.request("/chats/" + c["id"] + "/export"))
            app.request("/chats/" + c["id"] + "/send", {"text": "length-test"})
            c = wait(lambda: app.request("/chats/" + c["id"]), lambda c: not c.get("active"), seconds=15)
            assert c["messages"][-1]["state"] == "length_limit" and c["messages"][-1]["content"] == "Partial answer"
            app.request("/chats/" + c["id"] + "/send", {"continue": True})
            c = wait(lambda: app.request("/chats/" + c["id"]), lambda c: not c.get("active"), seconds=15)
            assert c["messages"][-1]["state"] == "succeeded" and any(
                m.get("state") == "length_limit" for m in c["messages"]
            )
            app.request("/chat-providers/" + p["id"], {}, method="DELETE")
            assert not app.request("/chat-providers")
            assert app.request("/chats/" + c["id"])["provider_removed"]
            assert "Hello safely" in app.request("/chats/" + c["id"] + "/export")["content"]
            app.stop()
            for path in app.home.rglob("*"):
                if path.is_file() and ("log" in path.name or path.suffix in {".db", ".sqlite3"}):
                    assert KEY.encode() not in path.read_bytes(), str(path)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)


if __name__ == "__main__":
    main(53, check)
