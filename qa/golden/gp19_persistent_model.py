#!/usr/bin/env python3
from support import Personal, main, wait
from model_support import prepare, chat, PROFILE


def check():
    with Personal() as app:
        prepare(app)
        app.request("/local-ai/runtime/load", {"profile_id": PROFILE, "idle_seconds": 2})
        a = chat(app)
        b = chat(app)
        assert a["process_identity"] == b["process_identity"] and a["text"] and b["text"]
        assert b["request_end_confirmed"] and not b["process_exit_confirmed"]
        live = app.request("/local-ai/runtime")
        assert live["reservation"]["memory_bytes"] > 0 and live["state"] == "loaded"
        ended = wait(lambda: app.request("/local-ai/runtime"), lambda x: x["state"] == "unloaded", seconds=12)
        assert ended["exit_confirmed"] and ended["reservation"]["memory_bytes"] == 0


if __name__ == "__main__":
    main(19, check)
