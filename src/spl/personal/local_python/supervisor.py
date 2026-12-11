"""Watch the owner's pipe and drain an owned process tree before any terminal state."""

from pathlib import Path
import json
import os
import re
import select
import signal
import subprocess
import sys
import threading
import time

import psutil

from .environment import write_json
from .process_guard import process_metadata
from spl.model_client import private_json

LOG_LIMIT = 65536
NATIVE_OUTPUT_LIMIT = 8 << 20


class OwnedProcess:
    """Controller-side handle for a native service with the same owner watchdog."""

    def __init__(
        self, directory, command, *, timeout=300, environment=None, stop_grace=10, memory_bytes=None, stdout_path=None
    ):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        job = {
            "server_command": command,
            "commands": [],
            "environment_ready": None,
            "dependencies": [],
            "timeout_seconds": timeout,
            "runtime_diagnostics": True,
            "worker_result": str(self.directory / "unused-result.json"),
            "stop_grace_seconds": stop_grace,
        }
        if environment is not None:
            job["server_environment"] = environment
        if memory_bytes is not None:
            job["memory_limit_bytes"] = memory_bytes
        if stdout_path is not None:
            target = Path(stdout_path)
            if (
                not target.is_absolute()
                or target.parent.resolve() != self.directory.parent.resolve()
                or target.is_symlink()
            ):
                raise ValueError("Native output must be a private file in the task directory.")
            job["native_stdout"] = str(target)
        path = self.directory / "job.json"
        write_json(path, job)
        self.owner_fd_lock = threading.Lock()
        read_fd, self.owner_fd = os.pipe()
        with (self.directory / "supervisor.log").open("wb") as log:
            try:
                self.process = subprocess.Popen(
                    [sys.executable, "-I", "-B", "-m", "spl.personal.local_python.supervisor", str(path), str(read_fd)],
                    pass_fds=(read_fd,),
                    cwd=self.directory,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            finally:
                os.close(read_fd)
        try:
            self.identity = process_metadata(psutil.Process(self.process.pid))
        except psutil.NoSuchProcess:
            self.identity = {
                "pid": self.process.pid,
                "started_at": None,
                "kernel_started_at": None,
                "ended_at_launch": self.process.poll() is not None,
            }
        except psutil.AccessDenied:
            self.identity = {"pid": self.process.pid, "started_at": None, "kernel_started_at": None}

    def status(self):
        path = self.directory / "status.json"
        return (
            json.loads(path.read_text())
            if path.is_file()
            else {"state": "starting", "exit_confirmed": False, "memory_bytes": 0}
        )

    def ended(self):
        from ..runtime_recovery import confirm_end

        self.process.poll()
        return confirm_end(self.directory, self.identity, clean_orphan=True)

    def close(self, *, force=False):
        (self.directory / "cancel").touch()
        if force:
            (self.directory / "force-stop").touch()
        job = json.loads((self.directory / "job.json").read_text())
        try:
            self.process.wait(timeout=4 if force else job.get("stop_grace_seconds", 0.4) + 4)
        except subprocess.TimeoutExpired:
            return self.ended()
        finally:
            # Claim the descriptor once. Never hold this lock while waiting:
            # an explicit Force stop must interrupt an existing graceful close.
            with self.owner_fd_lock:
                fd, self.owner_fd = self.owner_fd, None
            if fd is not None:
                os.close(fd)
        return self.ended()


def group_members(group):
    result = []
    for process in psutil.process_iter(["pid", "create_time", "status"]):
        try:
            if os.getpgid(process.pid) == group and process.status() != psutil.STATUS_ZOMBIE:
                result.append(process)
        except (ProcessLookupError, PermissionError, psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return result


def end_tree(child, *, grace=0.4, force_path=None):
    """Our child has a private session; its group cannot belong to another job."""
    members = group_members(child.pid)
    descendants = []
    for process in members:
        try:
            descendants.extend(process.children(recursive=True))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    owned = {p.pid: p for p in [*members, *descendants]}
    group_term_sent = False
    if members:
        try:
            os.killpg(child.pid, signal.SIGTERM)
            group_term_sent = True
        except (ProcessLookupError, PermissionError):
            # macOS may race a just-ended/zombie group. This is not END proof;
            # try known members individually, then independently verify below.
            pass
    group_ids = {p.pid for p in members}
    for process in owned.values():
        if group_term_sent and process.pid in group_ids:
            continue  # killpg already delivered TERM; a second TERM can abort cleanup.
        try:
            process.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if force_path and force_path.exists():
            break
        child.poll()
        if not group_members(child.pid):
            break
        time.sleep(0.02)
    for process in owned.values():
        try:
            if process.is_running() and process.status() != psutil.STATUS_ZOMBIE:
                process.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    # macOS can return EPERM for a group containing only adopted zombies.
    # Do not signal an already-ended group; exit is verified below instead.
    if group_members(child.pid):
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        child.poll()
        remaining = []
        for process in owned.values():
            try:
                if process.is_running() and process.status() != psutil.STATUS_ZOMBIE:
                    remaining.append(process.pid)
            except psutil.NoSuchProcess:
                pass
            except psutil.AccessDenied:
                remaining.append(process.pid)
        if child.poll() is not None and not remaining and not group_members(child.pid):
            return True
        time.sleep(0.02)
    return False


def main():
    path = Path(sys.argv[1])
    owner_fd = int(sys.argv[2])
    job = json.loads(path.read_text())
    directory = path.parent
    write_json(directory / "identity.json", process_metadata(psutil.Process(os.getpid())))
    stop = directory / "cancel"
    if "docker" in job:
        from spl.core.node_runtime import DockerNodeRuntime

        def stopped():
            if select.select([owner_fd], [], [], 0)[0]:
                return "interrupted"
            if stop.exists():
                return "cancelled"
            return None

        try:
            DockerNodeRuntime().execute_source(
                job, directory, stopped, lambda value: write_json(directory / "status.json", value)
            )
        finally:
            os.close(owner_fd)
        return
    status = {"state": "starting", "memory_bytes": 0, "logs_truncated": False, "events": [], "exit_confirmed": False}
    byte_counts = {"stdout": 0, "stderr": 0}
    log_lock = threading.Lock()

    def snapshot():
        with log_lock:
            write_json(directory / "status.json", status)

    def capture_stream(stream, name):
        tail = b""
        last_fact = None
        facts_saved = 0
        buffers = {}
        memory_saved = None
        native = name == "stdout" and job.get("native_stdout")
        output = (
            os.fdopen(os.open(native, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "wb", buffering=0)
            if native
            else (directory / (name + ".log")).open("ab", buffering=0)
        )
        with output:
            while data := os.read(stream.fileno(), 4096):
                with log_lock:
                    remaining = max(0, (NATIVE_OUTPUT_LIMIT if native else LOG_LIMIT) - byte_counts[name])
                    output.write(data[:remaining])
                    byte_counts[name] += min(len(data), remaining)
                    if len(data) > remaining:
                        status["native_output_too_large" if native else "logs_truncated"] = True
                    if (
                        name == "stderr"
                        and job.get("runtime_diagnostics") is True
                        and "server_command" in job
                        and facts_saved < 16
                    ):
                        tail = (tail + data)[-8192:]
                        for allocation in re.finditer(
                            rb"((?:Metal|MTL[0-9]+)[A-Za-z0-9_]*)\s+([A-Za-z_]+) buffer size\s*=\s*([0-9]+(?:\.[0-9]+)?) MiB",
                            tail,
                        ):
                            kind = allocation[1].decode(errors="replace") + " " + allocation[2].decode()
                            buffers[kind] = int(float(allocation[3]) * (1 << 20))
                        if buffers and buffers != memory_saved:
                            write_json(directory / "runtime-gpu-memory.json", {"buffers_bytes": buffers})
                            memory_saved = dict(buffers)
                        match = re.search(rb"\boffloaded ([0-9]{1,6})/([0-9]{1,6}) layers to GPU\b", tail)
                        if match:
                            count, total = map(int, match.groups())
                            fact = {"offloaded_layers": count, "total_layers": total}
                            if 0 <= count <= total <= 65536 and fact != last_fact:
                                # Canonical integer facts only, never raw native lines or credentials.
                                write_json(directory / "status.json", status)
                                write_json(directory / "runtime-gpu.json", fact)
                                last_fact = fact
                                facts_saved += 1

    def capture(stream, name):
        try:
            capture_stream(stream, name)
        except OSError:
            with log_lock:
                status["capture_failed"] = True
        finally:
            stream.close()

    def output_failed():
        if status.get("capture_failed") or status.get("native_output_too_large"):
            status["error"] = {
                "type": "runtime_invalid_output",
                "message": "The engine output could not be saved within its supported size.",
                "frames": [],
                "traceback": "",
            }
            return True
        return False

    outcome = None
    started = time.monotonic()
    queued_seconds = 0.0
    commands = (
        [{"phase": "running", "command": job["server_command"]}]
        if "server_command" in job
        else [*job["commands"], {"phase": "running", "command": [job["python"], "-I", "-B", job["runner"], str(path)]}]
    )
    for command in commands:
        if stop.exists():
            outcome = "cancelled"
            status["exit_confirmed"] = True
            break
        if select.select([owner_fd], [], [], 0)[0]:
            outcome = "interrupted"
            status["exit_confirmed"] = True
            break
        if command["phase"] == "running" and job["environment_ready"]:
            write_json(Path(job["environment_ready"]), {"ready": True, "dependencies": job["dependencies"]})
        status["state"] = command["phase"]
        status["events"].append(
            {
                "phase": command["phase"],
                "message": "Installing " + ", ".join(job["dependencies"])
                if command["phase"] == "installing_dependencies"
                else command["phase"].replace("_", " "),
            }
        )
        snapshot()
        guarded = [
            sys.executable,
            "-I",
            "-B",
            str(Path(__file__).with_name("process_guard.py")),
            str(os.getpid()),
            str(directory),
            *command["command"],
        ]
        child = subprocess.Popen(
            guarded,
            cwd=directory,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL if job.get("native_stdout") else subprocess.PIPE,
            start_new_session=True,
            env=job.get("server_environment"),
        )
        status["worker_pid"] = child.pid
        try:
            worker = process_metadata(psutil.Process(child.pid))
            status["worker_started_at"] = worker["started_at"]
            status["worker_kernel_started_at"] = worker["kernel_started_at"]
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            status["worker_started_at"] = None
            status["worker_kernel_started_at"] = None
        readers = [
            threading.Thread(target=capture, args=(getattr(child, name), name))
            for name in ["stdout", "stderr"]
            if getattr(child, name) is not None
        ]
        for thread in readers:
            thread.start()
        try:
            deadline = time.monotonic() + (job["timeout_seconds"] if command["phase"] == "running" else 90)
            previous = time.monotonic()
            while child.poll() is None:
                if select.select([owner_fd], [], [], 0.05)[0]:
                    outcome = "interrupted"
                    break
                if stop.exists():
                    outcome = "cancelled"
                    break
                if output_failed():
                    outcome = "failed"
                    break
                now = time.monotonic()
                delta = now - previous
                previous = now
                waiting = None
                if command["phase"] == "running" and job.get("model_context"):
                    try:
                        waiting = private_json(directory / "model-wait.json", limit=2048)
                    except (OSError, ValueError):
                        pass
                queued = (
                    isinstance(waiting, dict)
                    and waiting.get("queued") is True
                    and type(waiting.get("sampled_at")) in (int, float)
                    and 0 <= time.time() - waiting["sampled_at"] <= 2
                )
                if queued:
                    deadline += delta
                    queued_seconds += delta
                    status["state"] = "queued"
                    status["queue_reason"] = waiting.get("queue_reason")
                    if queued_seconds >= job.get("model_queue_seconds", 1800):
                        outcome = "timed_out"
                        status["error"] = {
                            "type": "ModelQueueTimeout",
                            "message": "The Function model queue wait timed out.",
                            "frames": [],
                            "traceback": "",
                        }
                        break
                else:
                    status["state"] = command["phase"]
                    status.pop("queue_reason", None)
                if time.monotonic() >= deadline:
                    outcome = "timed_out"
                    break
                peak = 0
                members = group_members(child.pid)
                status["processes"] = max(status.get("processes", 0), len(members) + 1)
                for process in members:
                    try:
                        peak += process.memory_info().rss
                    except psutil.NoSuchProcess:
                        pass
                status["memory_bytes"] = max(status["memory_bytes"], peak)
                snapshot()
        finally:
            ended = (
                end_tree(child, grace=job["stop_grace_seconds"], force_path=directory / "force-stop")
                if "stop_grace_seconds" in job
                else end_tree(child)
            )
            for thread in readers:
                thread.join(timeout=1)
            ended = ended and not any(t.is_alive() for t in readers)
            status["exit_confirmed"] = ended
        if not ended:
            outcome = "unknown"
        elif stop.exists():
            outcome = "cancelled"
        elif output_failed():
            outcome = "failed"
        if outcome:
            break
        if child.returncode:
            outcome = "failed"
            if child.returncode == -signal.SIGKILL and not stop.exists():
                status["error"] = {
                    "type": "runtime_killed",
                    "message": "The runtime was killed by the system (SIGKILL). The cause is not confirmed.",
                    "frames": [],
                    "traceback": "",
                }
            if command["phase"] != "running":
                status["error"] = {
                    "type": "DependencyInstallError",
                    "message": "Could not install "
                    + ", ".join(job["dependencies"])
                    + ". Check the network connection and package availability.",
                    "frames": [],
                    "traceback": "",
                }
            break
    if outcome is None:
        outcome = "succeeded"
    worker_result = Path(job["worker_result"])
    status["state"] = outcome
    if outcome in {"succeeded", "failed"} and worker_result.exists():
        try:
            data = private_json(worker_result)
            if not isinstance(data, dict) or data.get("state") not in {"succeeded", "failed"}:
                raise ValueError("Invalid worker state")
            # The result is data. It cannot replace process/resource authority.
            if outcome != "failed" or data["state"] == "failed":
                status.update({k: data[k] for k in ("state", "result", "error") if k in data})
        except (OSError, ValueError):
            status.update(
                state="failed",
                error={
                    "type": "InvalidResult",
                    "message": "The worker did not return a bounded JSON result.",
                    "frames": [],
                    "traceback": "",
                },
            )
    elif outcome == "succeeded" and ("runner" in job or job.get("expects_result")):
        status["state"] = "failed"
    if status["state"] == "failed" and not status.get("error"):
        status["error"] = {
            "type": "ProcessExited",
            "message": f"The Python process ended with exit code {child.returncode} without a result.",
            "exit_code": child.returncode,
            "frames": [],
            "traceback": "",
        }
    if outcome == "interrupted":
        status["recovery"] = {"reason": "personal_process_ended", "action": "Terminated the owned process tree."}
    status["duration_seconds"] = max(0, time.monotonic() - started - queued_seconds)
    status["waiting_seconds"] = {"queue": queued_seconds}
    snapshot()
    os.close(owner_fd)


if __name__ == "__main__":
    main()
