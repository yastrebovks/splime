#!/usr/bin/env python3
"""Owner-run Linux NVIDIA acceptance; installed wheel and public product APIs."""

import argparse
import json
import os
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--allow-download",
        action="store_true",
        help="Consent to missing Qwen3.5-0.8B weights (533 MB) and CPU/Vulkan runtime archives (up to 38 MB each).",
    )
    parser.add_argument(
        "--allow-cuda-download",
        action="store_true",
        help="Separate consent to the exact compatible official llama+cudart pair printed before transfer (669–815 MB).",
    )
    parser.add_argument(
        "--build-cuda",
        action="store_true",
        help="Separate Advanced consent to pinned source (up to 128 MiB), compilation and a GPU load probe; requires toolkit/compiler.",
    )
    parser.add_argument("--output", type=Path, default=Path("gpu-linux-report.json"))
    args = parser.parse_args()
    import spl
    from spl.hardware import hardware, cache_directory

    if sys.platform != "linux":
        raise SystemExit("Run this acceptance on Linux with NVIDIA hardware. No CUDA archives are downloaded on Mac.")
    if "site-packages" not in str(Path(spl.__file__).resolve()):
        raise SystemExit("Install the wheel in a venv; do not use an editable checkout.")
    from support import Personal, operation, wait, APIError
    from gp47_gpu_metal import probe

    profile = "qwen3.5-0.8b"
    report = {
        "platform": "Linux NVIDIA",
        "wheel": str(Path(spl.__file__).resolve()),
        "profile": hardware(rescan=True),
        "checks": {},
        "measurements": [],
    }

    def save():
        args.output.write_text(json.dumps(report, indent=2) + "\n")

    def skip(mode, reason):
        report["measurements"].append({"mode": mode, "result": "NOT_RUN", "reason": reason})
        save()

    def policy(app, mode):
        r = app.request("/resources")
        app.request(
            "/resource-policy",
            {
                "schema_version": 1,
                "operation_id": operation(),
                "expected_revision": r["policy"]["revision"],
                "limits": {**r["resource_presets"]["balanced"], "gpu_use": mode},
            },
            method="PATCH",
        )

    def prepare(app):
        catalog = app.request("/local-ai/catalog")
        m = next(p for p in catalog["profiles"] if p["id"] == profile)
        files = [*m["files"], *m["runtime_files"]]
        if not args.allow_download:
            for f in files:
                path = cache_directory() / (f["sha256"] + (".gguf" if f.get("format") == "gguf" else ".tar.gz"))
                if not path.is_file() or path.stat().st_size != f["bytes"]:
                    return (
                        "Missing cached "
                        + f.get("name", f["sha256"])
                        + " ("
                        + str(f["bytes"])
                        + " bytes). Review --allow-download for model and CPU/Vulkan setup; CUDA has separate consent."
                    )
        app.request(
            "/local-ai/models/download", {"profile_id": profile, "catalog_digest": catalog["digest"], "consent": True}
        )
        ready = wait(
            lambda: app.request("/local-ai/models/" + profile),
            lambda m: m["state"] in {"ready", "failed"},
            seconds=3600,
        )
        assert ready["state"] == "ready" and ready["hash_verified"], ready
        return None

    def measure(app, mode):
        reason = prepare(app)
        if reason:
            skip(mode, reason)
            return
        generation = probe(app, profile)
        runtime = next(r for r in app.request("/local-ai/runtime")["models"] if r["profile_id"] == profile)
        assert runtime["backend"] == mode, runtime
        if mode != "CPU":
            assert (
                runtime["gpu_verified"]
                and runtime["offloaded_layers"] > 0
                and "nvidia-smi" in runtime["gpu_memory"]["source"]
            ), runtime
        else:
            assert runtime["offloaded_layers"] == 0, runtime
        report["measurements"].append(
            {
                "mode": mode,
                "result": "PASS",
                "tokens_per_second": generation["tokens_per_second"],
                "generation": generation,
                "runtime": runtime,
            }
        )
        save()

    save()
    try:
        with Personal() as app:
            for mode in ("CPU", "Vulkan", "CUDA"):
                assert app.request("/local-ai/runtime/unload", {})["exit_confirmed"]
                policy(app, "off" if mode == "CPU" else "auto")
                if mode == "CUDA":
                    cuda = app.request("/local-ai/cuda-runtime")
                    report["cuda_offer"] = cuda
                    candidate = cuda["offer"]["runtime"]
                    if not candidate:
                        skip(mode, cuda["offer"]["reason"])
                        continue
                    if not cuda["offer_installed"] and args.allow_cuda_download:
                        print(
                            "CUDA " + candidate["cuda_version"] + ": " + str(candidate["bytes"]) + " bytes total",
                            flush=True,
                        )
                        for f in candidate["artifacts"]:
                            print(f["name"] + ": " + str(f["bytes"]) + " bytes; SHA256 " + f["sha256"], flush=True)
                        app.request("/local-ai/cuda-runtime", {"consent": True, "runtime_digest": candidate["sha256"]})
                        cuda = wait(
                            lambda: app.request("/local-ai/cuda-runtime"), lambda c: c["end_confirmed"], seconds=3600
                        )
                        report["cuda_install"] = cuda
                        save()
                        assert cuda["state"] == "ready", cuda
                    if not cuda["installed"]:
                        skip(
                            mode,
                            "Compatible pair is not installed. Explicit --allow-cuda-download consent is required: "
                            + str(candidate["bytes"])
                            + " bytes.",
                        )
                        continue
                try:
                    app.request("/local-ai/backend", {"backend": mode})
                except APIError as exc:
                    if exc.value.get("error", {}).get("code") != "gpu_backend_unavailable":
                        raise
                    skip(mode, exc.value["error"]["message"])
                    continue
                measure(app, mode)
                runtime = app.request("/local-ai/runtime")
                identity = runtime.get("process_identity")
                session = app.session["generation"]
                refreshed = app.request("/local-ai/hardware/rescan", {})
                assert (
                    app.request("/local-ai/runtime").get("process_identity") == identity
                    and app.session["generation"] == session
                )
                assert refreshed["message"].startswith("Hardware refreshed.") and refreshed["refreshed_at"]
                report["checks"]["rescan_preserves_loaded_process_and_session"] = True
            assert app.request("/local-ai/runtime/unload", {})["exit_confirmed"]
            if args.build_cuda:
                policy(app, "auto")
                app.request("/local-ai/cuda-build", {"consent": True, "profile_id": profile})
                build = wait(lambda: app.request("/local-ai/cuda-build"), lambda b: b["end_confirmed"], seconds=1900)
                report["cuda_build"] = build
                save()
                assert build["state"] == "ready", build
                reason = prepare(app)
                if reason:
                    skip("user-CUDA", reason)
                else:
                    generation = probe(app, profile)
                    runtime = app.request("/local-ai/runtime")
                    assert runtime["backend"] == "CUDA" and runtime["gpu_verified"], runtime
                    report["measurements"].append(
                        {
                            "mode": "user-CUDA",
                            "result": "PASS",
                            "tokens_per_second": generation["tokens_per_second"],
                            "runtime": runtime,
                        }
                    )
            report["result"] = "PASS" if all(m["result"] == "PASS" for m in report["measurements"]) else "INCOMPLETE"
    except (AssertionError, RuntimeError, OSError) as exc:
        report["result"] = "FAIL"
        report["error"] = str(exc)
        save()
        raise
    finally:
        save()
    print(
        json.dumps(
            {
                "result": report["result"],
                "measurements": [
                    {k: v for k, v in m.items() if k in {"mode", "result", "tokens_per_second", "reason"}}
                    for m in report["measurements"]
                ],
                "report": str(args.output),
            }
        )
    )


if __name__ == "__main__":
    main()
