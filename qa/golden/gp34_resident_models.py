#!/usr/bin/env python3
"""B1: actual native generation intervals must intersect, not just queued runs."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import os
import time
from support import Personal, main, operation, wait, APIError
from model_support import prepare
from agent_support import publish, finish, pending, decide

PROFILES = ["qwen3.6-35b-a3b", "qwen3.5-4b"]


def check():
    with Personal() as app:
        for profile in PROFILES:
            prepare(app, profile)
        r = app.request("/resources")
        limits = {**r["resource_presets"]["balanced"], "memory_cap_bytes": 65 << 30}
        app.request(
            "/resource-policy",
            {
                "schema_version": 1,
                "operation_id": operation(),
                "expected_revision": r["policy"]["revision"],
                "limits": limits,
            },
            method="PATCH",
        )
        for profile in PROFILES:
            app.request("/local-ai/runtime/load", {"profile_id": profile})
        live = app.request("/local-ai/runtime")
        loaded = [m for m in live.get("models", []) if m["state"] == "loaded"]
        assert {m["profile_id"] for m in loaded} == set(PROFILES), live
        assert len({m["process_identity"]["pid"] for m in loaded}) == 2
        assert live["reservation"]["memory_bytes"] <= 65 << 30
        agents = []
        for profile in PROFILES:
            a = publish(
                app,
                [],
                name="parallel-" + profile,
                instructions="Write in English, no tools. Follow the requested length precisely.",
            )
            a = app.request(
                "/agents",
                {
                    "operation_id": operation(),
                    "agent_id": None,
                    "definition": {**a["definition"], "model_profile": profile},
                },
            )
            agents.append(
                app.request(
                    "/agents/" + a["id"] + "/approve",
                    {"operation_id": operation(), "definition_digest": a["definition_digest"]},
                )
            )

        def start(a):
            return app.request(
                "/agents/runs",
                {
                    "operation_id": operation(),
                    "agent_id": a["id"],
                    "prompt": "Write 30 numbered observations about forests, each exactly eight words. Stop after item 30.",
                },
            )

        with ThreadPoolExecutor(2) as pool:
            runs = list(pool.map(start, agents))
        finished = [finish(app, r, seconds=180) for r in runs]
        generations = []
        for run in finished:
            assert len(run["answer"]) > 400, run
            event = next(t for t in run["trace"] if t["type"] == "model")
            g = app.request("/local-ai/generations/" + event["generation_id"])
            assert g["request_end_confirmed"] and g["first_token_at"] < g["ended_at"], g
            generations.append(g)
        overlap = min(g["ended_at"] for g in generations) - max(g["first_token_at"] for g in generations)
        assert overlap > 0, generations
        assert app.request("/local-ai/runtime")["reservation"]["memory_bytes"] <= 65 << 30
        # Two idle candidates: touch the large one, then force a third cached
        # profile through N=2. Only the older, unpinned 4B may be evicted.
        prepare(app, "gpt-oss-20b")
        policy = app.request("/resources")["policy"]
        limits = {**policy["limits"], "model_resident_limit": 2}
        app.request(
            "/resource-policy",
            {
                "schema_version": 1,
                "operation_id": operation(),
                "expected_revision": policy["revision"],
                "limits": limits,
            },
            method="PATCH",
        )
        app.request("/local-ai/runtime/load", {"profile_id": PROFILES[0]})
        app.request("/local-ai/runtime/load", {"profile_id": "gpt-oss-20b"})
        lru = app.request("/local-ai/runtime")
        by_id = {m["profile_id"]: m for m in lru["models"]}
        assert by_id[PROFILES[1]]["state"] == "unloaded" and by_id[PROFILES[1]]["exit_confirmed"], lru
        assert by_id[PROFILES[0]]["process_identity"] == loaded[0]["process_identity"], lru
        assert by_id["gpt-oss-20b"]["state"] == "loaded", lru
        app.request("/local-ai/runtime/unload", {})
        assert app.request("/local-ai/runtime")["exit_confirmed"]
        # A human wait keeps an idle model softly, but yields to a competing request.
        app.setup()
        fn = app.approve(app.solution("def read_value() -> int:\n    return 41\n"))
        a = publish(
            app,
            [{"name": "read_value", "engine": "native", "function_ref": fn["function_ref"], "approval": "ask"}],
            name="pinned-reader",
            instructions="You MUST call read_value once before answering. /no_think",
        )
        policy = app.request("/resources")["policy"]
        limits = {**policy["limits"], "model_resident_limit": 1}
        app.request(
            "/resource-policy",
            {
                "schema_version": 1,
                "operation_id": operation(),
                "expected_revision": policy["revision"],
                "limits": limits,
            },
            method="PATCH",
        )
        r = app.request(
            "/agents/runs",
            {"operation_id": operation(), "agent_id": a["id"], "prompt": "Read the value using read_value."},
        )
        hold = pending(app, r)
        app.request("/local-ai/runtime/load", {"profile_id": PROFILES[1], "idle_seconds": 1})
        queued = app.request(
            "/local-ai/chat",
            {
                "profile_id": "gpt-oss-20b",
                "session_id": "pinned-wait",
                "messages": [{"role": "user", "content": "Say hello."}],
                "tools": [],
                "max_tokens": 64,
                "cache": False,
            },
        )
        waiting = wait(
            lambda: app.request("/local-ai/generations/" + queued["id"]),
            lambda g: g["request_end_confirmed"],
            seconds=120,
        )
        assert waiting["state"] == "succeeded" and waiting["text"], {
            k: waiting.get(k) for k in ("state", "error_code", "error", "queue_reason")
        }
        after = app.request("/local-ai/runtime")
        small = next(m for m in after["models"] if m["profile_id"] == PROFILES[1])
        assert small["state"] == "unloaded" and small["exit_confirmed"]
        assert app.request("/agents/runs/" + r["id"])["state"] == "waiting_for_answer"
        decide(app, hold, "approve")
        continued = finish(app, r, seconds=120)
        assert continued["state"] == "succeeded" and continued["end_confirmed"]
        restored = next(m for m in app.request("/local-ai/runtime")["models"] if m["profile_id"] == PROFILES[1])
        assert restored["state"] == "loaded" and restored["configuration"] == continued["model_configuration"]
        # Cancellation still proves END for an explicitly cancelled waiting run.
        again = app.request(
            "/agents/runs",
            {"operation_id": operation(), "agent_id": a["id"], "prompt": "Read the value using read_value."},
        )
        pending(app, again)
        app.request("/agents/runs/" + again["id"] + "/cancel", {})
        cancelled = wait(
            lambda: app.request("/agents/runs/" + again["id"]), lambda x: x["state"] == "cancelled", seconds=5
        )
        assert cancelled["end_confirmed"]
        app.request("/local-ai/runtime/unload", {})
        out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "gp34-parallel.json").write_text(
            json.dumps(
                {
                    "overlap_seconds": overlap,
                    "reservation": live["reservation"],
                    "resident_models": loaded,
                    "generations": generations,
                    "lru": lru,
                    "pinned_wait": waiting,
                    "cancelled": cancelled,
                    "after_pin_release": after,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main(34, check)
