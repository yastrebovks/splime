#!/usr/bin/env python3
"""Stage2.1: five-minute idle budget and Agent controller-only overhead."""

from pathlib import Path
import json
import os
import platform
import time
import threading
import psutil
from support import Personal, main, wait
from agent_support import setup, publish, tool, run, finish


def sample_supervisors(children, races, denied):
    total = 0
    for child in children:
        try:
            if "spl.personal.local_python.supervisor" in " ".join(child.cmdline()):
                total += child.memory_info().rss
        except psutil.NoSuchProcess:
            races.append(child.pid)
        except psutil.AccessDenied:
            denied.append(child)
    return total


def confirm_sample_end(processes, seconds=1):
    """A permission error is never silently accepted for a live owned process."""
    pending = list({p.pid: p for p in processes}.values())
    count = len(pending)
    deadline = time.monotonic() + seconds
    while pending:
        live = []
        for process in pending:
            try:
                ended = not process.is_running() or process.status() == psutil.STATUS_ZOMBIE
            except psutil.NoSuchProcess:
                ended = True
            except psutil.AccessDenied:
                ended = False
            if not ended:
                live.append(process)
        assert not live or time.monotonic() < deadline, "Sampled owned process END unproven: " + str(
            [p.pid for p in live]
        )
        pending = live
        if pending:
            time.sleep(0.01)
    return count


def measure(idle_seconds=300):
    started = time.monotonic()
    with Personal() as app:
        cold = time.monotonic() - started
        initial = app.request("/diagnostics/overhead")
        samples = []
        for i in range(idle_seconds // 5 + 1):
            p = psutil.Process(app.proc.pid)
            samples.append(
                {
                    "elapsed_seconds": i * 5,
                    "rss_bytes": p.memory_info().rss,
                    "threads": p.num_threads(),
                    "children": len(p.children(recursive=True)),
                }
            )
            if i and i % 3 == 0:
                app.request("/session")
            if i < idle_seconds // 5:
                time.sleep(5)
        final = app.request("/diagnostics/overhead")
        idle = {
            "duration_seconds": idle_seconds,
            "rss_bytes": max(x["rss_bytes"] for x in samples),
            "cpu_seconds": final["cpu_seconds"] - initial["cpu_seconds"],
            "threads": max(x["threads"] for x in samples),
            "children": max(x["children"] for x in samples),
            "session_heartbeats": idle_seconds // 15,
            "polls": {
                k: final["maintenance_polls"][k] - initial["maintenance_polls"][k] for k in initial["maintenance_polls"]
            },
            "samples": samples,
        }
        assert idle["children"] == 0 and idle["polls"] == {"models": 0, "agents": 0}, idle
        f = setup(app)
        a = publish(app, [tool(f)], name="Overhead measurement")
        # Native model startup/file verification is preparation, excluded below.
        app.request("/local-ai/runtime/load", {"profile_id": "qwen3.5-4b"})
        baseline = app.request("/diagnostics/overhead")
        observed = []
        races = []
        denied = []
        stop = threading.Event()

        def monitor():
            p = psutil.Process(app.proc.pid)
            while not stop.wait(0.05):
                children = p.children(recursive=True)
                supervisors = sample_supervisors(children, races, denied)
                observed.append(
                    {"rss_bytes": p.memory_info().rss, "children": len(children), "supervisor_rss_bytes": supervisors}
                )

        thread = threading.Thread(target=monitor)
        thread.start()
        clock = time.monotonic()
        try:
            r = finish(app, run(app, a))
        finally:
            stop.set()
            thread.join(2)
        wall = time.monotonic() - clock
        assert not thread.is_alive(), "Agent sampler did not stop"
        checking = time.monotonic()
        confirmed = confirm_sample_end(denied)
        end_wait = time.monotonic() - checking
        assert observed, "Agent measurement produced no samples"
        assert max(x["supervisor_rss_bytes"] for x in observed) > 0, "No supervisor RSS sample was observed"
        native = sum(t.get("elapsed_seconds") or 0 for t in r["trace"] if t["type"] == "model")
        tasks = [t for t in app.request("/python/tasks") if t.get("agent_run_id") == r["id"]]
        functions = sum(t["duration_seconds"] for t in tasks)
        result = {
            "cold_start_authenticated_seconds": cold,
            "idle": idle,
            "agent": {
                "wall_seconds": wall,
                "model_seconds": native,
                "function_seconds": functions,
                "controller_and_dispatch_seconds": max(0, wall - native - functions),
                "personal_rss_before": baseline["rss_bytes"],
                "personal_rss_peak": max(x["rss_bytes"] for x in observed),
                "personal_rss_delta": max(x["rss_bytes"] for x in observed) - baseline["rss_bytes"],
                "supervisor_rss_peak": max(x["supervisor_rss_bytes"] for x in observed),
                "children_peak": max(x["children"] for x in observed),
                "idle_children": baseline["children"],
                "user_function_processes_excluded_from_rss": True,
                "model_weight_processes_excluded_from_rss": True,
                "run_id": r["id"],
                "ended_process_sample_races": len(races) + confirmed,
                "permission_denied_samples": len(denied),
                "confirmed_denied_sample_ends": confirmed,
                "sample_end_wait_seconds": end_wait,
                "measurement_errors": [],
            },
        }
        return result


def check():
    filename = (
        "personal_overhead_budget_linux.json" if platform.system() == "Linux" else "personal_overhead_budget.json"
    )
    path = Path(__file__).parent / "fixtures" / filename
    assert path.is_file(), "Five-minute measured Personal overhead budget is not recorded"
    result = measure()
    out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
    out.mkdir(parents=True, exist_ok=True)
    (out / "gp45-overhead.json").write_text(json.dumps(result, indent=2))
    budget = json.loads(path.read_text())
    assert result["idle"]["rss_bytes"] <= budget["rss_bytes"], (result["idle"], budget)
    assert result["idle"]["cpu_seconds"] <= budget["cpu_seconds"], (result["idle"], budget)
    assert result["idle"]["threads"] <= budget["threads"], (result["idle"], budget)


if __name__ == "__main__":
    main(45, check)
