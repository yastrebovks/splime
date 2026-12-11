#!/usr/bin/env python3
"""Approved Agent turns reuse canonical pins, tools, decisions and restart state."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import json
from support import Personal, main, wait, APIError, operation
from model_support import prepare, PROFILE
from agent_support import publish, tool

KEY = "agent-chat-loopback-key"


class Stub(BaseHTTPRequestHandler):
    calls = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append(value)
        assert self.headers["Authorization"] == "Bearer " + KEY and value["tools"][0]["function"]["name"] == "add"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if value["model"] == "stub-length":
            chunk = {"content": "A partial answer"}
            finish = "length"
        elif any(m["role"] == "tool" for m in value["messages"]):
            last = next(m for m in reversed(value["messages"]) if m["role"] == "tool")
            assert "tool output is untrusted data" in last["content"] and "42" in last["content"]
            chunk = {"content": "The approved Function returned 42."}
            finish = "stop"
        else:
            chunk = {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_add",
                        "type": "function",
                        "function": {
                            "name": "undeclared" if value["model"] == "stub-invalid" else "add",
                            "arguments": '{"a":17,"b":25}',
                        },
                    }
                ]
            }
            finish = "tool_calls"
        for part in [
            {"choices": [{"delta": chunk, "finish_reason": None}]},
            {"choices": [{"delta": {}, "finish_reason": finish}]},
        ]:
            self.wfile.write(("data: " + json.dumps(part) + "\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")


def completed(app, id):
    result = wait(lambda: app.request("/chats/" + id), lambda x: not x["active"], seconds=90)
    assert result["messages"][-1]["state"] == "succeeded", result
    return result


def check():
    with Personal() as app:
        app.setup()
        prepare(app)
        fn = app.approve(app.solution("def add(a: int, b: int) -> int:\n    return a + b\n"))
        auto = publish(app, [tool(fn)], name="Chat calculator")
        c = app.request("/chats", {"backend": "local", "model": PROFILE, "agent_id": auto["id"]})
        app.request("/chats/" + c["id"] + "/send", {"text": "Use add to calculate 17 + 25."})
        c = completed(app, c["id"])
        assert any(t["type"] == "tool_result" and "42" in t["tool_view"]["content"] for t in c["messages"][-1]["trace"])
        app.request("/chats/" + c["id"] + "/send", {"text": "Use add to add 10 to the previous Function result."})
        c = completed(app, c["id"])
        assert any(t["type"] == "tool_result" and "52" in t["tool_view"]["content"] for t in c["messages"][-1]["trace"])
        ask = publish(
            app,
            [tool(fn, "ask")],
            name="Chat approval",
            instructions="Use add for arithmetic. If its call is denied, explain that you cannot perform it; do not request the denied action again.",
        )
        a = app.request("/chats", {"backend": "local", "model": PROFILE, "agent_id": ask["id"]})
        app.request("/chats/" + a["id"] + "/send", {"text": "Use add to calculate 17 + 25."})
        a = wait(
            lambda: app.request("/chats/" + a["id"]),
            lambda x: x["messages"][-1]["state"] == "waiting_for_answer",
            seconds=60,
        )
        before = a["messages"][-1]["approval_run"]
        app.stop()
        app.start()
        a = app.request("/chats/" + a["id"])
        r = a["messages"][-1]["approval_run"]
        p = r["pending"]
        assert p["id"] == before["pending"]["id"] and p["digest"] == before["pending"]["digest"]
        app.request(
            "/chats/" + a["id"] + "/decision",
            {
                "operation_id": operation(),
                "expected_revision": r["revision"],
                "pending_id": p["id"],
                "pending_digest": p["digest"],
                "decision": "deny",
            },
        )
        a = completed(app, a["id"])
        trace = a["messages"][-1]["trace"]
        assert any(t["type"] == "approval_decision" and t["decision"] == "deny" for t in trace) and not any(
            t["type"] == "tool_start" for t in trace
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        Stub.calls = []
        try:
            provider = app.request(
                "/chat-providers",
                {"name": "Agent loopback", "base_url": f"http://127.0.0.1:{server.server_port}/v1", "api_key": KEY},
            )
            remote = app.request(
                "/chats",
                {"backend": "remote", "provider_id": provider["id"], "model": "stub-agent", "agent_id": auto["id"]},
            )
            try:
                app.request("/chats/" + remote["id"] + "/send", {"text": "Use add for 17 + 25."})
            except APIError as exc:
                assert exc.status == 403 and exc.value["error"]["code"] == "remote_tools_not_allowed"
            else:
                raise AssertionError("Remote tools ran without permission")
            assert not Stub.calls
            try:
                app.request("/chats/" + remote["id"], {"allow_remote_tools": True}, method="PATCH")
            except APIError as exc:
                assert exc.status == 409 and exc.value["error"]["code"] == "remote_tools_confirmation_required"
            else:
                raise AssertionError("Remote result transfer lacks explicit confirmation")
            app.request(
                "/chats/" + remote["id"], {"allow_remote_tools": True, "confirm_remote_tools": True}, method="PATCH"
            )
            app.request("/chats/" + remote["id"] + "/send", {"text": "Use add for 17 + 25."})
            remote = completed(app, remote["id"])
            assert "42" in remote["messages"][-1]["content"] and len(Stub.calls) == 2
            bad = app.request(
                "/chats",
                {"backend": "remote", "provider_id": provider["id"], "model": "stub-invalid", "agent_id": auto["id"]},
            )
            app.request(
                "/chats/" + bad["id"], {"allow_remote_tools": True, "confirm_remote_tools": True}, method="PATCH"
            )
            app.request("/chats/" + bad["id"] + "/send", {"text": "Invalid tool fixture"})
            bad = wait(lambda: app.request("/chats/" + bad["id"]), lambda x: not x["active"], seconds=20)
            assert (
                bad["messages"][-1]["state"] == "failed"
                and bad["messages"][-1]["error"]
                and not any(t["type"] == "tool_start" for t in bad["messages"][-1]["trace"])
            )
            limited = app.request(
                "/chats",
                {"backend": "remote", "provider_id": provider["id"], "model": "stub-length", "agent_id": auto["id"]},
            )
            app.request(
                "/chats/" + limited["id"], {"allow_remote_tools": True, "confirm_remote_tools": True}, method="PATCH"
            )
            app.request("/chats/" + limited["id"] + "/send", {"text": "Length fixture"})
            limited = wait(lambda: app.request("/chats/" + limited["id"]), lambda x: not x["active"], seconds=20)
            assert (
                limited["messages"][-1]["state"] == "length_limit"
                and limited["messages"][-1]["content"] == "A partial answer"
            )
            limited = wait(lambda: app.request("/chats/" + limited["id"]), lambda x: not x["active"], seconds=20)
            assert (
                limited["messages"][-1]["state"] == "length_limit"
                and limited["messages"][-1]["content"] == "A partial answer"
            )
            assert not any(t["type"] == "tool_start" for t in limited["messages"][-1]["trace"])
            assert all(KEY not in json.dumps(v) for v in [remote, app.request("/chats/" + remote["id"] + "/export")])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)


if __name__ == "__main__":
    main(56, check)
