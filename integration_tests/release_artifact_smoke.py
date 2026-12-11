"""Installed-wheel CLI/start/stop and platform-specific 300-second idle budget."""

from pathlib import Path
import argparse
import importlib.metadata
import json
import platform
import subprocess
import sys
import time

import psutil

SDK_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SDK_ROOT / "qa/golden"))
from support import Personal


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--record-baseline",
        action="store_true",
        help="Record an owner-approved prior build; does not claim release-gate PASS.",
    )
    parser.add_argument("--sdk-version", default="0.6.0")
    parser.add_argument("--server-version", default="0.6.0")
    args = parser.parse_args()
    import spl
    import daemon_server

    assert "site-packages" in str(spl.__file__) and "site-packages" in str(daemon_server.__file__)
    versions = {name: importlib.metadata.version(name) for name in ("splime", "spl-server")}
    assert versions == {"splime": args.sdk_version, "spl-server": args.server_version}, versions
    commands = [["splime-personal", "--help"], ["spl", "hardware"], ["splime-functions", "--help"]]
    for command in commands:
        result = subprocess.run(
            [str(Path(sys.executable).parent / command[0]), *command[1:]], capture_output=True, text=True, timeout=30
        )
        assert result.returncode == 0, (command, result.stderr)
        if command[1] == "hardware":
            assert isinstance(json.loads(result.stdout), dict)
    with Personal() as app:
        initial = app.request("/diagnostics/overhead")
        samples = []
        for index in range(61):
            process = psutil.Process(app.proc.pid)
            samples.append(
                {
                    "rss_bytes": process.memory_info().rss,
                    "threads": process.num_threads(),
                    "children": len(process.children(recursive=True)),
                }
            )
            if index and index % 3 == 0:
                app.request("/session")
            if index < 60:
                time.sleep(5)
        final = app.request("/diagnostics/overhead")
        idle = {
            "rss_bytes": max(x["rss_bytes"] for x in samples),
            "threads": max(x["threads"] for x in samples),
            "children": max(x["children"] for x in samples),
            "cpu_seconds": final["cpu_seconds"] - initial["cpu_seconds"],
            "duration_seconds": 300,
            "session_heartbeats": 20,
            "polls": {
                k: final["maintenance_polls"][k] - initial["maintenance_polls"][k] for k in initial["maintenance_polls"]
            },
        }
    document = {
        "passed": False,
        "versions": versions,
        "commands": commands,
        "idle": idle,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "stop_and_owned_process_END": True,
        "conditions": "Fresh venv; installed SDK/server wheels; no model process or execution preparation",
    }

    def save():
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(document, indent=2) + "\n")

    save()
    assert idle["children"] == 0 and idle["polls"] == {"models": 0, "agents": 0}, idle
    if args.record_baseline:
        document.update(passed=None, purpose="approved_prior_build_baseline", measurement_valid=True)
        save()
        print("Prior-build idle measurement recorded; no release-gate PASS claimed")
        return
    filename = (
        "personal_overhead_budget_linux.json" if platform.system() == "Linux" else "personal_overhead_budget.json"
    )
    budget = json.loads((SDK_ROOT / "qa/golden/fixtures" / filename).read_text())
    document["budget"] = budget
    save()
    for key in ["rss_bytes", "cpu_seconds", "threads"]:
        assert idle[key] <= budget[key], (key, idle, budget)
    document["passed"] = True
    save()
    print("Installed wheels CLI/start/300-second idle/confirmed stop PASS")


if __name__ == "__main__":
    main()
