#!/usr/bin/env python3
"""Draft product structured-output canaries; no hidden retry, cached models only."""

from pathlib import Path
import json
import os
import secrets
import time
from support import Personal, main, operation, wait, APIError
from model_support import prepare
from agent_support import finish

PROFILES = ["qwen3.6-35b-a3b", "qwen3.5-4b", "gpt-oss-20b"]


def canary():
    value = "canary-" + secrets.token_hex(12)
    return value, {
        "type": "object",
        "additionalProperties": False,
        "required": ["confirmation"],
        "properties": {"confirmation": {"type": "string", "enum": [value]}},
    }


def recorded_finish(app, run, **kwargs):
    try:
        return finish(app, run, **kwargs)
    except AssertionError:
        saved = app.request("/agents/runs/" + run["id"])
        generations = [
            app.request("/local-ai/generations/" + e["generation_id"]) for e in saved["trace"] if e.get("generation_id")
        ]
        out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "gp37-agent-failure.json").write_text(json.dumps({"run": saved, "generations": generations}, indent=2))
        raise


def check():
    from spl import SPLClient

    observations = []
    with Personal() as app:
        client = SPLClient(personal_home=app.home)
        resources = app.request("/resources")
        app.request(
            "/resource-policy",
            {
                "schema_version": 1,
                "operation_id": operation(),
                "expected_revision": resources["policy"]["revision"],
                "limits": {**resources["resource_presets"]["balanced"], "memory_cap_bytes": 65 << 30},
            },
            method="PATCH",
        )
        for profile in PROFILES:
            prepare(app, profile)
            for thinking in ["off", "on"]:
                expected, schema = canary()
                prompt = "Return the constrained JSON object."
                assert expected not in prompt
                g = app.request(
                    "/local-ai/generate",
                    {
                        "profile_id": profile,
                        "prompt": prompt,
                        "schema": schema,
                        "thinking": thinking,
                        "max_tokens": 2048,
                    },
                )
                g = wait(
                    lambda: app.request("/local-ai/generations/" + g["id"]),
                    lambda x: x["state"] in {"succeeded", "failed", "cancelled", "unknown"},
                    seconds=180,
                )
                observations.append({"profile": profile, "thinking": thinking, "expected": expected, "generation": g})
                out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
                out.mkdir(parents=True, exist_ok=True)
                (out / "gp37-canaries.json").write_text(json.dumps(observations, indent=2))
                assert g["state"] == "succeeded" and g["request_end_confirmed"], g
                assert g["result"] == {"confirmation": expected}, g
                assert json.loads(g["text"]) == g["result"]
                if thinking == "on":
                    assert g["reasoning"], g
            app.request("/local-ai/runtime/unload", {})
        # SDK facade and an Agent use the same model owner, schema and native END.
        profile = "qwen3.5-4b"
        expected, schema = canary()
        assert client.models.generate(
            "Return the constrained object.", profile=profile, schema=schema, thinking="off"
        ) == {"confirmation": expected}
        a = app.request(
            "/agents",
            {
                "operation_id": operation(),
                "agent_id": None,
                "definition": {
                    "name": "Schema canary",
                    "model_profile": profile,
                    "instructions": "Return the constrained object.",
                    "tools": [],
                    "delegates": [],
                    "output_schema": schema,
                    "thinking": "off",
                    "repair_attempts": 0,
                    "budgets": {"steps": 4, "tokens": 8192, "seconds": 120, "tool_calls": 0, "depth": 0, "fanout": 0},
                },
            },
        )
        a = app.request(
            "/agents/" + a["id"] + "/approve",
            {"operation_id": operation(), "definition_digest": a["definition_digest"]},
        )
        r = recorded_finish(
            app,
            app.request(
                "/agents/runs", {"operation_id": operation(), "agent_id": a["id"], "prompt": "Return the object."}
            ),
        )
        assert (
            r["result"] == {"confirmation": expected} and json.loads(r["answer"]) == r["result"] and r["end_confirmed"]
        )
        assert r["usage"]["steps"] == 1 and len([e for e in r["trace"] if e["type"] == "model"]) == 1
        # A real Function has no owner session credentials and cannot choose arbitrary profiles.
        app.setup()
        source = (
            'from splime_task import client\ndef model_note() -> dict:\n    return client.models.generate("Return the constrained object.", schema='
            + repr(schema)
            + ', thinking="off")\n'
        )
        f = app.request(
            "/python/solutions",
            {
                "operation_id": operation(),
                "source": source,
                "filename": "model_note.py",
                "entrypoint": None,
                "name": None,
                "dependencies": [],
                "provenance": "owner",
                "model_access": {"profiles": ["qwen3.6-35b-a3b"], "calls": 1, "tokens": 4096},
            },
        )
        f = app.approve(f)
        task = app.finish(app.run(f, {}, timeout=120), seconds=150)
        assert task["result"] == {"confirmation": expected} and task["exit_confirmed"], task
        assert task["model_usage"]["calls"] == 1 and 0 < task["model_usage"]["tokens"] <= 4096
        assert all(
            call["request_end_confirmed"] and call["profile_id"] == "qwen3.6-35b-a3b" for call in task["model_calls"]
        )
        # A Function model call inside an Agent spends that lineage's budget once.
        lineages = []
        for thinking in ["off", "on"]:
            a = app.request(
                "/agents",
                {
                    "operation_id": operation(),
                    "agent_id": None,
                    "definition": {
                        "name": "Function model reader " + thinking,
                        "model_profile": profile,
                        "instructions": "You MUST call model_note exactly once, then return the complete confirmation it returns. Never invent it.",
                        "tools": [
                            {
                                "name": "model_note",
                                "engine": "native",
                                "function_ref": f["function_ref"],
                                "approval": "auto",
                            }
                        ],
                        "delegates": [],
                        "output_schema": schema,
                        "thinking": thinking,
                        "repair_attempts": 0,
                        "budgets": {
                            "steps": 6,
                            "tokens": 16384,
                            "seconds": 180,
                            "tool_calls": 2,
                            "depth": 0,
                            "fanout": 0,
                        },
                    },
                },
            )
            a = app.request(
                "/agents/" + a["id"] + "/approve",
                {"operation_id": operation(), "definition_digest": a["definition_digest"]},
            )
            lineage = recorded_finish(
                app,
                app.request(
                    "/agents/runs",
                    {
                        "operation_id": operation(),
                        "agent_id": a["id"],
                        "prompt": "Call model_note and return its confirmation.",
                    },
                ),
                seconds=180,
            )
            fn_calls = [t for t in app.request("/function-tasks")["tasks"] if t.get("agent_run_id") == lineage["id"]]
            assert len(fn_calls) == 1 and fn_calls[0]["result"] == {"confirmation": expected}, fn_calls
            own = [t for t in lineage["trace"] if t["type"] == "model"]
            assert lineage["result"] == {"confirmation": expected} and lineage["usage"]["tool_calls"] == 1, lineage
            assert lineage["usage"]["steps"] == len(own) + fn_calls[0]["model_usage"]["calls"], lineage
            assert (
                lineage["usage"]["tokens"]
                == sum(t["input_tokens"] + t["output_tokens"] for t in own) + fn_calls[0]["model_usage"]["tokens"]
            ), lineage
            lineages.append({"thinking": thinking, "run": lineage, "function_task": fn_calls[0]})
        # Cancellation of a Function requires both Python and accepted model END.
        writer = app.request(
            "/python/solutions",
            {
                "operation_id": operation(),
                "source": 'from splime_task import client\ndef write_notes() -> str:\n    return client.models.generate("Write 100 numbered observations about forests, each eight words.", max_tokens=2048)\n',
                "filename": "write_notes.py",
                "entrypoint": None,
                "name": None,
                "dependencies": [],
                "provenance": "owner",
                "model_access": {"profiles": [profile], "calls": 1, "tokens": 4096},
            },
        )
        writer = app.approve(writer)
        active = app.run(writer, {}, timeout=120)

        def native_started():
            task = app.task(active)
            for call in task.get("model_calls", []):
                if call.get("generation_id"):
                    generation = app.request("/local-ai/generations/" + call["generation_id"])
                    if generation["state"] == "generating" and generation.get("first_token_at"):
                        return generation
            assert task["state"] not in {"failed", "succeeded", "unknown"}, task
            return None

        generation = wait(native_started, bool, seconds=60)
        assert app.request("/python/tasks/" + active["id"] + "/cancel", {})["state"] == "cancelling"
        cancelled = app.finish(active, "cancelled", seconds=15)
        assert (
            cancelled["exit_confirmed"]
            and app.request("/local-ai/generations/" + generation["id"])["request_end_confirmed"]
        )
        assert all(c["request_end_confirmed"] for c in cancelled["model_calls"])
        # A background model call cannot outlive its Python caller or forge a successful result.
        background_source = (
            "from splime_task import client\nimport threading, time, os\nfrom pathlib import Path\n"
            "def public(release_file: str) -> str:\n"
            '    threading.Thread(target=lambda: client.models.generate("Write 100 numbered observations about forests, each eight words.", max_tokens=2048), daemon=True).start()\n'
            "    while not Path(release_file).exists():\n        time.sleep(0.01)\n"
            "    os._exit(0)\n"
        )
        background = app.request(
            "/python/solutions",
            {
                "operation_id": operation(),
                "source": background_source,
                "filename": "background_model.py",
                "entrypoint": None,
                "name": None,
                "dependencies": [],
                "provenance": "owner",
                "model_access": {"profiles": [profile], "calls": 1, "tokens": 4096},
            },
        )
        background = app.approve(background)
        release = app.root / "release-background-worker"
        active = app.run(background, {"release_file": str(release)}, timeout=120)
        background_generation = wait(native_started, bool, seconds=60)
        release.touch()
        early_exit = app.finish(active, "failed", seconds=15)
        assert early_exit["exit_confirmed"] and early_exit["error"]["type"] == "ProcessExited"
        assert early_exit["error"]["exit_code"] == 0
        background_end = app.request("/local-ai/generations/" + background_generation["id"])
        assert background_end["state"] == "cancelled" and background_end["request_end_confirmed"], background_end
        assert all(c["request_end_confirmed"] for c in early_exit["model_calls"])
        denied = app.approve(app.solution(source))
        refused = app.finish(app.run(denied, {}), "failed")
        assert "model access" in refused["error"]["message"].lower() and not refused.get("model_calls"), refused
        try:
            client.models.generate("Return the object.", profile="qwen3-embedding-0.6b", schema=schema, thinking="off")
        except (ValueError, RuntimeError) as exc:
            assert "embedding" in str(exc).lower() or "chat" in str(exc).lower()
        else:
            raise AssertionError("Embedding profile was accepted as a chat model")
        observations.append(
            {
                "agent": r,
                "function": task,
                "lineages": lineages,
                "cancelled": cancelled,
                "early_exit": early_exit,
                "background_end": background_end,
                "permission_refused": refused,
            }
        )
        (out / "gp37-canaries.json").write_text(json.dumps(observations, indent=2))


if __name__ == "__main__":
    main(37, check)
