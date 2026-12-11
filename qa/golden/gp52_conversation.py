#!/usr/bin/env python3
"""Real cached local model; normal queue, persisted history and confirmed END."""

from support import Personal, main, wait
from model_support import prepare, PROFILE


def turn(app, entity, text):
    app.request("/chats/" + entity + "/send", {"text": text})
    saved = wait(lambda: app.request("/chats/" + entity), lambda c: not c.get("active"), seconds=180)
    assert saved["messages"][-1]["state"] == "succeeded", saved
    assert saved["messages"][-1]["end_confirmed"], saved
    return saved


def check():
    with Personal() as app:
        prepare(app)
        chat = app.request(
            "/chats", {"backend": "local", "model": PROFILE, "system_prompt": "Answer briefly.", "context_window": 1024}
        )
        entity = chat["id"]
        # Reserve the original 256-token output allowance for the 680-token
        # trimming fixture; iteration2's larger default is checked in GP55.
        app.request("/chats/" + entity, {"settings": {"max_tokens": 256}}, method="PATCH")
        turn(app, entity, "Remember this: my pet is named Juniper. Reply OK.")
        app.stop()
        app.start()
        saved = turn(app, entity, "What is my pet named?")
        assert "juniper" in saved["messages"][-1]["content"].lower(), saved
        app.request("/chats/" + entity + "/send", {"text": "Write a very long story, at least 2000 words."})
        wait(
            lambda: app.request("/chats/" + entity),
            lambda c: c.get("active") and c["messages"][-1]["state"] == "generating",
            seconds=90,
        )
        app.request("/chats/" + entity + "/stop", {})
        saved = wait(lambda: app.request("/chats/" + entity), lambda c: not c.get("active"), seconds=30)
        assert saved["messages"][-1]["state"] == "cancelled" and saved["messages"][-1]["end_confirmed"], saved
        saved = turn(app, entity, " ".join(["context"] * 680) + " Reply OK.")
        assert saved["context"]["dropped_turns"] > 0 and saved["context"]["notice"], saved


if __name__ == "__main__":
    main(52, check)
