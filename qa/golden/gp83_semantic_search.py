#!/usr/bin/env python3
"""Opt-in resident semantic search; lexical evaluation remains independent."""

import time
from support import Personal, main
from model_support import prepare
from task_models_support import note


def check():
    with Personal() as app:
        profile = "qwen3-embedding-0.6b"
        prepare(app, profile)
        assert app.request("/experience/preferences")["semantic_search"] is False
        app.request("/experience/preferences", {"semantic_profile": profile, "semantic_search": True})
        start = time.monotonic()
        cold = app.request("/search?q=recording&scope=models")
        cold_seconds = time.monotonic() - start
        runtime = app.request("/local-ai/runtime")
        assert all(
            r["state"] == "unloaded" and r["exit_confirmed"] for r in runtime["models"] if r["profile_id"] == profile
        )
        assert not any("semantic description" in row["matched"] for row in cold["results"])
        app.request("/local-ai/embeddings", {"profile_id": profile, "texts": ["A recording of a meeting"]})
        attempts = []
        hybrid = False
        for i in range(100):
            start = time.monotonic()
            result = app.request("/search?q=recording&scope=models")
            elapsed = time.monotonic() - start
            hybrid = any("semantic description" in row["matched"] for row in result["results"])
            attempts.append(elapsed)
            if hybrid:
                break
            time.sleep(0.01)
        assert hybrid, {"attempts": len(attempts), "max_seconds": max(attempts)}
        app.request("/experience/preferences", {"semantic_search": False})
        result = app.request("/search?q=recording&scope=models")
        assert not any("semantic description" in row["matched"] for row in result["results"])
        note(
            83,
            {
                "default_off": True,
                "nonresident_no_load": "PASS",
                "cold_search_seconds": cold_seconds,
                "model": profile,
                "incremental_requests": len(attempts),
                "resident_request_seconds": attempts,
                "rrf_k": 60,
                "disabled_complete_lexical": "PASS",
                "quality": "Functional retrieval check; not a quality benchmark",
                "placement": "host Metal on macOS",
            },
        )


if __name__ == "__main__":
    main(83, check)
