#!/usr/bin/env python3
"""One sequential macOS SDK/server/Console invocation; no follow-up subsets."""

from pathlib import Path
import argparse
import datetime
import gzip
import json
import os
import platform
import shutil
import subprocess
import sys
import time

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "--components",
    nargs="+",
    choices=["sdk", "server", "console"],
    default=["sdk", "server", "console"],
    help="Changed components for a part L2; omit for the final full gate.",
)
parser.add_argument(
    "--with-docker",
    action="store_true",
    help="Run the explicitly authorized Docker goldens and the complete SDK suite including Docker tests.",
)
args = parser.parse_args()
ROOT = Path(__file__).resolve().parents[3]
OUT = Path(os.environ.get("SPL_GOLDEN_EVIDENCE", ROOT / "qa/evidence/round-corrections")).resolve()
NODE = shutil.which(os.environ.get("SPL_NODE") or "node")
if platform.system() != "Darwin":
    raise SystemExit("This correction gate is macOS-only.")
OUT.mkdir(parents=True, exist_ok=True)
env = {
    **os.environ,
    "PYTHONDONTWRITEBYTECODE": "1",
    "SPL_DAEMON_SECRET_BACKEND": "file",
    "SPL_GOLDEN_PYTHON": sys.executable,
    "SPL_GOLDEN_NETWORK": "0",
    "SPL_GOLDEN_DOCKER": "1" if args.with_docker else "0",
    "SPL_GOLDEN_EVIDENCE": str(OUT),
    "PATH": str(Path(sys.executable).parent)
    + os.pathsep
    + (str(Path(NODE).parent) + os.pathsep if NODE else "")
    + os.environ["PATH"],
}
commands = [
    ("goldens", ROOT, ["bash", str(ROOT / "qa/golden/run_all.sh")]),
    (
        "sdk",
        ROOT / "spl",
        [
            sys.executable,
            "-m",
            "pytest",
            "-o",
            "pythonpath=",
            *(() if args.with_docker else ("-m", "not docker")),
            "tests",
            "-q",
        ],
    ),
    ("server", ROOT / "spl-server", [sys.executable, "-m", "pytest", "-o", "pythonpath=", "tests", "-q"]),
    (
        "console",
        ROOT / "spl-frontend",
        [NODE, str(Path.home() / ".cache/node/corepack/v1/pnpm/11.9.0/bin/pnpm.cjs"), "run", "check"],
    ),
]
commands.append(
    (
        "task-locale",
        ROOT / "spl",
        [
            sys.executable,
            "-m",
            "pytest",
            "-o",
            "pythonpath=",
            "tests/core/test_personal_console_builder.py",
            "tests/personal/test_task_adapters.py",
            "tests/personal/test_speech_language.py",
            "tests/personal/test_meeting_notes.py",
            "tests/personal/test_build48_followup.py",
            "tests/personal/test_memory_admission.py",
            "tests/personal/test_chat_settings.py",
            "tests/core/test_chat_settings_ux.py",
            "tests/personal/test_local_ai.py",
            "tests/personal/test_process_locale.py",
            "tests/personal/test_host_controller_session94.py",
            "-q",
        ],
    )
)
commands = [
    c
    for c in commands
    if c[0] == "task-locale" and "sdk" in args.components or c[0] == "goldens" or c[0] in args.components
]
result = {
    "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "python": sys.executable,
    "node": NODE,
    "scope": "Full selected components on macOS/default locale; "
    + (
        "Docker goldens and SDK Docker tests included"
        if args.with_docker
        else "SDK Docker marker excluded; Docker goldens are not authorized"
    ),
    "selected_components": args.components,
    "with_docker": args.with_docker,
    "components": [],
    "complete": False,
}


def save():
    temp = OUT / "full-results.tmp"
    temp.write_text(json.dumps(result, indent=2) + "\n")
    temp.replace(OUT / "full-results.json")


save()
for name, cwd, command in commands:
    if name == "console" and not NODE:
        result["components"].append(
            {
                "name": name,
                "status": "SKIP",
                "exit_code": 0,
                "reason": "Node is unavailable: set SPL_NODE or install node on PATH.",
            }
        )
        save()
        print("console SKIP: Node unavailable", flush=True)
        continue
    started = time.monotonic()
    result["running"] = name
    save()
    print("Starting full " + name, flush=True)
    summary = []
    counts = {"passed": 0, "failed": 0, "skipped": 0}
    with gzip.open(OUT / ("full-" + name + ".log.gz"), "wb") as log:
        run_env = {**env, "LANG": "ru_RU.UTF-8", "LC_ALL": "ru_RU.UTF-8"} if name == "task-locale" else env
        proc = subprocess.Popen(command, cwd=cwd, env=run_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for line in proc.stdout:
            log.write(line)
            decoded = line.decode(errors="replace").strip()
            for marker, key in [("PASSED", "passed"), ("FAILED", "failed"), ("SKIPPED", "skipped")]:
                if marker in decoded and decoded.startswith("tests/"):
                    counts[key] += 1
                    if sum(counts.values()) % 100 == 0:
                        result["progress"] = {"component": name, **counts}
                        save()
                        log.flush()
            if (
                (decoded.startswith("GP") and (" PASS" in decoded or " FAIL" in decoded))
                or (" passed" in decoded and "===" in decoded)
                or decoded.startswith(("ℹ tests", "ℹ pass", "ℹ fail", "ℹ skipped", "ℹ duration", "FAILED ", "ERROR "))
            ):
                summary.append(decoded)
        code = proc.wait()
    result["components"].append(
        {
            "name": name,
            "command": command,
            "exit_code": code,
            "seconds": round(time.monotonic() - started, 2),
            "summary": summary[-100:],
        }
    )
    save()
    print(
        name + " " + ("PASS" if code == 0 else "FAIL") + " " + str(result["components"][-1]["seconds"]) + "s",
        flush=True,
    )
result.pop("running", None)
result["complete"] = True
result["finished_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
result["passed"] = all(c["exit_code"] == 0 for c in result["components"])
save()
raise SystemExit(0 if result["passed"] else 1)
