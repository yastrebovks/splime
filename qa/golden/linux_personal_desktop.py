"""Existing image only; project and freshly built SDK wheel are read-only."""

import json
import os
import subprocess
import sys
import time
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
wheel = Path(os.environ["SPL_PERSONAL_UX_WHEEL"]).resolve()
code = """import os,subprocess,sys
subprocess.run([sys.executable,'-m','pip','install','--no-index','--no-deps','--force-reinstall',os.environ['CANDIDATE_WHEEL']],check=True)
files=['test_desktop.py']
if os.environ.get('SPL_PERSONAL_UX_ITERATION')=='2':files+=['test_chat_settings.py','test_chat_review2.py','test_chat_ui2.py','test_chat_agents2.py','test_plugin_pin2.py','test_conversations.py','test_model_list_ux.py']
subprocess.run([sys.executable,'-m','pytest','-o','pythonpath=','-q','-p','no:cacheprovider',*['/workspace/spl/tests/personal/'+f for f in files]],cwd='/workspace/spl',check=True)
subprocess.run([sys.executable,'/workspace/spl/qa/golden/gp54_desktop.py'],cwd='/tmp',check=True)
"""
with tempfile.TemporaryDirectory() as directory:
    cid = Path(directory) / "container.cid"
    started = time.monotonic()
    command = [
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--cidfile",
        str(cid),
        "--mount",
        f"type=bind,source={ROOT},target=/workspace/spl,readonly",
        "--mount",
        f"type=bind,source={OUT},target=/evidence",
        "--mount",
        f"type=bind,source={wheel},target=/candidate.whl,readonly",
        "-e",
        "SPL_PERSONAL_UX_ITERATION=" + os.environ.get("SPL_PERSONAL_UX_ITERATION", "1"),
        "-e",
        "CANDIDATE_WHEEL=/candidate.whl",
        "-e",
        "SPL_CHROME=/usr/bin/chromium",
        "-e",
        "SPL_GOLDEN_EVIDENCE=/evidence",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
        "-e",
        "SPL_DAEMON_SECRET_BACKEND=file",
        "--entrypoint",
        "/tmp/l3/sdk/bin/python",
        "splime-l3:debian13",
        "-c",
        code,
    ]
    plugin = ROOT.parent / "spl-plugin/pyproject.toml"
    if plugin.exists():
        command[3:3] = ["--mount", f"type=bind,source={plugin},target=/workspace/spl-plugin/pyproject.toml,readonly"]
    # pip requires a valid wheel filename even on a bind mount.
    command[command.index(f"type=bind,source={wheel},target=/candidate.whl,readonly")] = (
        f"type=bind,source={wheel},target=/wheels/{wheel.name},readonly"
    )
    command[command.index("CANDIDATE_WHEEL=/candidate.whl")] = "CANDIDATE_WHEEL=/wheels/" + wheel.name
    try:
        result = subprocess.run(command, timeout=1800)
    finally:
        container = cid.read_text().strip() if cid.exists() else None
        if container:
            present = (
                subprocess.run(
                    ["docker", "container", "inspect", container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                ).returncode
                == 0
            )
            if present:
                subprocess.run(["docker", "rm", "-f", "-v", container], check=True, stdout=subprocess.DEVNULL)
    receipt = {
        "image": "splime-l3:debian13",
        "image_id": subprocess.check_output(
            ["docker", "image", "inspect", "splime-l3:debian13", "--format", "{{.Id}}"], text=True
        ).strip(),
        "project_read_only": True,
        "iteration": os.environ.get("SPL_PERSONAL_UX_ITERATION", "1"),
        "new_non_ui_tests": os.environ.get("SPL_PERSONAL_UX_ITERATION") == "2",
        "network": "none",
        "installed": "candidate SDK wheel only, --no-index --no-deps; no OS or Python dependency downloads",
        "container_removed": container is not None
        and subprocess.run(
            ["docker", "container", "inspect", container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        ).returncode
        != 0,
        "seconds": time.monotonic() - started,
    }
    (OUT / "linux-desktop.json").write_text(json.dumps(receipt, indent=2) + "\n")
    assert result.returncode == 0 and receipt["container_removed"], receipt
