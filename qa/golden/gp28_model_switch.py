#!/usr/bin/env python3
from support import Personal, main, operation, wait
from model_support import prepare
from agent_support import publish, finish
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import json
import os
import time
from pathlib import Path

PROFILES = ["qwen3.6-35b-a3b", "qwen3.5-4b"]


def check():
    with Personal() as app:
        app.setup()
        note = app.approve(
            app.solution('def get_note() -> str:\n    import time\n    time.sleep(1)\n    return "Meeting at 10"\n')
        )
        agents = []
        for profile in PROFILES:
            prepare(app, profile)
            a = publish(app, [], name="switch-" + profile, instructions="Reply briefly in English. Do not use tools.")
            definition = {**a["definition"], "model_profile": profile}
            a = app.request("/agents", {"operation_id": operation(), "agent_id": None, "definition": definition})
            agents.append(
                app.request(
                    "/agents/" + a["id"] + "/approve",
                    {"operation_id": operation(), "definition_digest": a["definition_digest"]},
                )
            )
        resources = app.request("/resources")
        app.request(
            "/resource-policy",
            {
                "schema_version": 1,
                "operation_id": operation(),
                "expected_revision": resources["policy"]["revision"],
                "limits": resources["resource_presets"]["balanced"],
            },
            method="PATCH",
        )

        def start(a):
            return app.request(
                "/agents/runs",
                {"operation_id": operation(), "agent_id": a["id"], "prompt": "Say hello in one short sentence."},
            )

        for a in agents:
            assert finish(app, start(a))["answer"]
        runs = [start(a) for a in agents]
        for run in runs:
            assert finish(app, run)["answer"]
        # Cold parallel admission, including a real Function effect from both models.
        cold = []
        for a in agents:
            d = {
                **a["definition"],
                "name": "cold-" + a["definition"]["model_profile"],
                "instructions": "You MUST call get_note once, then report the meeting time in English. /no_think",
                "tools": [
                    {"name": "get_note", "engine": "native", "function_ref": note["function_ref"], "approval": "auto"}
                ],
            }
            v = app.request("/agents", {"operation_id": operation(), "agent_id": None, "definition": d})
            cold.append(
                app.request(
                    "/agents/" + v["id"] + "/approve",
                    {"operation_id": operation(), "definition_digest": v["definition_digest"]},
                )
            )
        limits = {**app.request("/resources")["policy"]["limits"], "memory_cap_bytes": 65 << 30}
        resources = app.request("/resources")
        app.request(
            "/resource-policy",
            {
                "schema_version": 1,
                "operation_id": operation(),
                "expected_revision": resources["policy"]["revision"],
                "limits": limits,
            },
            method="PATCH",
        )
        unloaded = app.request("/local-ai/runtime/unload", {})
        assert unloaded["exit_confirmed"] and unloaded["reservation"]["memory_bytes"] == 0, unloaded
        barrier = Barrier(2)

        def cold_start(a):
            barrier.wait(timeout=5)
            return app.request(
                "/agents/runs",
                {
                    "operation_id": operation(),
                    "agent_id": a["id"],
                    "prompt": "Call get_note and tell me the meeting time.",
                },
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            runs = list(pool.map(cold_start, cold))
        observations = []
        terminal = {
            "succeeded",
            "failed",
            "unknown",
            "cancelled",
            "budget_time",
            "budget_steps",
            "budget_tokens",
            "budget_tool_calls",
            "revoked",
        }
        deadline = time.monotonic() + 120
        while True:
            current = [app.request("/agents/runs/" + r["id"]) for r in runs]
            runtime = app.request("/local-ai/runtime")
            observations.append(
                {"states": [r["state"] for r in current], "reserved_bytes": runtime["reservation"]["memory_bytes"]}
            )
            assert runtime["reservation"]["memory_bytes"] <= 65 << 30, runtime
            for waiting in current:
                if waiting["state"] == "queued":
                    assert waiting["queue_position"] >= 1 and waiting["starts_automatically"]
                    assert "Starts automatically" in waiting["queue_reason"]
                    assert "reservations exceed" not in waiting["queue_reason"]
            assert not any(r["state"] in terminal - {"succeeded"} for r in current), current
            if all(r["state"] == "succeeded" for r in current):
                break
            assert time.monotonic() < deadline, current
            time.sleep(0.05)
        for r in current:
            assert r["end_confirmed"] and r["answer"]
            assert len([t for t in r["trace"] if t["type"] == "tool_result" and t["name"] == "get_note"]) == 1, r
        assert any("queued" in o["states"] for o in observations), observations
        out = Path(os.environ.get("SPL_GOLDEN_EVIDENCE", "qa/evidence/round-followup"))
        out.mkdir(parents=True, exist_ok=True)
        (out / "gp28-cold-parallel.json").write_text(
            json.dumps({"policy_memory_bytes": 65 << 30, "observations": observations, "runs": current}, indent=2)
        )
        # Preview uses the same queue, not a model_busy failure.
        runs = [
            app.request(
                "/local-ai/chat",
                {
                    "profile_id": p,
                    "session_id": p,
                    "messages": [{"role": "user", "content": "Reply hello."}],
                    "tools": [],
                    "max_tokens": 64,
                    "cache": False,
                },
            )
            for p in PROFILES
        ]
        assert any(r["state"] == "queued" for r in runs)
        for run in runs:
            end = wait(
                lambda: app.request("/local-ai/generations/" + run["id"]),
                lambda r: r["state"] in {"succeeded", "failed", "unknown"},
                seconds=180,
            )
            assert end["state"] == "succeeded" and end["request_end_confirmed"], end


if __name__ == "__main__":
    main(28, check)
