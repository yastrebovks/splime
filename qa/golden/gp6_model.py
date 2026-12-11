#!/usr/bin/env python3
import platform
from support import Personal, main, wait


def check():
    with Personal() as app:
        models = app.request("/python/model/catalog")
        model = next(m for m in models if "Qwen2.5" in m["title"] and "0.5B" in m["title"] and "Instruct" in m["title"])
        assert (
            model["runtime_platform"] == {"os": platform.system(), "arch": platform.machine()} and model["downloadable"]
        )
        assert model["bytes"] > 100000000 and model["license"] and model["source"] and model["sha256"]
        download = app.request(
            "/python/model/download",
            {"profile_id": model["id"], "catalog_digest": model["catalog_digest"], "consent": True},
        )
        partial = wait(
            lambda: app.request("/python/model"),
            lambda m: (
                m["state"] in {"ready", "failed"}
                or m["state"] == "downloading"
                and 0 < m["downloaded_bytes"] < m["total_bytes"]
            ),
            seconds=120,
        )
        assert partial["state"] != "failed", partial
        paused = None
        if partial["state"] != "ready":
            app.request("/python/model/cancel", {})
            paused = wait(lambda: app.request("/python/model"), lambda m: m["state"] == "paused", seconds=5)
            assert paused["downloaded_bytes"] > 0
            app.request(
                "/python/model/download",
                {"profile_id": model["id"], "catalog_digest": model["catalog_digest"], "consent": True},
            )
        ready = wait(lambda: app.request("/python/model"), lambda m: m["state"] in {"ready", "failed"}, seconds=900)
        assert ready["state"] == "ready" and ready["hash_verified"], ready
        if paused is not None:
            assert ready["resumed_from_bytes"] >= paused["downloaded_bytes"] > 0, ready
        stream = app.request("/python/model/generate", {"prompt": "Reply with the word hello.", "max_tokens": 64})
        final = wait(
            lambda: app.request("/python/model/generations/" + stream["id"]),
            lambda x: x["state"] in {"succeeded", "failed"},
            seconds=90,
        )
        assert final["profile_id"] == model["id"]
        assert (
            final["state"] == "succeeded"
            and final["text"].strip()
            and final["tokens_per_second"] > 0
            and final["memory_bytes"] > 0
        )
        assert final["chunks"] and final["threads"] == app.request("/resources")["performance_cores"]
        if final["metal_available"]:
            assert final["metal"] and final["offloaded_layers"] > 0, final
        longer = app.request("/python/model/generate", {"prompt": "Count from 1 to 1000.", "max_tokens": 1024})
        wait(
            lambda: app.request("/python/model/generations/" + longer["id"]),
            lambda x: x["state"] == "generating",
            seconds=30,
        )
        app.request("/python/model/generations/" + longer["id"] + "/cancel", {})
        # Cancellation includes the model/backend grace and positive process END.
        cancelled = wait(
            lambda: app.request("/python/model/generations/" + longer["id"]),
            lambda x: x["state"] == "cancelled",
            seconds=30,
        )
        assert cancelled["exit_confirmed"]
        from pathlib import Path
        import json
        import os

        out = Path(
            os.environ.get("SPL_GOLDEN_EVIDENCE", Path(__file__).resolve().parents[3] / "qa/evidence/runtime-r1")
        )
        out.mkdir(parents=True, exist_ok=True)
        proof = {
            "model": model,
            "ready": ready,
            "generation": final,
            "cancellation_confirmed": True,
            "fresh_download_resumed_from": ready["resumed_from_bytes"],
        }
        (out / "gp6-latest.json").write_text(json.dumps(proof, indent=2) + "\n")


if __name__ == "__main__":
    main(6, check)
