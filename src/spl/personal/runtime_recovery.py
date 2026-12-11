"""Positive OS evidence for owned process END, including a lost supervisor.

A PID is never authority to signal. A live orphan must match the complete
persisted launch witness before any process in its tree is touched.
"""

from pathlib import Path
import json
import math
import os
import time

import psutil

from .local_python.environment import write_json
from .local_python.process_guard import kernel_birth, process_metadata


def read_record(path):
    from spl.model_client import private_json

    try:
        value = private_json(Path(path), limit=65536)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def process_state(identity):
    """absent includes PID reuse; inaccessible is deliberately not absence."""
    if not identity or type(identity.get("pid")) is not int:
        return "unproven"
    try:
        process = psutil.Process(identity["pid"])
        if process.status() == psutil.STATUS_ZOMBIE:
            return "absent"
        if "kernel_started_at" in identity:
            expected = identity["kernel_started_at"]
            if type(expected) not in (int, float) or not math.isfinite(expected) or expected < 0:
                return "unproven"
            observed = kernel_birth(process)
            if observed is None:
                return "unproven"
            return "alive" if observed == expected else "absent"
        # Existing persisted records retain their exact legacy interpretation.
        if type(identity.get("started_at")) not in (int, float):
            return "unproven"
        if process.create_time() != identity["started_at"]:
            return "absent"
        return "alive"
    except psutil.NoSuchProcess:
        return "absent"
    except psutil.AccessDenied:
        return "unproven"


def worker_witness(child, command):
    process = psutil.Process(child.pid)
    return {
        **process_metadata(process),
        "pgid": os.getpgid(child.pid),
        "executable": process.exe(),
        "command": list(command),
    }


def group_empty(group):
    if type(group) is not int or group <= 1:
        return False
    for process in psutil.process_iter(["pid", "status"]):
        try:
            if os.getpgid(process.pid) == group and process.status() != psutil.STATUS_ZOMBIE:
                return False
        except (ProcessLookupError, psutil.NoSuchProcess):
            continue
        except (PermissionError, psutil.AccessDenied):
            return False
    return True


def matches_worker(witness):
    if process_state(witness) != "alive" or not witness.get("command") or not witness.get("executable"):
        return False
    try:
        process = psutil.Process(witness["pid"])
        return (
            os.getpgid(process.pid) == witness.get("pgid")
            and process.exe() == witness["executable"]
            and process.cmdline() == witness["command"]
        )
    except (OSError, psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def stop_orphan(witness, *, grace=1):
    if not matches_worker(witness):
        return False
    leader = psutil.Process(witness["pid"])
    # psutil Process signal methods check create_time again, fencing PID reuse.
    try:
        members = {p.pid: p for p in [leader, *leader.children(recursive=True)]}
        for process in psutil.process_iter(["pid"]):
            try:
                if os.getpgid(process.pid) == witness["pgid"]:
                    members[process.pid] = process
            except (ProcessLookupError, psutil.NoSuchProcess):
                continue
        if not matches_worker(witness):
            return False
        for process in members.values():
            try:
                process.terminate()
            except psutil.NoSuchProcess:
                pass
        _, alive = psutil.wait_procs(list(members.values()), timeout=grace)
        for process in alive:
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
        psutil.wait_procs(alive, timeout=2)
    except (PermissionError, psutil.AccessDenied, psutil.NoSuchProcess):
        return False
    return process_state(witness) == "absent" and group_empty(witness["pgid"])


def confirm_end(directory, identity=None, *, clean_orphan=False):
    directory = Path(directory)
    identity = identity or read_record(directory / "identity.json")
    status = read_record(directory / "status.json") or {}
    if process_state(identity) != "absent":
        return False
    witness = read_record(directory / "worker-identity.json")
    if witness is None and status.get("worker_pid") and status.get("worker_started_at"):
        # Older supervisors persisted only PID/time. These can prove absence,
        # but are never sufficient authority to terminate a live process.
        witness = {"pid": status["worker_pid"], "started_at": status["worker_started_at"], "pgid": status["worker_pid"]}
        if "worker_kernel_started_at" in status:
            witness["kernel_started_at"] = status["worker_kernel_started_at"]
    if witness:
        if clean_orphan and process_state(witness) == "alive":
            stop_orphan(witness)
        if process_state(witness) != "absent" or not group_empty(witness.get("pgid")):
            return False
    elif not status.get("exit_confirmed"):
        # No worker witness: a crash in the launch window is not proof of END.
        return False
    journal = read_record(directory / "docker-ownership.json")
    if (
        clean_orphan
        and journal
        and not journal.get("end_confirmed")
        and {"endpoint", "engine_id", "name", "labels"} <= set(journal)
    ):
        from .task_docker import cleanup, DockerSourceError

        try:
            cleanup(directory / "docker-ownership.json")
            journal = read_record(directory / "docker-ownership.json")
        except (OSError, ValueError, DockerSourceError):
            return False
    if (directory / "docker-ownership.json").exists() and (journal is None or not journal.get("end_confirmed")):
        return False
    if not status.get("exit_confirmed"):
        status.update(
            exit_confirmed=True, exit_confirmed_by="os_scan", end_confirmed_at=time.time(), state="interrupted"
        )
        status.setdefault("events", []).append({"phase": "recovery", "message": "END confirmed by OS scan."})
        write_json(directory / "status.json", status)
    return True


def stop_grace(configuration=None, backend=None, *, task=False):
    """A bounded grace for native cancellation, never an END assumption."""
    if task:
        return 10
    return 20 if backend == "CPU" or (configuration or {}).get("run_on") == "cpu" else 8
