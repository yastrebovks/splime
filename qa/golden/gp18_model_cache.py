#!/usr/bin/env python3
"""Real product transfer in a disposable shared cache; never deletes user weights."""

import os
import tempfile
from pathlib import Path
from support import Personal, main, APIError, wait
from model_support import prepare

PROFILE = "qwen3-embedding-0.6b"


def network_check():
    old = os.environ.get("SPL_MODEL_CACHE")
    try:
        with tempfile.TemporaryDirectory(prefix="splime-product-cache-") as cache:
            os.environ["SPL_MODEL_CACHE"] = str(Path(cache).resolve())
            with Personal() as app:
                catalog = app.request("/local-ai/catalog")
                request = {"profile_id": PROFILE, "catalog_digest": catalog["digest"], "consent": True}
                try:
                    app.request("/local-ai/models/download", {**request, "consent": False})
                except APIError as exc:
                    assert exc.status == 403
                else:
                    raise AssertionError("Download without consent")
                model = prepare(app, PROFILE)
                first = app.request("/local-ai/models/" + PROFILE)
                with Personal() as second_home:
                    prepare(second_home, PROFILE)
                    reused = second_home.request("/local-ai/models/" + PROFILE)
                    assert reused["cache_hit"] and reused["model_path"] == first["model_path"]
                    shared = second_home.request(
                        "/local-ai/models/" + PROFILE, {"delete_cached_weights": True, "consent": True}, method="DELETE"
                    )
                    assert (
                        shared["deleted_bytes"] == 0 and shared["kept_shared"] and Path(first["model_path"]).is_file()
                    )
                removed = app.request(
                    "/local-ai/models/" + PROFILE, {"delete_cached_weights": True, "consent": True}, method="DELETE"
                )
                assert removed["state"] == "not_downloaded" and removed["deleted_bytes"] == model["bytes"]
                app.request("/local-ai/models/download", request)
                partial = wait(
                    lambda: app.request("/local-ai/models/" + PROFILE),
                    lambda x: x["state"] == "failed" or 0 < x.get("downloaded_bytes", 0) < model["bytes"],
                    seconds=120,
                )
                assert partial["state"] != "failed", partial
                app.request("/local-ai/models/pause", {})
                paused = wait(
                    lambda: app.request("/local-ai/models/" + PROFILE), lambda x: x["state"] == "paused", seconds=10
                )
                assert paused["downloaded_bytes"] > 0
                # The transfer has returned after its durable pause snapshot.
                ready = prepare(app, PROFILE)
                final = app.request("/local-ai/models/" + PROFILE)
                assert final["hash_verified"] and final["resumed_from_bytes"] >= paused["downloaded_bytes"]
                assert ready["bytes"] == model["bytes"]
    finally:
        if old is None:
            os.environ.pop("SPL_MODEL_CACHE", None)
        else:
            os.environ["SPL_MODEL_CACHE"] = old


def offline_check():
    from copy import deepcopy
    from importlib.resources import files
    import hashlib
    import json
    from unittest.mock import patch
    from spl.hardware import cache_directory, hardware
    from spl.personal.gpu_runtime import official_runtime
    from spl.personal.native_artifacts import sha256
    from spl.personal.local_service import LocalService
    from spl.personal.model_transport import FixtureTransport
    from spl.personal.validation import new_id
    from offline_model_source import CachedSource
    from contextlib import contextmanager

    snapshot = json.loads(files("spl.personal").joinpath("local-ai-catalog.json").read_text())
    snapshot["runtime"] = official_runtime(hardware())
    assert snapshot["runtime"], "A pinned runtime is required for this installed-wheel transfer check."
    profile = next(p for p in snapshot["profiles"] if p["id"] == PROFILE)
    originals = {}
    for artifact in [*profile["files"], snapshot["runtime"]]:
        suffix = ".gguf" if artifact.get("format") == "gguf" else ".tar.gz"
        path = cache_directory() / (artifact["sha256"] + suffix)
        assert path.is_file() and path.stat().st_size == artifact["bytes"] and sha256(path) == artifact["sha256"], (
            "Verified cache prerequisite missing; no external fallback is permitted."
        )
        originals[artifact["sha256"]] = path
    old = {key: os.environ.get(key) for key in ["SPL_MODEL_CACHE", "SPL_PERSONAL_HOST_ROOT"]}
    try:
        with tempfile.TemporaryDirectory(prefix="splime-loopback-cache-") as folder, CachedSource(originals) as source:
            root = Path(folder).resolve()
            os.environ["SPL_MODEL_CACHE"] = str(root / "cache")
            os.environ["SPL_PERSONAL_HOST_ROOT"] = str(root / "host")
            local = deepcopy(snapshot)
            for artifact in [*next(p for p in local["profiles"] if p["id"] == PROFILE)["files"], local["runtime"]]:
                artifact["sources"] = [source.origin + "/" + artifact["sha256"]]
            identities = {}

            @contextmanager
            def home(name):
                if name not in identities:
                    identities[name] = tuple(new_id() for _ in range(3))
                # Backend refresh must select the exact fixture runtime that was
                # reviewed. No production URL/consent bypass or external fallback.
                with patch("spl.personal.gpu_runtime.official_runtime", return_value=deepcopy(local["runtime"])):
                    service = LocalService(root / name, identities[name], reserve_bytes=0)
                    try:
                        ai = service.local_ai
                        ai.snapshot = deepcopy(local)
                        ai.digest = hashlib.sha256(json.dumps(ai.snapshot, sort_keys=True).encode()).hexdigest()
                        ai.artifact_transport_factory = lambda: FixtureTransport(source.origin)
                        yield ai
                    finally:
                        service.close()

            def prepare_local(ai):
                ai.service.placements.choose(
                    "llama.cpp",
                    {
                        "placement": "host",
                        "risk_tier": "A",
                        "engine_version": "b12722",
                        "confirmations": ["host_not_isolated"],
                        "scope": "engine",
                    },
                )
                ai.download({"profile_id": PROFILE, "catalog_digest": ai.digest, "consent": True})
                result = wait(lambda: ai.model(PROFILE), lambda r: r["state"] in {"ready", "failed"}, seconds=120)
                assert result["state"] == "ready" and result["hash_verified"], result
                return result

            with home("first") as ai:
                state_changes = []
                setup_checkpoints = []
                normal_state = ai._state

                def observe_state(**changes):
                    if "state" in changes:
                        state_changes.append(changes["state"])
                    result = normal_state(**changes)
                    if changes.get("state") == "setting_up":
                        setup_checkpoints.append(ai.model(PROFILE))
                    return result

                ai._state = observe_state
                request = {"profile_id": PROFILE, "catalog_digest": ai.digest, "consent": True}
                from spl.personal.local_python.service import PythonFailure

                try:
                    ai.download({**request, "consent": False})
                except PythonFailure as exc:
                    assert exc.status == 403
                else:
                    raise AssertionError("Download without consent")
                first = prepare_local(ai)
                assert "setting_up" in state_changes and "needs_setup" not in state_changes, state_changes
                with home("second") as second:
                    reused = prepare_local(second)
                    assert reused["cache_hit"] and reused["model_path"] == first["model_path"]
                    # Verification is observable and cancellable without removing
                    # the immutable cached weights or initiating another transfer.
                    before_requests = len(source.requests)
                    second.download({"profile_id": PROFILE, "catalog_digest": second.digest, "consent": True})
                    verifying = wait(
                        lambda: second.model(PROFILE),
                        lambda r: (
                            r["state"] == "verifying"
                            and 0 < r.get("verified_bytes", 0) < r.get("verification_total_bytes", 0)
                        ),
                        seconds=10,
                    )
                    second.pause()
                    stopped = wait(lambda: second.model(PROFILE), lambda r: r["state"] == "paused", seconds=10)
                    assert not stopped["hash_verified"] and Path(reused["model_path"]).is_file()
                    assert len(source.requests) == before_requests
                    reused = prepare_local(second)
                    assert reused["cache_hit"] and reused["hash_verified"]
                    # Explicitly uninstall the second disposable installation.
                    # Its shared bytes must survive until the first is removed.
                    shared = second.delete(PROFILE, {"delete_cached_weights": True, "consent": True})
                    assert (
                        shared["deleted_bytes"] == 0 and shared["kept_shared"] and Path(first["model_path"]).is_file()
                    )
                removed = ai.delete(PROFILE, {"delete_cached_weights": True, "consent": True})
                assert removed["state"] == "not_downloaded" and removed["deleted_bytes"] == profile["bytes"]
                ai.download(request)
                partial = wait(
                    lambda: ai.model(PROFILE),
                    lambda r: r["state"] == "failed" or 0 < r.get("downloaded_bytes", 0) < profile["bytes"],
                    seconds=30,
                )
                assert partial["state"] != "failed", partial
                ai.pause()
                paused = wait(lambda: ai.model(PROFILE), lambda r: r["state"] == "paused", seconds=10)
                assert paused["downloaded_bytes"] > 0
                final = prepare_local(ai)
                assert final["resumed_from_bytes"] >= paused["downloaded_bytes"]
                assert sha256(Path(final["model_path"])) == profile["files"][0]["sha256"]
                assert any(r["status"] == 206 and r["offset"] > 0 for r in source.requests)
            # Replay an actual durable setup checkpoint, as left by a crash.
            # Startup must expose a stable, resumable action, never active work
            # without a live setup thread. A second restart keeps that action.
            checkpoint = root / "recovery" / "local-ai" / ("model-" + PROFILE + ".json")
            checkpoint.parent.mkdir(parents=True)
            checkpoint.write_text(json.dumps(setup_checkpoints[0]))
            for _ in range(2):
                with home("recovery") as recovered:
                    assert recovered.model(PROFILE)["state"] == "needs_setup", recovered.model(PROFILE)
            with home("recovery") as recovered:
                assert prepare_local(recovered)["cache_hit"]
            out = Path(
                os.environ.get(
                    "SPL_GOLDEN_EVIDENCE", Path(__file__).resolve().parents[3] / "qa/evidence/round-corrections"
                )
            )
            out.mkdir(parents=True, exist_ok=True)
            (out / "gp18-loopback.json").write_text(
                json.dumps(
                    {
                        "mode": "loopback",
                        "network": "NOT_RUN: owner requested no repeated external download; SPL_GOLDEN_NETWORK=1 is release-gate-only",
                        "requests": source.requests,
                        "resumed_from_bytes": final["resumed_from_bytes"],
                        "sha256_verified": True,
                    },
                    indent=2,
                )
            )
            print(
                "GP18 external network NOT_RUN: owner requested loopback reuse; SPL_GOLDEN_NETWORK=1 only for release gate."
            )
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def check():
    if os.environ.get("SPL_GOLDEN_NETWORK") == "1":
        network_check()
    else:
        offline_check()


if __name__ == "__main__":
    main(18, check)
