#!/usr/bin/env python3
"""B8 real Docker provenance, strict boundaries, Ask, errors, OOM and owner loss."""

from pathlib import Path
import ast
import json
import os
import secrets
import urllib.request
from support import Personal, main, operation, wait, APIError
from model_support import prepare
from agent_support import finish


def save(app, source, profile=None, *, family=None):
    body = {
        "operation_id": operation(),
        "source": source,
        "filename": "external.py",
        "entrypoint": None,
        "name": None,
        "dependencies": [],
        "provenance": "generated",
    }
    if profile:
        body["sandbox_profile"] = profile
    return app.request("/functions/" + family + "/versions" if family else "/python/solutions", body)


def approve(app, f):
    return app.request(
        "/functions/" + f["id"] + "/approve-sandbox",
        {
            "operation_id": operation(),
            "source_digest": f["source_digest"],
            "sandbox_digest": f["sandbox_digest"],
            "confirmations": f["sandbox_weakenings"],
        },
    )


def proof(app, t):
    path = app.home / "python/tasks" / t["id"] / "docker-ownership.json"
    saved = json.loads(path.read_text())
    assert t["exit_confirmed"] and saved["end_confirmed"] and saved["end_facts"]
    assert all(f["state"]["Running"] is False for f in saved["end_facts"])
    return {k: saved[k] for k in ["end_confirmed", "end_facts"]}


def agent(app, source, *, name):
    profile = app.request("/sandbox/defaults")["profile"]
    a = app.request(
        "/agents",
        {
            "operation_id": operation(),
            "agent_id": None,
            "definition": {
                "name": name,
                "model_profile": "qwen3.5-4b",
                "instructions": "You MUST call propose_function exactly once with the complete Python source supplied by the user and dependencies=[]. Copy every statement, including raise; do not catch exceptions or replace them with a return. After the tool result, report it honestly. Do not propose any other code. /no_think",
                "tools": [],
                "delegates": [],
                "repair_attempts": 0,
                "thinking": "off",
                "budgets": {"steps": 4, "tokens": 8192, "seconds": 120, "tool_calls": 1, "depth": 0, "fanout": 0},
                "propose_function": {
                    "approval": "ask",
                    "profile": profile,
                    "auto_confirmed": False,
                    "confirmations": [],
                },
            },
        },
    )
    a = app.request(
        "/agents/" + a["id"] + "/approve", {"operation_id": operation(), "definition_digest": a["definition_digest"]}
    )
    # Use the product's public sampling controls for this exact-source probe.
    # The model still proposes real code, which is reviewed before any effect.
    chat = app.request("/chats", {"backend": "local", "model": "qwen3.5-4b", "agent_id": a["id"]})
    settings = app.request("/chats/" + chat["id"] + "/settings")["settings"]
    settings.update(
        temperature=0.0, seed=41, max_tokens=1024, presence_penalty=0.0, frequency_penalty=0.0, repeat_penalty=1.0
    )
    app.request("/chats/" + chat["id"], {"settings": settings, "confirm_reload": True}, method="PATCH")
    chat = app.request(
        "/chats/" + chat["id"] + "/send",
        {
            "text": "Use propose_function exactly once with this complete source:\n```python\n"
            + source
            + "```\nThen report the tool result honestly."
        },
    )
    r = {"id": chat["active"]}
    r = wait(
        lambda: app.request("/agents/runs/" + r["id"]),
        lambda x: x["state"] in {"waiting_for_answer", "succeeded", "failed", "unknown"},
        seconds=90,
    )
    assert r["state"] == "waiting_for_answer" and r["pending"]["kind"] == "sandbox_code", r
    assert r["pending"]["dependencies"] == [] and r["pending"]["sandbox_profile"]["network"]["mode"] == "none"
    assert r["usage"]["tool_calls"] == 1 and r["active"] is None
    before = [t for t in app.request("/function-tasks")["tasks"] if t.get("agent_run_id") == r["id"]]
    assert not before
    p = r["pending"]
    assert ast.dump(ast.parse(p["source"]), include_attributes=False) == ast.dump(
        ast.parse(source), include_attributes=False
    ), {"requested_source": source, "proposed_source": p["source"]}
    proposal = next(step for step in r["trace"] if step["type"] == "model")
    native = app.request("/local-ai/generations/" + proposal["generation_id"])["native_request_options"]
    assert native["temperature"] == 0.0 and native["seed"] == 41, native
    app.request(
        "/agents/runs/" + r["id"] + "/decision",
        {
            "operation_id": operation(),
            "expected_revision": r["revision"],
            "pending_id": p["id"],
            "pending_digest": p["digest"],
            "decision": "approve",
        },
    )
    ended = finish(app, r, seconds=120)
    tasks = [t for t in app.request("/function-tasks")["tasks"] if t.get("agent_run_id") == r["id"]]
    assert len(tasks) == 1 and tasks[0]["trust_mode"] == "docker_sandbox" and tasks[0]["exit_confirmed"], tasks
    assert ended["end_confirmed"] and ended["usage"]["tool_calls"] == 1
    assert app.request("/functions/" + p["solution_id"])["state"] == "draft"
    observed = proof(app, tasks[0])
    observed.update(approved_source=p["source"], native_request_options=native)
    return ended, tasks[0], observed


def check():
    assert os.environ.get("SPL_GOLDEN_DOCKER") == "1", (
        "B8 requires the explicitly authorized --with-docker gate; no Docker action was performed."
    )
    evidence = {}
    out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
    out.mkdir(parents=True, exist_ok=True)

    def checkpoint():
        (out / "gp41-docker.json").write_text(json.dumps(evidence, indent=2))

    with Personal() as app:
        status = app.request("/sandbox/status")
        assert status["available"], status
        if not status["ready"]:
            request = urllib.request.Request(
                app.origin + "/personal/v1/sandbox/image",
                data=json.dumps({"image": status["image"], "consent": True}).encode(),
                headers=app.headers,
            )
            with app.client.open(request, timeout=190) as response:
                status = json.load(response)["data"]
        assert status["ready"]
        evidence["docker"] = status
        checkpoint()
        profile = app.request("/sandbox/defaults")["profile"]
        assert profile["network"]["mode"] == "none"
        stdlib = app.request(
            "/python/solutions",
            {
                "operation_id": operation(),
                "source": 'def stdlib_probe():\n import os, json, urllib.request, _io, __future__\n return {"ok":True}\n',
                "filename": "stdlib.py",
                "entrypoint": None,
                "name": None,
                "dependencies": ["os", "json", "urllib.request", "_io", "__future__"],
                "provenance": "generated",
            },
        )
        assert stdlib["dependencies"] == [] and len(stdlib["dependency_preview"]["standard_library"]) == 5
        stdlib_task = app.finish(app.run(approve(app, stdlib), {}))
        assert stdlib_task["result"] == {"ok": True} and stdlib_task["exit_confirmed"]
        evidence["stdlib_no_pypi"] = {
            "task": stdlib_task,
            "dependency_preparation_tasks": len(
                [t for t in app.request("/python/tasks") if t.get("engine") == "dependency_preparation"]
            ),
        }
        assert evidence["stdlib_no_pypi"]["dependency_preparation_tasks"] == 0
        suspicious = app.request(
            "/python/solutions",
            {
                "operation_id": operation(),
                "source": "def typo_probe():\n return True\n",
                "filename": "typo.py",
                "entrypoint": None,
                "name": None,
                "dependencies": ["reqeusts"],
                "provenance": "generated",
            },
        )
        try:
            app.request(
                "/functions/" + suspicious["id"] + "/sandbox-dependencies/review",
                {"source_digest": suspicious["source_digest"], "consent_metadata_lookup": True},
            )
        except APIError as exc:
            assert exc.value["error"]["code"] == "suspicious_dependency_confirmation_required"
        else:
            raise AssertionError("Suspicious dependency resolved without separate confirmation")

        assert app.request("/python/environment")["state"] != "ready", (
            "Docker probes must not use a prepared trusted environment"
        )
        marker = app.root / "private-host-marker"
        marker_value = secrets.token_hex(16)
        marker.write_text(marker_value)
        source = """def boundary_probe(marker: str) -> dict:
    import os, socket
    from pathlib import Path
    network=False
    try:
        with socket.create_connection(("1.1.1.1",443),timeout=0.5):network=True
    except OSError:pass
    root_write=False
    try:
        Path("/var/tmp/splime-root-write").write_text("unsafe");root_write=True
    except OSError:pass
    return {"network":network,"host_marker":Path(marker).exists(),"host_ssh":Path("/Users/kirill/.ssh").exists(),"root_write":root_write,"uid":os.getuid(),"home":os.environ.get("HOME"),"owner_env":[k for k in os.environ if k.startswith("SPL_")]}
"""
        f = approve(app, save(app, source))
        t = app.finish(app.run(f, {"marker": str(marker)}, timeout=30))
        v = t["result"]
        assert v == {
            "network": False,
            "host_marker": False,
            "host_ssh": False,
            "root_write": False,
            "uid": 65532,
            "home": "/tmp",
            "owner_env": [],
        }, v
        evidence["strict"] = {"task": t, "proof": proof(app, t)}
        checkpoint()
        # No profile override is accepted as an argument or top-level task field.
        count = len(app.request("/python/tasks"))
        for body in [
            {
                "operation_id": operation(),
                "solution_id": f["id"],
                "arguments": {"marker": str(marker), "sandbox_profile": {}},
                "timeout_seconds": 30,
            },
            {
                "operation_id": operation(),
                "solution_id": f["id"],
                "arguments": {"marker": str(marker)},
                "timeout_seconds": 30,
                "sandbox_profile": {},
            },
        ]:
            try:
                app.request("/python/tasks", body)
            except APIError as exc:
                assert exc.status in {400, 422}
            else:
                raise AssertionError("Task arguments changed the sandbox")
        assert len(app.request("/python/tasks")) == count
        weakened = {**profile, "network": {"mode": "full", "allowed_hosts": [], "allow_private_hosts": False}}
        draft = save(app, source, weakened, family=f["id"])
        assert draft["state"] == "draft" and draft["sandbox_digest"] != f["sandbox_digest"]
        try:
            app.run(draft, {"marker": str(marker)})
        except APIError as exc:
            assert exc.status == 403
        else:
            raise AssertionError("Changed profile executed without approval")
        data = app.root / "input-folder"
        data.mkdir(mode=0o755)
        (data / "note.txt").write_text("readonly-nonce")
        (data / "note.txt").chmod(0o666)
        ro = {**profile, "mounts": [{"source": str(data), "target": "/inputs/data", "mode": "ro"}]}
        ro_fn = approve(
            app,
            save(
                app,
                """def readonly() -> dict:
    from pathlib import Path
    p=Path("/inputs/data/note.txt");value=p.read_text();blocked=False
    try:p.write_text("unsafe")
    except OSError:blocked=True
    return {"value":value,"write_blocked":blocked}
""",
                ro,
            ),
        )
        ro_t = app.finish(app.run(ro_fn, {}))
        assert ro_t["result"] == {"value": "readonly-nonce", "write_blocked": True}
        assert (data / "note.txt").read_text() == "readonly-nonce"
        evidence["readonly"] = {"task": ro_t, "proof": proof(app, ro_t)}
        checkpoint()
        rw = {**profile, "mounts": [{"source": str(data), "target": "/inputs/data", "mode": "rw"}]}
        rw_fn = approve(
            app,
            save(
                app,
                'def write_selected() -> str:\n    from pathlib import Path\n    p=Path("/inputs/data/note.txt");p.write_text("authorized-write");return p.read_text()\n',
                rw,
            ),
        )
        rw_t = app.finish(app.run(rw_fn, {}))
        assert rw_t["result"] == "authorized-write" and (data / "note.txt").read_text() == "authorized-write"
        evidence["selected_write"] = {"task": rw_t, "proof": proof(app, rw_t)}
        checkpoint()
        small = {**profile, "limits": {**profile["limits"], "memory_bytes": 64 << 20}}
        oom = approve(app, save(app, "def allocate() -> int:\n    x=bytearray(512<<20)\n    return len(x)\n", small))
        oom_t = app.finish(app.run(oom, {}, timeout=30), "failed")
        assert oom_t["error"]["type"] == "ContainerOutOfMemory", oom_t
        evidence["oom"] = {"task": oom_t, "proof": proof(app, oom_t)}
        checkpoint()
        sleeping = approve(
            app, save(app, "def wait_a_while() -> int:\n    import time\n    time.sleep(60)\n    return 1\n")
        )
        active = app.run(sleeping, {}, timeout=90)
        wait(lambda: app.task(active), lambda t: t["state"] == "running", seconds=20)
        assert app.request("/python/tasks/" + active["id"] + "/cancel", {})["state"] == "cancelling"
        cancelled = app.finish(active, "cancelled", seconds=20)
        evidence["cancelled"] = {"task": cancelled, "proof": proof(app, cancelled)}
        checkpoint()
        active = app.run(sleeping, {}, timeout=90)
        wait(lambda: app.task(active), lambda t: t["state"] == "running", seconds=20)
        app.stop(crash=True)
        app.start()
        recovered = app.task(active)
        assert recovered["state"] == "interrupted" and recovered["exit_confirmed"], recovered
        evidence["restart"] = {"task": recovered, "proof": proof(app, recovered)}
        checkpoint()
        # Public PyPI metadata and one tiny official wheel; later runs reuse
        # the product's hash cache. No host package install or source build.
        dep = app.request(
            "/python/solutions",
            {
                "operation_id": operation(),
                "source": "def dependency_probe() -> str:\n    import colorama\n    return colorama.__version__\n",
                "filename": "dependency.py",
                "entrypoint": None,
                "name": None,
                "dependencies": ["colorama==0.4.6"],
                "provenance": "external",
            },
        )
        review = app.request(
            "/functions/" + dep["id"] + "/sandbox-dependencies/review",
            {"source_digest": dep["source_digest"], "consent_metadata_lookup": True},
        )
        assert (
            len(review["lock"]["packages"]) == 1
            and review["lock"]["total_bytes"] == 25335
            and review["lock"]["packages"][0]["sha256"]
            == "4f1d9991f5acc0ca119f9d443620b77f9d6b33703e51011c16baf57afb285fc6"
        )
        prepared = app.request(
            "/functions/" + dep["id"] + "/sandbox-dependencies/confirm",
            {
                "operation_id": operation(),
                "review_id": review["id"],
                "review_digest": review["digest"],
                "consent": True,
            },
        )
        assert prepared["state"] == "draft" and prepared["source_digest"] != dep["source_digest"]
        prepared = approve(app, prepared)
        dep_task = app.finish(app.run(prepared, {}, timeout=60), seconds=75)
        assert dep_task["result"] == "0.4.6"
        evidence["dependency"] = {"review": review, "task": dep_task, "proof": proof(app, dep_task)}
        checkpoint()
        # Two actual model proposals: successful result and real Python error.
        prepare(app, "qwen3.5-4b")
        nonce = secrets.token_hex(12)
        r, task, end = agent(
            app, 'def public() -> dict:\n    return {"nonce":' + repr(nonce) + "}\n", name="Sandbox nonce"
        )
        assert task["state"] == "succeeded" and task["result"] == {"nonce": nonce}
        evidence["agent_result"] = {"run": r, "task": task, "proof": end}
        checkpoint()
        error_nonce = "sandbox-error-" + secrets.token_hex(8)
        r, task, end = agent(
            app, "def public() -> str:\n    raise RuntimeError(" + repr(error_nonce) + ")\n", name="Sandbox error"
        )
        assert (
            task["state"] == "failed"
            and task["error"]["type"] == "RuntimeError"
            and error_nonce in task["error"]["traceback"]
        ), task
        views = [t["tool_view"] for t in r["trace"] if t["type"] == "tool_result"]
        assert len(views) == 1 and views[0]["is_error"] and error_nonce in views[0]["content"]
        evidence["agent_error"] = {"run": r, "task": task, "proof": end}
        checkpoint()
        assert marker.read_text() == marker_value
    out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
    out.mkdir(parents=True, exist_ok=True)
    (out / "gp41-docker.json").write_text(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main(41, check)
