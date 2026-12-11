#!/usr/bin/env python3
from support import Personal, main
from model_support import prepare, chat


def check():
    with Personal() as app:
        prepare(app)
        messages = [
            {"role": "system", "content": "You are a precise assistant. " * 120},
            {"role": "user", "content": "Say hello. /no_think"},
        ]
        cold = chat(app, session="first", messages=messages)
        warm = chat(app, session="first", messages=messages)
        other = chat(app, session="second", messages=messages)
        off = chat(app, session="first", messages=messages, cache=False)
        assert warm["cache_tokens"] > 0 and warm["ttft_seconds"] < cold["ttft_seconds"], (cold, warm)
        assert other["cache_erased"] and other["cache_tokens"] <= 1
        assert off["cache_erased"] and off["cache_tokens"] <= 1
        assert cold["owner_session_digest"] != other["owner_session_digest"]
        app.request("/local-ai/runtime/unload", {})
        assert app.request("/local-ai/runtime")["exit_confirmed"]
        with Personal() as other_owner:
            prepare(other_owner)
            isolated = chat(other_owner, session="first", messages=messages)
            assert isolated["owner_session_digest"] != cold["owner_session_digest"]
            assert isolated["cache_erased"] and isolated["cache_tokens"] <= 1
            assert isolated["process_identity"] != cold["process_identity"]


if __name__ == "__main__":
    main(20, check)
