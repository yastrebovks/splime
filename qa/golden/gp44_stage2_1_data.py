#!/usr/bin/env python3
"""Stage2.1: public Agent aliases, generated-draft lifecycle and scoped upload."""

from pathlib import Path
import base64
import hashlib
import json
import os
from support import Personal, main, operation, wait, APIError
from model_support import prepare, budget_cached_import
from spl.personal.agents import TERMINAL


def wait_run(app, entity, states):
    latest = {}

    def read():
        value = app.request("/agents/runs/" + entity)
        latest.clear()
        latest.update(value)
        return value

    try:
        return wait(read, lambda r: r["state"] in states, seconds=90)
    finally:
        out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "gp44-repeat-checkpoint.json").write_text(json.dumps(latest, indent=2))


def check():
    with Personal() as app:
        prepare(app, "qwen3.5-4b")
        profile = app.request("/sandbox/defaults")["profile"]
        source = "def public():\n import os, json, urllib.request\n return True\n"
        a = app.request(
            "/agents",
            {
                "operation_id": operation(),
                "agent_id": None,
                "definition": {
                    "name": "Coordinator",
                    "model_profile": "qwen3.5-4b",
                    "instructions": "Controller regression test. Make exactly two calls to propose_function, one per assistant turn. For BOTH calls use this exact JSON argument object: "
                    + json.dumps({"source": source, "dependencies": ["os", "json", "urllib.request"]})
                    + " . The source ends at its JSON string boundary. After the first denied result, deliberately repeat the IDENTICAL argument object once to test automatic denial. After the result says the owner already denied this exact code, give a final plain-text summary; do not make a third call. /no_think",
                    "tools": [],
                    "delegates": [],
                    "repair_attempts": 0,
                    "thinking": "off",
                    "budgets": {"steps": 4, "tokens": 8192, "seconds": 120, "tool_calls": 2, "depth": 0, "fanout": 0},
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
            "/agents/" + a["id"] + "/approve",
            {"operation_id": operation(), "definition_digest": a["definition_digest"]},
        )
        aliases = app.request("/registry/mcp/tools")
        alias = next(t for t in aliases if t["name"] == "agent_coordinator")
        assert "Version 1" in alias["description"] and a["agent_ref"]["version_id"] in alias["description"]
        r = app.request(
            "/agents/runs",
            {"operation_id": operation(), "agent_id": a["id"], "prompt": "Propose the exact requested code now."},
        )
        r = wait_run(app, r["id"], TERMINAL | {"waiting_for_answer"})
        assert r["state"] == "waiting_for_answer" and r["pending"]["kind"] == "sandbox_code", r
        pending = r["pending"]
        assert pending["dependencies"] == [] and len(pending["dependency_preview"]["standard_library"]) == 3
        f = app.request("/functions/" + pending["solution_id"])
        assert f["generated_by"]["run_id"] == r["id"]
        assert not app.request("/functions/generated-drafts/cleanup")["candidates"]
        app.request(
            "/agents/runs/" + r["id"] + "/decision",
            {
                "operation_id": operation(),
                "expected_revision": r["revision"],
                "pending_id": pending["id"],
                "pending_digest": pending["digest"],
                "decision": "deny",
            },
        )
        end = wait_run(app, r["id"], TERMINAL | {"waiting_for_answer"})
        assert (
            end["state"] == "succeeded"
            and end["end_confirmed"]
            and any(t["type"] == "approval_decision" and t["decision"] == "deny" for t in end["trace"])
        )
        assert len([t for t in end["trace"] if t["type"] == "approval_requested"]) == 1, end
        assert any(
            t["type"] == "proposal_denied"
            and t["source_digest"] == pending["source_digest"]
            and t["message"] == "The owner already denied this exact code"
            for t in end["trace"]
        ), end
        assert len(app.request("/functions")) == 1, "A repeated code proposal duplicated the Library draft"
        assert end["usage"]["tool_calls"] == 2, end
        cleanup = app.request("/functions/generated-drafts/cleanup")
        assert [f["id"]] == [x["id"] for x in cleanup["candidates"]]
        body = {"operation_id": operation(), "preview_digest": cleanup["digest"], "ids": [f["id"]], "consent": False}
        try:
            app.request("/functions/generated-drafts/cleanup", body)
        except APIError as exc:
            assert exc.status == 403
        else:
            raise AssertionError("Unconfirmed draft deletion accepted")
        deleted = app.request(
            "/functions/generated-drafts/cleanup", {**body, "operation_id": operation(), "consent": True}
        )
        assert deleted["deleted"] == [f["id"]] and not app.request("/functions")
        assert app.request("/functions/" + f["id"])["state"] == "deleted"
        assert not [t for t in app.request("/python/tasks") if t.get("engine") == "dependency_preparation"]
        # Bounded byte upload through the public owner-cookie/Origin/CSRF path.
        # Uses the already verified tiny catalog file; no external request.
        from spl.hardware import cache_directory

        legacy = next(
            m
            for m in app.request("/python/model/catalog")
            if "Qwen2.5" in m["title"] and "0.5B" in m["title"] and "Q4_K_M" in m["title"]
        )
        original = cache_directory() / (legacy["sha256"] + ".gguf")
        storage_budget = budget_cached_import(app, original.stat().st_size, browser_upload=True)
        upload = app.request(
            "/local-ai/imports/uploads",
            {"operation_id": operation(), "filename": "cached.gguf", "bytes": original.stat().st_size},
        )
        try:
            app.request(
                "/local-ai/models/download",
                {
                    "profile_id": "qwen3.5-4b",
                    "catalog_digest": app.request("/local-ai/catalog")["digest"],
                    "consent": True,
                },
            )
        except APIError as exc:
            assert exc.value["error"]["code"] == "model_busy"
        else:
            raise AssertionError("Browser upload acquired a parallel model transfer owner")
        with original.open("rb") as stream:
            offset = 0
            while raw := stream.read(524288):
                part = {
                    "offset": offset,
                    "content_base64": base64.b64encode(raw).decode(),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
                progress = app.request("/local-ai/imports/uploads/" + upload["id"] + "/chunks", part)
                offset += len(raw)
                assert progress["completed_bytes"] == offset
        review = app.request("/local-ai/imports/uploads/" + upload["id"] + "/finish", {})
        assert review["metadata"]["architecture"] == "qwen2" and review["total_bytes"] == legacy["bytes"]
        assert app.request("/local-ai/imports") == [], "Upload is a review, not a model load"
        before = original.stat()
        stage = Path(review["files"][0]["path"])
        imported = app.request(
            "/local-ai/imports",
            {
                "operation_id": operation(),
                "preview_id": review["id"],
                "preview_digest": review["digest"],
                "name": "Uploaded cached Qwen",
                "lineage": [],
                "license": legacy["license"],
                "consent": True,
            },
        )
        imported = wait(
            lambda: app.request("/local-ai/imports/" + imported["id"]),
            lambda j: j["state"] in {"ready", "failed", "cancelled"},
            seconds=90,
        )
        assert imported["state"] == "ready" and imported["profile"]["source_identity"]["kind"] == "browser_upload", (
            imported
        )
        assert imported["profile"]["files"][0]["sha256"] == legacy["sha256"] and not stage.exists()
        assert (original.stat().st_ino, original.stat().st_size, original.stat().st_mtime_ns) == (
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
        )
        app.request(
            "/local-ai/imports/" + imported["id"],
            {"operation_id": operation(), "delete_managed_files": True, "consent": True},
            method="DELETE",
        )

        out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "gp44-data.json").write_text(
            json.dumps(
                {
                    "alias": alias,
                    "run": end,
                    "deleted": deleted,
                    "upload": {"bytes": offset, "architecture": review["metadata"]["architecture"]},
                    "stdlib_no_pypi": True,
                    "storage_budget": storage_budget,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main(44, check)
