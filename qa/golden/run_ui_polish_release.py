#!/usr/bin/env python3
"""One final owner-bounded macOS/Docker, Linux Personal and browser gate."""

from pathlib import Path
import datetime
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

SDK = Path(__file__).resolve().parents[2]
WORK = SDK.parent
OUT = Path(os.environ.get("SPL_GOLDEN_EVIDENCE", SDK / "qa/evidence/release-finish-20261201")).resolve()
OUT.mkdir(parents=True, exist_ok=True)
version = json.loads((SDK / "release-contract.json").read_text())["version"]
candidate = WORK / "Release" / ("release-" + version)
node = shutil.which(os.environ.get("SPL_NODE") or "node")
if not node:
    raise SystemExit("The release candidate browser gate requires an existing Node executable in SPL_NODE or PATH.")
axe = Path(os.environ.get("SPL_AXE_MODULE", "/private/tmp/splime-personal-ux-axe.min.js"))
if not axe.is_file():
    raise SystemExit("Set SPL_AXE_MODULE to an existing axe-core script; no automatic download.")
env = {
    **os.environ,
    "PYTHONPATH": "",
    "PYTHONDONTWRITEBYTECODE": "1",
    "SPL_GOLDEN_PYTHON": sys.executable,
    "SPL_GOLDEN_NETWORK": "0",
    "SPL_GOLDEN_DOCKER": "0",
    "SPL_DAEMON_SECRET_BACKEND": "file",
    "SPL_AXE_MODULE": str(axe),
    "SPL_NODE": node,
    "SPL_BROWSER_SCREENSHOTS": "0",
    "SPL_GOLDEN_EVIDENCE": str(OUT),
    "PATH": str(Path(sys.executable).parent) + os.pathsep + str(Path(node).parent) + os.pathsep + os.environ["PATH"],
}
result = {
    "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "version": version,
    "scope": "macOS full --with-docker, offline Linux tests/personal + desktop, Personal browser matrix; no publication",
    "checks": [],
    "status": "RUNNING",
}
started = time.monotonic()


def save():
    result["seconds"] = time.monotonic() - started
    (OUT / "final-results.json").write_text(json.dumps(result, indent=2) + "\n")


def run(name, args, seconds=900, extra=None):
    print("START " + name, flush=True)
    begin = time.monotonic()
    # A subprocess writes to a file descriptor, bypassing GzipFile.write().
    # Capture raw output first, then compress it through the Python stream.
    with tempfile.TemporaryFile() as raw:
        try:
            p = subprocess.run(
                args, cwd=SDK, env={**env, **(extra or {})}, stdout=raw, stderr=subprocess.STDOUT, timeout=seconds
            )
            code = p.returncode
        except subprocess.TimeoutExpired:
            code = 124
        raw.seek(0)
        with gzip.open(OUT / (name + ".log.gz"), "wb") as log:
            shutil.copyfileobj(raw, log)
    item = {
        "name": name,
        "status": "PASS" if code == 0 else "FAIL",
        "exit_code": code,
        "seconds": time.monotonic() - begin,
        "command": args,
    }
    result["checks"].append(item)
    save()
    print(item["status"] + " " + name + f" ({item['seconds']:.1f}s)", flush=True)
    if code:
        result["status"] = "FAIL"
        save()
        raise SystemExit(1)


save()
run(
    "preflight-macos",
    [
        sys.executable,
        "qa/golden/preflight_release_env.py",
        "--platform",
        "macos",
        "--output",
        str(OUT / "preflight-macos.json"),
    ],
)
run("preflight-linux", [sys.executable, "qa/golden/linux_ui_polish.py", "--preflight-only"], 180)
run("release-identity", [sys.executable, "-m", "tools.generate_release_identity", "--check"])
for name in ["build.json", "static-integrity.json"]:
    assert json.loads((WORK / "spl-frontend" / name).read_text())["release_id"] == "splime-" + version, (
        "Refresh the legacy Console declaration/integrity before the gate: " + name
    )
receipt = json.loads((candidate / "artifacts.json").read_text())
assert receipt["version"] == version
for item in receipt["artifacts"]:
    p = (candidate / item["path"]).resolve()
    assert p.is_relative_to(candidate.resolve()) and p.is_file() and not p.is_symlink()
    assert hashlib.sha256(p.read_bytes()).hexdigest() == item["sha256"]
result["artifact_checks"] = {
    "status": "PASS",
    "count": len(receipt["artifacts"]),
    "manifest": str(candidate / "artifacts.json"),
}
save()
run(
    "macos-full",
    [sys.executable, "-B", "qa/golden/run_macos_full.py", "--with-docker"],
    7200,
    {"SPL_GOLDEN_EVIDENCE": str(OUT / "full")},
)
run("linux-personal", [sys.executable, "qa/golden/linux_ui_polish.py"], 1860)
run("browser-iteration1", [sys.executable, "qa/golden/browser_personal_ux_chat.py"])
run("browser-iteration2", [sys.executable, "qa/golden/browser_personal_ux_iter2.py"])
run("browser-polish", [sys.executable, "qa/golden/browser_ui_polish.py"])
run("browser-three-engine", [sys.executable, str(WORK / "spl-frontend/tools/cross-browser.py")], 1800)
result.update(status="PASS", finished_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
save()
print(f"UI polish/release gate PASS ({result['seconds'] / 60:.2f} min)", flush=True)
