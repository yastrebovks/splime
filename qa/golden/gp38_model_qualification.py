#!/usr/bin/env python3
"""B4: real native qualification, never fixture-based speed or quality."""

from pathlib import Path
import json
import os
import subprocess
import sys
from support import Personal, main, operation, wait
from model_support import prepare

PROFILES = ["qwen3.6-35b-a3b", "qwen3.5-4b", "gpt-oss-20b"]


def check():
    observations = []
    with Personal() as app:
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
            job = app.request("/local-ai/models/" + profile + "/qualify", {"operation_id": operation()})
            final = wait(
                lambda: app.request("/local-ai/qualifications/" + job["id"]),
                lambda q: q["state"] in {"succeeded", "failed", "cancelled", "unknown", "interrupted"},
                seconds=300,
            )
            observations.append(final)
            out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
            out.mkdir(parents=True, exist_ok=True)
            (out / "gp38-qualification.json").write_text(json.dumps(observations, indent=2))
            assert final["state"] == "succeeded" and final["end_confirmed"], final
            assert final["status"] in {"Runs well", "Runs slowly"}, final
            assert final["runtime"]["release"] == "b12722" and final["runtime"]["build_info"]
            assert final["checks"]["load"]["passed"] and final["checks"]["unload"]["passed"]
            assert final["checks"]["tools"]["passed"]
            assert final["checks"]["schema_on"]["passed"] and final["checks"]["schema_off"]["passed"]
            metrics = final["metrics"]
            assert metrics["ttft_seconds"] > 0 and metrics["tokens_per_second"] > 0 and metrics["peak_memory_bytes"] > 0
            assert (
                len(final["hardware_fingerprint"]) == 64 and len(final["model_identity"]["chat_template_sha256"]) == 64
            )
            profile_view = next(p for p in app.request("/local-ai/catalog")["profiles"] if p["id"] == profile)
            assert profile_view["qualification"]["id"] == job["id"] and not profile_view["qualification"]["stale"]
            runtime = app.request("/local-ai/runtime")
            model = next(m for m in runtime["models"] if m["profile_id"] == profile)
            assert model["state"] == "unloaded" and model["exit_confirmed"], runtime
        # Same machine/cache/configuration, a genuinely new home: no probe replay.
        with Personal() as other:
            shared = next(p for p in other.request("/local-ai/catalog")["profiles"] if p["id"] == "qwen3.5-4b")[
                "qualification"
            ]
            assert (
                shared
                and shared["shared_on_computer"]
                and not shared["stale"]
                and shared["state"] == "succeeded"
                and shared["status"] == "Runs well"
            ), shared
            assert not list((other.home / "local-ai").glob("qualification-*.json")), (
                "Shared summary was replayed as a home job"
            )
            observations.append(
                {
                    "new_home_shared_qualification": shared["id"],
                    "status": shared["status"],
                    "resource_policy_copied": False,
                }
            )
        # Actual public CLI reads and qualifies through the owner, with a bounded wait.
        result = subprocess.run(
            [sys.executable, "-m", "spl.cli", "models", "qualify", "qwen3.5-4b", "--home", str(app.home)],
            text=True,
            capture_output=True,
            timeout=300,
        )
        assert result.returncode == 0, result.stderr
        cli = json.loads(result.stdout)
        assert cli["state"] == "succeeded" and cli["end_confirmed"], cli
        assert cli["profile_id"] == "qwen3.5-4b" and cli["status"] in {"Runs well", "Runs slowly"}
        # Crash while a real qualification generation is active. Recovery is cleanup-only.
        interrupted = app.request("/local-ai/models/qwen3.5-4b/qualify", {"operation_id": operation()})

        def in_native():
            current = app.request("/local-ai/qualifications/" + interrupted["id"])
            gid = current.get("active_generation_id")
            generation = app.request("/local-ai/generations/" + gid) if gid else {}
            return current, generation

        checkpoint, generation = wait(
            in_native,
            lambda pair: (
                pair[1].get("native_dispatch_started") is True
                and pair[1]["state"] == "generating"
                and not pair[1]["request_end_confirmed"]
            ),
            seconds=30,
        )
        app.stop(crash=True)
        checkpoint = json.loads((app.home / "local-ai" / ("qualification-" + interrupted["id"] + ".json")).read_text())
        app.start()
        recovered = wait(
            lambda: app.request("/local-ai/qualifications/" + interrupted["id"]),
            lambda q: q["state"] == "interrupted" and q["end_confirmed"],
            seconds=15,
        )
        assert (
            recovered["status"] == "Failed qualification"
            and recovered["generation_ids"] == checkpoint["generation_ids"]
        ), recovered
        from spl import SPLClient

        token = "recovered-" + os.urandom(8).hex()
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["value"],
            "properties": {"value": {"type": "string", "enum": [token]}},
        }
        response = SPLClient(personal_home=app.home).models.generate(
            "Return the constrained object.", profile="qwen3.5-4b", schema=schema, thinking="off", max_tokens=128
        )
        assert response == {"value": token}
        observations.append({"restart": recovered, "new_request": response, "replay": False})
        # Cancellation never awards a successful qualification, even during cold load.
        job = app.request("/local-ai/models/qwen3.5-4b/qualify", {"operation_id": operation()})
        app.request("/local-ai/qualifications/" + job["id"] + "/cancel", {})
        cancelled = wait(
            lambda: app.request("/local-ai/qualifications/" + job["id"]),
            lambda q: q["state"] == "cancelled",
            seconds=20,
        )
        assert cancelled["end_confirmed"] and cancelled.get("status") not in {"Runs well", "Runs slowly"}, cancelled
        observations.extend([{"cli": cli}, {"cancelled": cancelled}])
        (out / "gp38-qualification.json").write_text(json.dumps(observations, indent=2))


if __name__ == "__main__":
    main(38, check)
