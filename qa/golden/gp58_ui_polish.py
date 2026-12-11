#!/usr/bin/env python3
"""Continue remains an owner-visible action through restart and safe export."""

from http.server import ThreadingHTTPServer
from threading import Thread
from support import Personal, main, wait
from gp53_remote_conversation import Stub, KEY


def check():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with Personal() as app:
            provider = app.request(
                "/chat-providers",
                {
                    "name": "Continuation fixture",
                    "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                    "api_key": KEY,
                },
            )
            c = app.request("/chats", {"backend": "remote", "provider_id": provider["id"], "model": "stub-chat"})
            app.request("/chats/" + c["id"] + "/send", {"text": "length-test"})
            c = wait(lambda: app.request("/chats/" + c["id"]), lambda c: not c["active"], seconds=10)
            assert c["messages"][-1]["state"] == "length_limit"
            app.request("/chats/" + c["id"] + "/send", {"continue": True})
            c = wait(lambda: app.request("/chats/" + c["id"]), lambda c: not c["active"], seconds=10)
            assert c["messages"][-1]["state"] == "succeeded" and c["messages"][-2]["action"] == "continue"
            assert c["messages"][-1]["end_confirmed"]
            app.stop()
            app.start()
            saved = app.request("/chats/" + c["id"])
            assert saved["messages"] == c["messages"]
            exported = app.request("/chats/" + c["id"] + "/export")["content"]
            assert "## Action\n\nContinued response" in exported and "## User\n\nContinue immediately" not in exported
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)


if __name__ == "__main__":
    main(58, check)
