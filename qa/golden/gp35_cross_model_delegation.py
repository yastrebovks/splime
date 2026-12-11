#!/usr/bin/env python3
"""4B coordinator ->35B worker, single shared budget and lineage cancellation."""

from pathlib import Path
import json
import os
import secrets
import psutil
from support import Personal, main, operation, wait
from model_support import prepare
from agent_support import finish

SMALL = "qwen3.5-4b"
LARGE = "qwen3.6-35b-a3b"


def approved(app, name, profile, instructions, *, tools=None, delegates=None):
    a = app.request(
        "/agents",
        {
            "operation_id": operation(),
            "agent_id": None,
            "definition": {
                "name": name,
                "model_profile": profile,
                "instructions": instructions,
                "tools": tools or [],
                "delegates": delegates or [],
                "repair_attempts": 1,
                "budgets": {"steps": 12, "tokens": 24576, "seconds": 180, "tool_calls": 8, "depth": 2, "fanout": 2},
            },
        },
    )
    return app.request(
        "/agents/" + a["id"] + "/approve", {"operation_id": operation(), "definition_digest": a["definition_digest"]}
    )


def start(app, a, prompt):
    return app.request("/agents/runs", {"operation_id": operation(), "agent_id": a["id"], "prompt": prompt})


def check():
    with Personal() as app:
        app.setup()
        for p in [SMALL, LARGE]:
            prepare(app, p)
        r = app.request("/resources")
        app.request(
            "/resource-policy",
            {
                "schema_version": 1,
                "operation_id": operation(),
                "expected_revision": r["policy"]["revision"],
                "limits": {**r["resource_presets"]["balanced"], "memory_cap_bytes": 65 << 30},
            },
            method="PATCH",
        )
        value = "orchid-brook-" + secrets.token_hex(8)
        fn = app.approve(app.solution("def get_note() -> str:\n    return " + repr(value) + "\n"))
        child = approved(
            app,
            "Large note reader",
            LARGE,
            "You MUST call get_note exactly once before answering. The private note is available only from that Function. After receiving it, report the complete note without changing any characters. Never invent a note. /no_think",
            tools=[{"name": "get_note", "engine": "native", "function_ref": fn["function_ref"], "approval": "auto"}],
        )
        parent = approved(
            app,
            "Small coordinator",
            SMALL,
            "You MUST call helper exactly once for this task. Pass the owner's complete request as the prompt, not just a Function name. Then report the complete note returned by helper without changing any characters. /no_think",
            delegates=[{"name": "helper", "agent_ref": child["agent_ref"]}],
        )
        done = finish(
            app,
            start(
                app,
                parent,
                "Ask helper to call get_note and read the private note. Report the complete note exactly as retrieved.",
            ),
            seconds=180,
        )
        assert len(done["children"]) == 1, done
        c = app.request("/agents/runs/" + done["children"][0])
        calls = [t for t in app.request("/function-tasks")["tasks"] if t.get("agent_run_id") == c["id"]]
        out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "gp35-observed.json").write_text(
            json.dumps({"parent": done, "child": c, "expected_value": value, "function_calls": calls}, indent=2)
        )
        assert value in done["answer"], done
        assert c["state"] == "succeeded" and value in c["answer"], c
        assert c["model_profile"] == LARGE and done["model_profile"] == SMALL
        assert c["root_run_id"] == done["id"] and c["parent_run_id"] == done["id"]
        assert c["usage"]["tool_calls"] == 1, c
        assert len(calls) == 1 and calls[0]["result"] == value and calls[0]["root_run_id"] == done["id"]
        value_child = c
        own = [t for t in done["trace"] if t["type"] == "model"]
        expected = {
            "steps": len(own) + c["usage"]["steps"],
            "tokens": sum(t["input_tokens"] + t["output_tokens"] for t in own) + c["usage"]["tokens"],
            "tool_calls": 1 + c["usage"]["tool_calls"],
        }
        assert done["usage"] == expected, (done["usage"], expected)
        assert all(done["usage"][k] <= done["budgets"][k] for k in expected)
        assert all(v == 0 for v in done["reserved_for_children"].values())
        assert (
            len([t for t in done["trace"] if t["type"] == "delegate_start"])
            == len([t for t in done["trace"] if t["type"] == "delegate_result"])
            == 1
        )
        # Cancellation is sent only after the other-profile child is genuinely
        # generating. Both lineage states require positive native request END.
        writer = approved(
            app, "Large writer", LARGE, "Write the requested numbered observations. Never use tools. /no_think"
        )
        coordinator = approved(
            app,
            "Writer coordinator",
            SMALL,
            "You MUST delegate the complete request to helper once, then report its response. /no_think",
            delegates=[{"name": "helper", "agent_ref": writer["agent_ref"]}],
        )
        active = start(
            app, coordinator, "Ask helper to write 100 numbered observations about forests, each exactly eight words."
        )

        def generating_child():
            p = app.request("/agents/runs/" + active["id"])
            if not p["children"]:
                return None
            c = app.request("/agents/runs/" + p["children"][0])
            a = c.get("active") or {}
            if a.get("kind") != "model":
                return None
            g = app.request("/local-ai/generations/" + a["id"])
            return (c, g) if g["state"] == "generating" and g.get("first_token_at") else None

        c, g = wait(generating_child, bool, seconds=90)
        assert app.request("/agents/runs/" + active["id"] + "/cancel", {})["state"] == "cancelling"
        stopped = finish(app, active, "cancelled", seconds=15)
        child_end = app.request("/agents/runs/" + c["id"])
        assert child_end["state"] == "cancelled" and child_end["end_confirmed"] and stopped["end_confirmed"]
        assert app.request("/local-ai/generations/" + g["id"])["request_end_confirmed"]
        assert all(v == 0 for v in stopped["reserved_for_children"].values())
        assert stopped["usage"]["tool_calls"] == 1 + child_end["usage"]["tool_calls"]
        assert all(stopped["usage"][k] <= stopped["budgets"][k] for k in expected)
        out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
        out.mkdir(parents=True, exist_ok=True)
        evidence = {
            "parent": done,
            "child": value_child,
            "expected_value": value,
            "expected_usage": expected,
            "cancelled_parent": stopped,
            "cancelled_child": child_end,
        }
        residents = [m for m in app.request("/local-ai/runtime")["models"] if m["state"] == "loaded"]
        assert {m["profile_id"] for m in residents} == {SMALL, LARGE}
        app.stop()
        assert app.proc.returncode == 0, "Two-model shutdown did not complete gracefully"
        for model in residents:
            identity = model["process_identity"]
            try:
                process = psutil.Process(identity["pid"])
            except psutil.NoSuchProcess:
                continue
            assert process.create_time() != identity["started_at"] or process.status() == psutil.STATUS_ZOMBIE
        checkpoints = [app.home / "local-ai/runtime.json", *(app.home / "local-ai/runtimes").glob("*/runtime.json")]
        assert all(json.loads(path.read_text())["exit_confirmed"] for path in checkpoints)
        evidence["shutdown_end_confirmed"] = True
        (out / "gp35-delegation.json").write_text(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main(35, check)
