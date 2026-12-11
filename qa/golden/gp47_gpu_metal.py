#!/usr/bin/env python3
"""Real Metal layers + allocation; identical Off/Auto native requests, live rescan."""

import json
import os
import subprocess
import sys
from pathlib import Path
from support import Personal, main, operation, wait
from model_support import prepare


def policy(app, mode):
    r = app.request("/resources")
    limits = {**r["resource_presets"]["balanced"], "memory_cap_bytes": 65 << 30, "gpu_use": mode}
    return app.request(
        "/resource-policy",
        {
            "schema_version": 1,
            "operation_id": operation(),
            "expected_revision": r["policy"]["revision"],
            "limits": limits,
        },
        method="PATCH",
    )


def probe(app, profile):
    q = app.request(
        "/local-ai/chat",
        {
            "profile_id": profile,
            "session_id": "gpu-probe",
            "messages": [{"role": "user", "content": "Write one sentence about the solar system."}],
            "tools": [],
            "max_tokens": 128,
            "cache": False,
            "thinking": "off",
        },
    )
    g = wait(
        lambda: app.request("/local-ai/generations/" + q["id"]),
        lambda g: g["state"] in {"succeeded", "failed", "unknown", "cancelled"},
        seconds=180,
    )
    assert g["state"] == "succeeded" and g["request_end_confirmed"] and g["text"].strip(), g
    return g


def check():
    records = []
    out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
    out.mkdir(parents=True, exist_ok=True)
    with Personal() as app:
        policy(app, "auto")
        for profile in ("qwen3.5-4b", "qwen3.6-35b-a3b"):
            prepare(app, profile)
            for mode in ("off", "auto"):
                assert app.request("/local-ai/runtime/unload", {})["exit_confirmed"]
                policy(app, mode)
                g = probe(app, profile)
                runtime = app.request("/local-ai/runtime")
                loaded = next(m for m in runtime["models"] if m["profile_id"] == profile)
                records.append({"profile": profile, "mode": mode, "generation": g, "runtime": loaded})
                (out / "gp47-metal.json").write_text(json.dumps(records, indent=2))
                assert loaded["offloaded_layers"] == 0 if mode == "off" else loaded["offloaded_layers"] > 0
                if mode == "auto":
                    assert (
                        loaded["gpu_verified"]
                        and loaded["gpu_memory"]["bytes"] > 0
                        and loaded["backend"] == "Metal"
                        and loaded["gpu_memory"]["system_memory_bytes"] > 0
                    ), loaded
                else:
                    assert loaded["backend"] == "CPU" and not loaded["gpu_verified"], loaded
                assert g["tokens_per_second"] > 0, g
                before = loaded["process_identity"]
                session = app.request("/session")
                h = app.request("/local-ai/hardware/rescan", {})
                after = app.request("/local-ai/runtime")
                assert next(m for m in after["models"] if m["profile_id"] == profile)["process_identity"] == before
                assert app.request("/session")["generation"] == session["generation"]
                assert "next load" in h["message"] and h["gpus"][0]["available"]
        qualification = app.request("/local-ai/models/qwen3.5-4b/qualify", {"operation_id": operation()})
        qualified = wait(
            lambda: app.request("/local-ai/qualifications/" + qualification["id"]),
            lambda q: q["end_confirmed"],
            seconds=300,
        )
        assert qualified["state"] == "succeeded" and qualified["actual_configuration"]["backend"] == "Metal", qualified
        policy(app, "off")
        stale = next(p for p in app.request("/local-ai/catalog")["profiles"] if p["id"] == "qwen3.5-4b")[
            "qualification"
        ]
        assert stale and stale["stale"], stale
        records.append({"qualification": qualified, "gpu_off_stale": True})
        (out / "gp47-metal.json").write_text(json.dumps(records, indent=2))
        policy(app, "auto")
        from spl import SPLClient

        assert SPLClient(personal_home=app.home).hardware(rescan=True)["gpus"][0]["backend"] == "Metal"
        cli = json.loads(subprocess.check_output([sys.executable, "-m", "spl.cli", "hardware", "--rescan"], text=True))
        assert cli["gpus"][0]["backend"] == "Metal"
        assert app.request("/local-ai/runtime/unload", {})["exit_confirmed"]
        # Configuration fingerprint changes with GPU Off; no qualification is
        # silently reused across Off/Auto. GP38 covers real qualification itself.
        from spl.personal.model_qualification import digest
        from spl.hardware import hardware
        from spl.personal.model_qualification import stable_hardware

        assert digest(stable_hardware(hardware()))
    print("Metal measurements saved: gp47-metal.json", flush=True)


if __name__ == "__main__":
    main(47, check)
