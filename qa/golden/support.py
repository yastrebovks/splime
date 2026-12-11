"""Real public CLI/HTTP golden paths. No product internals or response fixtures."""

from pathlib import Path
import contextlib
import gzip
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import re
import psutil
from threading import Event, Thread

ROOT = Path(__file__).resolve().parents[3]
PREFIX = "/personal/v1"


def operation():
    return str(uuid.uuid4())


def redact_diagnostics(value, credentials=()):
    """Redact credentials without truncating the resolver/exception cause."""
    for credential in credentials:
        if credential:
            value = value.replace(credential, "<redacted>")
    value = re.sub(r"(?i)(https?://)[^/\s@]+@", r"\1<redacted>@", value)
    value = re.sub(
        r"(?i)([?&](?:token|key|password|secret|credential|access_token|api_key)=)[^\s&#]+", r"\1<redacted>", value
    )
    return re.sub(r'(?i)(\bAuthorization\s*[:=]\s*(?:Bearer\s+)?)[^\s"<>]+', r"\1<redacted>", value)


def preserve_environment_diagnostics(root, output, credentials=()):
    """Keep failed builder output before a helper-owned temporary home closes.

    Never walk venv/site-packages, copy arbitrary user files or dump environment
    variables. Known credentials and URL authentication are redacted; package
    names, hashes and the actual resolver failure remain intact.
    """
    root = Path(root).resolve()
    output = Path(output)
    rows = []
    remaining = 8 << 20
    for path in root.glob("*/environment-builds/*/install.log"):
        if path.is_symlink() or not path.resolve().is_relative_to(root) or not path.is_file():
            continue
        size = path.stat().st_size
        record = {"path": str(path.relative_to(root)), "bytes": size, "truncated": False}
        if size > remaining:
            record.update(truncated=True, omitted="explicit_evidence_budget")
            rows.append(record)
            continue
        remaining -= size
        value = path.read_text(errors="replace")
        record["content"] = redact_diagnostics(value, credentials)
        rows.append(record)
    if not rows:
        return []
    output.mkdir(parents=True, exist_ok=True)
    target = output / ("cluster-environment-failure-" + str(time.time_ns()) + ".json.gz")
    with gzip.open(target, "wt") as stream:
        json.dump(
            {
                "schema": "spl.golden.environment_diagnostics.v1",
                "files": rows,
                "environment_policy": {
                    "uv_offline": os.environ.get("UV_OFFLINE") == "1",
                    "pip_no_index": os.environ.get("PIP_NO_INDEX") == "1",
                },
                "secret_redaction": "known credentials, URL userinfo and credential query parameters",
            },
            stream,
        )
    return [str(target)]


class APIError(RuntimeError):
    def __init__(self, status, value):
        self.status, self.value = status, value
        super().__init__(f"HTTP {status}: {value.get('error', {}).get('message', 'request failed')}")


def wait(read, predicate, *, seconds=30, message="Operation did not finish"):
    deadline = time.monotonic() + seconds
    while True:
        value = read()
        if predicate(value):
            return value
        assert time.monotonic() < deadline, message
        time.sleep(0.05)


class Personal(contextlib.AbstractContextManager):
    def __enter__(self):
        self.temp = tempfile.TemporaryDirectory(prefix="splime-golden-", delete=False)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "personal"
        self.owned_identities = {}
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.env = dict(
            os.environ,
            SPL_PERSONAL_HOST_ROOT=str(self.root / "host"),
            PYTHONDONTWRITEBYTECODE="1",
            SPL_DAEMON_SECRET_BACKEND="file",
        )
        try:
            self.start()
        except (AssertionError, APIError, OSError, subprocess.SubprocessError, KeyboardInterrupt, SystemExit):
            self.stop()
            self.assert_no_owned_processes()
            self.temp.cleanup()
            raise
        return self

    def start(self):
        self.log = (self.root / f"private-{time.time_ns()}.log").open("w")
        # Exercise the installed product environment independently of optional
        # test-runner dependencies; both environments must contain this candidate.
        personal_python = os.environ.get("SPL_GOLDEN_PERSONAL_PYTHON", sys.executable)
        self.proc = subprocess.Popen(
            [
                personal_python,
                "-m",
                "spl.personal.launcher",
                "--home",
                str(self.home),
                "--port",
                str(self.port),
                "--reserve-bytes",
                "0",
                "serve",
            ],
            env=self.env,
            stdout=self.log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        deadline = time.monotonic() + 30
        while True:
            assert self.proc.poll() is None, "Personal exited during startup (private log retained until cleanup)"
            try:
                with urllib.request.urlopen(self.origin, timeout=1) as response:
                    installation = response.headers["X-SPL-Installation"]
                    generation = response.headers["X-SPL-Generation"]
                break
            except (urllib.error.URLError, TimeoutError):
                assert time.monotonic() < deadline, "Personal startup timed out"
                time.sleep(0.05)
        # Use the supported SDK owner bootstrap: verified home control socket,
        # one-use launcher ticket, real HTTP exchange and the normal cookie jar.
        # Keep this helper's own HTTP/APIError path for every golden assertion.
        from spl.personal.local_python.mcp import PersonalClient, ClientError

        try:
            owner = PersonalClient(self.home)
        except ClientError:
            raise AssertionError("Supported Personal owner bootstrap failed") from None
        assert owner.origin == self.origin, "Owner bootstrap selected another instance"
        assert owner.session["installation_id"] == installation, "Owner installation changed during startup"
        assert owner.session["generation"] == generation, "Owner generation changed during startup"
        self.client = owner.client
        self.session = owner.session
        # Preserve the golden's existing source/provenance instead of adopting
        # the SDK source marker merely because bootstrap uses PersonalClient.
        self.headers = {
            key: owner.headers[key] for key in ("Origin", "Content-Type", "X-CSRF-Token", "X-SPL-Generation")
        }

    def request(self, path, body=None, *, method=None):
        req = urllib.request.Request(
            self.origin + PREFIX + path,
            data=None if body is None else json.dumps(body).encode(),
            headers=self.headers,
            method=method,
        )
        try:
            with self.client.open(req, timeout=30) as response:
                return json.load(response)["data"]
        except urllib.error.HTTPError as exc:
            raise APIError(exc.code, json.load(exc)) from None

    def setup(self):
        result = self.request("/python/environment", {"operation_id": operation()})
        assert result["state"] == "ready", result
        return result

    def solution(self, source, *, filename="my_function.py", dependencies=None, provenance="owner"):
        saved = self.request(
            "/python/solutions",
            {
                "operation_id": operation(),
                "source": source,
                "filename": filename,
                "entrypoint": None,
                "name": None,
                "dependencies": dependencies or [],
                "provenance": provenance,
            },
        )
        return saved

    def approve(self, saved):
        return self.request(
            "/python/solutions/" + saved["id"] + "/approve",
            {"operation_id": operation(), "source_digest": saved["source_digest"]},
        )

    def run(self, saved, arguments, *, timeout=30, key=None):
        return self.request(
            "/python/tasks",
            {
                "operation_id": key or operation(),
                "solution_id": saved["id"],
                "arguments": arguments,
                "timeout_seconds": timeout,
            },
        )

    def task(self, task):
        return self.request("/python/tasks/" + task["id"])

    def finish(self, task, state="succeeded", seconds=45):
        result = wait(
            lambda: self.task(task),
            lambda t: t["state"] in {"succeeded", "failed", "cancelled", "timed_out", "interrupted", "unknown"},
            seconds=seconds,
        )
        assert result["state"] == state, result
        return result

    def owned_processes(self):
        # Match this scenario's private root (including detached supervisors),
        # then bind every descendant by PID + kernel creation time.
        result = {}
        for p in psutil.process_iter(["pid", "create_time", "cmdline", "status"]):
            try:
                if p.info["status"] != psutil.STATUS_ZOMBIE and any(
                    str(self.root) in a for a in (p.info["cmdline"] or [])
                ):
                    for child in [p, *p.children(recursive=True)]:
                        result[child.pid] = child.create_time()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return result

    def assert_no_owned_processes(self):
        self.owned_identities.update(self.owned_processes())
        deadline = time.monotonic() + 12
        while True:
            remaining = []
            for pid, started in self.owned_identities.items():
                try:
                    p = psutil.Process(pid)
                    if p.create_time() == started and p.status() != psutil.STATUS_ZOMBIE:
                        remaining.append(pid)
                except psutil.NoSuchProcess:
                    pass
            if not remaining:
                return
            assert time.monotonic() < deadline, "Scenario left exact owned processes: " + str(remaining)
            time.sleep(0.05)

    def stop(self, *, crash=False):
        self.owned_identities.update(self.owned_processes())
        process = getattr(self, "proc", None)
        if process is not None and process.poll() is None:
            try:
                os.kill(process.pid, signal.SIGKILL if crash else signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.proc.wait(timeout=5)
        log = getattr(self, "log", None)
        if log:
            log.close()

    def __exit__(self, *args):
        if args and args[0] is not None:
            output = Path(os.environ.get("SPL_GOLDEN_EVIDENCE", ROOT / "qa/evidence/runtime-r1"))
            output.mkdir(parents=True, exist_ok=True)
            diagnostics = {
                str(p.relative_to(self.home)): p.read_text(errors="replace")[:32768]
                for p in (self.home / "python/tasks").glob("*/supervisor.log")
            }
            with gzip.open(output / f"failure-jobs-{time.time_ns()}.json.gz", "wt") as stream:
                json.dump(diagnostics, stream)
        self.stop()
        self.assert_no_owned_processes()
        self.temp.cleanup()


def main(number, check):
    started = time.monotonic()
    observed = {}
    stop = Event()

    def monitor():
        while not stop.wait(0.05):
            for process in psutil.Process().children(recursive=True):
                try:
                    observed[process.pid] = process.create_time()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass

    watcher = Thread(target=monitor, daemon=True)
    watcher.start()
    failure = None
    try:
        check()
    except (AssertionError, APIError, OSError, subprocess.SubprocessError, KeyboardInterrupt, SystemExit) as exc:
        failure = exc
    finally:
        stop.set()
        watcher.join(2)
        deadline = time.monotonic() + 12
        while True:
            remaining = []
            for pid, birth in list(observed.items()):
                try:
                    p = psutil.Process(pid)
                    if p.create_time() == birth and p.status() != psutil.STATUS_ZOMBIE:
                        remaining.append(pid)
                except psutil.NoSuchProcess:
                    pass
            if not remaining:
                break
            if time.monotonic() >= deadline:
                failure = AssertionError("Golden left exact owned processes: " + str(remaining))
                break
            time.sleep(0.05)
    if failure is not None:
        # Never include private startup logs, cookies, codes or environment.
        detail = "Interrupted" if isinstance(failure, (KeyboardInterrupt, SystemExit)) else str(failure)
        message = detail[:900] + (
            "… [terminal summary shortened; inspect scenario diagnostic artifacts]" if len(detail) > 900 else ""
        )
        frame = failure.__traceback__
        while frame is not None and frame.tb_next is not None:
            frame = frame.tb_next
        location = f" [{Path(frame.tb_frame.f_code.co_filename).name}:{frame.tb_lineno}]" if frame is not None else ""
        print(f"GP{number} FAIL: {message}{location}", flush=True)
        raise SystemExit(130 if isinstance(failure, KeyboardInterrupt) else 1) from None
    print(f"GP{number} PASS ({time.monotonic() - started:.1f}s)", flush=True)
