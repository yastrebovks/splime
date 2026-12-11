"""Linux half of the single release invocation; existing prepared container only."""

from pathlib import Path
import argparse
import gzip
import json
import os
import subprocess
import sys
import time

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--evidence", type=Path, required=True)
p.add_argument("--clean-python", default="/tmp/clean-artifacts/bin/python")
a = p.parse_args()
a.evidence.mkdir(parents=True, exist_ok=True)
root = Path("/tmp/release-workspace")
node = "/usr/bin/node"
py = sys.executable
# Container user namespaces do not provide Chromium's OS sandbox. This
# wrapper uses the official installed binary; all web security/assertions stay
# enabled. It exists only in this disposable, isolated QA workspace.
chrome = root / ".l3-chromium.sh"
chrome.write_text('#!/bin/sh\nexec /usr/bin/chromium --no-sandbox --disable-dev-shm-usage "$@"\n')
chrome.chmod(0o700)
locale = os.environ["LANG"]
results = []
env = {
    **os.environ,
    "PATH": "/tmp/runtime/bin:" + os.environ["PATH"],
    "PYTHONDONTWRITEBYTECODE": "1",
    "SPL_DAEMON_SECRET_BACKEND": "file",
    "SPL_NODE": node,
    "SPL_GOLDEN_PYTHON": py,
    "SPL_GOLDEN_NETWORK": "0",
    "SPL_GOLDEN_DOCKER": "0",
    "SPL_GOLDEN_EVIDENCE": str(a.evidence / "golden"),
    "SPL_QA_PYTHON": py,
    "SPL_QA_NO_SCREENSHOTS": "1",
    "SPL_L3_CAPTURE": "0",
    "SPL_CHROME": str(chrome),
    "CHROME_PATH": str(chrome),
    "SPL_QA_NATIVE_LINUX": "1",
    "SPL_PLAYWRIGHT_MODULE": "/tmp/runtime/lib/python3.13/site-packages/playwright/driver/package",
    "SPL_AXE_MODULE": "/tmp/axe.min.js",
    "PIP_FIND_LINKS": "/candidate/wheels",
    "UV_FIND_LINKS": "/candidate/wheels",
    "SPL_QA_SDK_WHEEL": "/candidate/wheels/splime-0.6.0-py3-none-any.whl",
    "SPL_L3_BROWSER_OUT": str(a.evidence / "browser"),
}


def run(name, command, cwd=root):
    started = time.monotonic()
    print("START " + name, flush=True)
    with gzip.open(a.evidence / (name + ".log.gz"), "wb") as stream:
        r = subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert r.stdout is not None
        while chunk := r.stdout.read(65536):
            stream.write(chunk)
        r.wait()
    results.append(dict(name=name, exit_code=r.returncode, seconds=round(time.monotonic() - started, 2)))
    (a.evidence / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    print(name + (" PASS" if r.returncode == 0 else " FAIL"), flush=True)


run("sdk", [py, "-m", "pytest", "-o", "pythonpath=", "tests", "-m", "not docker", "-q"], root / "spl")
run("server", [py, "-m", "pytest", "-o", "pythonpath=", "tests", "-q"], root / "spl-server")
run("console", [node, "--run", "check"], root / "spl-frontend")
for script in sorted((root / "spl/qa/golden").glob("gp[0-9]*_*.py")):
    number = int(script.name.split("_")[0][2:])
    if number in [1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 31, 48]:
        run(script.stem, [py, str(script)])
run(
    "artifact",
    [
        a.clean_python,
        str(root / "spl/integration_tests/release_artifact_smoke.py"),
        "--output",
        str(a.evidence / "artifact.json"),
    ],
)
run(
    "compatibility",
    [
        py,
        str(root / "spl/integration_tests/release_compatibility.py"),
        "--old-python",
        "/tmp/published/bin/python",
        "--new-python",
        a.clean_python,
        "--migration-fixture",
        str(root / "spl-server/tests/fixtures/migrations/v0_4_5.sql"),
        "--output",
        str(a.evidence / "compatibility"),
    ],
)
run(
    "old-console",
    [
        py,
        str(root / "spl/integration_tests/release_console_compatibility.py"),
        "--console-root",
        "/candidate/production-console",
        "--node",
        node,
        "--output",
        str(a.evidence / "old-console.json"),
    ],
)
link = root / "qa/evidence"
assert link.is_symlink()
target = a.evidence / "public"
target.mkdir()
link.unlink()
link.symlink_to(target)
run("public", ["bash", "qa/run_all.sh"])
raise SystemExit(0 if all(r["exit_code"] == 0 for r in results) else 1)
