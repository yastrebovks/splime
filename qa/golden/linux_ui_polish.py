"""Bounded Personal release check in the existing offline Debian image."""

import argparse
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

SDK = Path(__file__).resolve().parents[2]
OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"]).resolve()
CANDIDATE = SDK.parent / "Release/release-0.6.3"
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--preflight-only", action="store_true")
args = parser.parse_args()
wheelhouse = Path(os.environ.get("SPL_LINUX_WHEELHOUSE", CANDIDATE / "qa-wheels-linux")).resolve()
assert wheelhouse.is_dir(), "Prepare the explicitly approved Linux QA wheelhouse first."
image = "splime-l3:debian13"
image_id = subprocess.check_output(["docker", "image", "inspect", image, "--format", "{{.Id}}"], text=True).strip()
sdk_wheel = next((CANDIDATE / "public").glob("splime-*.whl"))
server_wheel = next((CANDIDATE / "private").glob("spl_server-*.whl"))
code = """import os, subprocess, sys
subprocess.run([sys.executable, '-m', 'pip', 'install', '--no-index', '--no-deps', '--force-reinstall', os.environ['SDK_WHEEL'], os.environ['SERVER_WHEEL']], check=True)
subprocess.run([sys.executable, '-m', 'pip', 'install', '--no-index', '--find-links', '/qa-wheels', '-r', '/qa-wheels/requirements.lock'], check=True)
subprocess.run([sys.executable, '/workspace/spl/qa/golden/preflight_release_env.py', '--platform', 'linux', '--output', '/evidence/preflight-linux.json'], check=True)
if os.environ.get('PREFLIGHT_ONLY') == '1':sys.exit(0)
subprocess.run([sys.executable, '-m', 'pytest', '-o', 'pythonpath=', '-p', 'no:cacheprovider', '-m', 'not docker', 'tests/personal', '-q'], cwd='/workspace/spl', check=True)
subprocess.run([sys.executable, '/workspace/spl/qa/golden/gp54_desktop.py'], cwd='/tmp', check=True)
"""
with tempfile.TemporaryDirectory(prefix="splime-polish-linux-") as tmp:
    cid = Path(tmp) / "container.cid"
    command = ["docker", "run", "--rm", "--pull=never", "--network", "none", "--cidfile", str(cid)]
    for source, target in [
        (SDK, "/workspace/spl"),
        (SDK.parent / "spl-server", "/workspace/spl-server"),
        (SDK.parent / "spl-plugin/pyproject.toml", "/workspace/spl-plugin/pyproject.toml"),
        (Path(os.environ.get("SPL_AXE_MODULE", "/private/tmp/splime-personal-ux-axe.min.js")), "/qa/axe.min.js"),
        (wheelhouse, "/qa-wheels"),
        (sdk_wheel, "/wheels/" + sdk_wheel.name),
        (server_wheel, "/wheels/" + server_wheel.name),
    ]:
        command += ["--mount", f"type=bind,source={source},target={target},readonly"]
    command += ["--mount", f"type=bind,source={OUT},target=/evidence"]
    for key, value in {
        "PREFLIGHT_ONLY": "1" if args.preflight_only else "0",
        "SDK_WHEEL": "/wheels/" + sdk_wheel.name,
        "SERVER_WHEEL": "/wheels/" + server_wheel.name,
        "SPL_AXE_MODULE": "/qa/axe.min.js",
        "SPL_CHROME": "/usr/bin/chromium",
        "SPL_NODE": "/usr/bin/node",
        "SPL_GOLDEN_EVIDENCE": "/evidence",
        "PYTHONDONTWRITEBYTECODE": "1",
        "SPL_DAEMON_SECRET_BACKEND": "file",
        "SPL_GOLDEN_NETWORK": "0",
    }.items():
        command += ["-e", key + "=" + value]
    command += ["--entrypoint", "/tmp/l3/sdk/bin/python", image, "-c", code]
    started = time.monotonic()
    exit_code = 124
    try:
        exit_code = subprocess.run(command, timeout=1800).returncode
    finally:
        container = cid.read_text().strip() if cid.exists() else None
        if (
            container
            and subprocess.run(
                ["docker", "container", "inspect", container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            ).returncode
            == 0
        ):
            subprocess.run(["docker", "rm", "-f", "-v", container], check=True, stdout=subprocess.DEVNULL)
        removed = (
            container is not None
            and subprocess.run(
                ["docker", "container", "inspect", container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            ).returncode
            != 0
        )
        receipt = {
            "image": image,
            "image_id": image_id,
            "network": "none",
            "project_read_only": True,
            "installed": "candidate SDK/server wheels and approved pinned QA wheels from readonly local wheelhouse; --no-index; no container downloads",
            "scope": "dependency/browser preflight only"
            if args.preflight_only
            else "tests/personal including new UI tests, excluding nested Docker; GP54 desktop golden",
            "nested_docker": "not available inside isolated container; covered by macOS --with-docker",
            "container_removed": removed,
            "seconds": time.monotonic() - started,
            "exit_code": exit_code,
        }
        (OUT / "linux-polish.json").write_text(json.dumps(receipt, indent=2) + "\n")
    assert exit_code == 0 and removed, receipt
