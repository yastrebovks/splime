#!/usr/bin/env python3
"""Stage2.1: exact two-resident ownership survives controller SIGKILL, no replay."""

from pathlib import Path
import json
import os
import time
import psutil
from support import Personal, main, operation, wait
from model_support import prepare


def alive(identity):
    try:
        p = psutil.Process(identity["pid"])
        return p.create_time() == identity["started_at"] and p.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def check():
    with Personal() as app:
        resources = app.request("/resources")
        app.request(
            "/resource-policy",
            {
                "schema_version": 1,
                "operation_id": operation(),
                "expected_revision": resources["policy"]["revision"],
                "limits": {
                    **resources["resource_presets"]["balanced"],
                    "memory_cap_bytes": 65 << 30,
                    "model_resident_limit": 2,
                },
            },
            method="PATCH",
        )
        for profile in ["qwen3.6-35b-a3b", "qwen3.5-4b"]:
            prepare(app, profile)
            app.request("/local-ai/runtime/load", {"profile_id": profile})
        loaded = [m for m in app.request("/local-ai/runtime")["models"] if m["state"] == "loaded"]
        assert len(loaded) == 2, loaded
        identities = [m["process_identity"] for m in loaded]
        members = psutil.Process(app.proc.pid).children(recursive=True)
        owned = [{"pid": p.pid, "started_at": p.create_time()} for p in members]
        rss = sum(p.memory_info().rss for p in members)
        available_before = psutil.virtual_memory().available
        app.stop(crash=True)
        app.start()
        result = wait(
            lambda: app.request("/local-ai/runtime"),
            lambda x: len([m for m in x["models"] if m.get("exit_confirmed")]) >= 2,
            seconds=20,
        )
        assert not any(alive(i) for i in identities + owned), "Old exact process identity survived recovery"
        ended = [m for m in result["models"] if m.get("process_identity") in identities]
        assert len(ended) == 2 and all(m["state"] == "unloaded" and m["exit_confirmed"] for m in ended), result
        assert not any(m["state"] == "loaded" for m in result["models"]), "Model was replayed"
        after = psutil.virtual_memory().available
        evidence = {
            "models": loaded,
            "recovered": ended,
            "exact_owned_processes": owned,
            "owned_rss_before": rss,
            "owned_rss_after": 0,
            "available_before": available_before,
            "available_after": after,
            "available_change": after - available_before,
            "replayed": False,
        }
        out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "gp43-owner-crash.json").write_text(json.dumps(evidence, indent=2))
        assert rss > 4 << 30 and after - available_before > 512 << 20, (
            "Available memory did not measurably return after positive END"
        )
        assert result["reservation"]["memory_bytes"] == 0, "Ended models retain a resource reservation"


if __name__ == "__main__":
    main(43, check)
