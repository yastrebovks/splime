#!/usr/bin/env python3
"""One uninterrupted macOS/Linux, C/ru, installed-wheel/public/browser L3 gate.

Does not publish, tag, push, or deploy. Linux large-model/physical-GPU goldens
are explicitly NOT_RUN on the existing 8 GB CPU-only Docker host. Portable
SDK/server/Console suites and public/browser cases still execute on Linux.
"""

from pathlib import Path
import argparse
import datetime
import gzip
import json
import os
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--evidence", type=Path, required=True)
p.add_argument("--candidate-root", type=Path, required=True)
p.add_argument("--old-python", required=True)
p.add_argument("--clean-python", required=True)
p.add_argument("--macos-workspace", type=Path, required=True)
p.add_argument("--linux-container", required=True)
p.add_argument("--linux-clean-python", default="/tmp/clean-artifacts/bin/python")
p.add_argument("--node", required=True)
p.add_argument("--axe", required=True)
p.add_argument(
    "--no-capture", action="store_true", help="Run every browser assertion without retaining another set of PNGs."
)
a = p.parse_args()
out = a.evidence.resolve()
out.mkdir(parents=True, exist_ok=False)
result = {
    "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "complete": False,
    "components": [],
    "not_run": [
        {
            "check": "Linux NVIDIA/AMD GPU execution",
            "reason": "No physical GPU; owner report pending, explicitly not a prerequisite",
        },
        {
            "check": "Linux Docker execution",
            "reason": "The disposable Linux container has no host Docker socket. The requested real Docker cases run on macOS in both locales.",
        },
        {
            "check": "Linux model-weight goldens GP6/18–30/32–47",
            "reason": "Existing Docker host has 8 GB RAM, no Linux model setup, and owner forbids model/CUDA/image downloads. macOS runs the complete golden set in both locales.",
        },
        {"check": "GP18 external CDN mode", "reason": "Owner retains loopback reuse; no repeated model download"},
        {"check": "OpenClaw E2E", "reason": "External client not installed; known limitation"},
        {"check": "Windows", "reason": "Unsupported"},
    ],
}
base = {
    **os.environ,
    "PYTHONDONTWRITEBYTECODE": "1",
    "SPL_NODE": a.node,
    "PATH": str(Path(sys.executable).parent) + os.pathsep + str(Path(a.node).parent) + os.pathsep + os.environ["PATH"],
    "SPL_AXE_MODULE": str(a.axe),
    "SPL_PLAYWRIGHT_MODULE": str(
        Path(sys.executable).parent.parent / "lib/python3.13/site-packages/playwright/driver/package"
    ),
    "SPL_CHROME": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "SPL_QA_NO_SCREENSHOTS": "1",
    "PIP_FIND_LINKS": str(a.candidate_root / "wheels"),
    "UV_FIND_LINKS": str(a.candidate_root / "wheels"),
    "SPL_QA_SDK_WHEEL": str(a.candidate_root / "wheels/splime-0.6.0-py3-none-any.whl"),
    "SPL_DAEMON_SECRET_BACKEND": "file",
    "SPL_GOLDEN_NETWORK": "0",
}


def save():
    f = out / "results.tmp"
    f.write_text(json.dumps(result, indent=2) + "\n")
    f.replace(out / "results.json")


def run(name, command, cwd=ROOT, env=base):
    result["running"] = name
    save()
    print("START " + name, flush=True)
    start = time.monotonic()
    with gzip.open(out / (name.replace("/", "-") + ".log.gz"), "wb") as log:
        proc = subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert proc.stdout is not None
        while chunk := proc.stdout.read(65536):
            log.write(chunk)
        code = proc.wait()
    result["components"].append(
        {"name": name, "command": command, "exit_code": code, "seconds": round(time.monotonic() - start, 2)}
    )
    save()
    print(name + (" PASS " if code == 0 else " FAIL ") + str(result["components"][-1]["seconds"]) + "s", flush=True)


save()
for locale in ["C", "ru_RU.UTF-8"]:
    name = "macos-" + ("C" if locale == "C" else "ru")
    folder = out / name
    folder.mkdir()
    env = {**base, "LANG": locale, "LC_ALL": locale, "SPL_GOLDEN_EVIDENCE": str(folder)}
    run(name + "-full", [sys.executable, str(ROOT / "spl/qa/golden/run_macos_full.py"), "--with-docker"], env=env)
    smoke = out / (name + "-artifact.json")
    run(
        name + "-artifact",
        [a.clean_python, str(ROOT / "spl/integration_tests/release_artifact_smoke.py"), "--output", str(smoke)],
        env=env,
    )
    run(
        name + "-compatibility",
        [
            sys.executable,
            str(ROOT / "spl/integration_tests/release_compatibility.py"),
            "--old-python",
            a.old_python,
            "--new-python",
            a.clean_python,
            "--migration-fixture",
            str(ROOT / "spl-server/tests/fixtures/migrations/v0_4_5.sql"),
            "--output",
            str(out / (name + "-compatibility")),
        ],
        env=env,
    )
    run(
        name + "-old-console",
        [
            sys.executable,
            str(ROOT / "spl/integration_tests/release_console_compatibility.py"),
            "--console-root",
            str(a.candidate_root / "production-console"),
            "--node",
            a.node,
            "--output",
            str(out / (name + "-old-console.json")),
        ],
        env=env,
    )
    public_env = {
        **env,
        "SPL_QA_PYTHON": sys.executable,
        "SPL_L3_BROWSER_OUT": str(out / (name + "-browser")),
        "SPL_L3_CAPTURE": "1" if locale == "C" and not a.no_capture else "0",
    }
    link = a.macos_workspace / "qa/evidence"
    assert link.is_symlink(), "Expected owned workspace evidence symlink"
    target = out / (name + "-public")
    target.mkdir()
    link.unlink()
    link.symlink_to(target)
    run(name + "-public", ["bash", "qa/run_all.sh"], cwd=a.macos_workspace, env=public_env)
for locale in ["C", "ru_RU.UTF-8"]:
    name = "linux-" + ("C" if locale == "C" else "ru")
    run(
        name,
        [
            "docker",
            "exec",
            "-e",
            "LANG=" + locale,
            "-e",
            "LC_ALL=" + locale,
            a.linux_container,
            "/tmp/runtime/bin/python",
            "-B",
            "/source/spl/qa/golden/release_linux.py",
            "--evidence",
            "/evidence/" + out.name + "/" + name,
            "--clean-python",
            a.linux_clean_python,
        ],
    )
result.pop("running", None)
result["complete"] = True
result["finished_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
result["passed"] = all(x["exit_code"] == 0 for x in result["components"])
save()
print("L3 " + ("PASS" if result["passed"] else "FAIL") + "; see explicit NOT_RUN scope", flush=True)
raise SystemExit(0 if result["passed"] else 1)
