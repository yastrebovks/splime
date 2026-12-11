"""Disposable real CLI/HTTP services for public-interface reproductions."""

from contextlib import AbstractContextManager
from pathlib import Path
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error
import gzip
import traceback
import psutil
from spl import SPLClient
from spl.personal.runtime_recovery import worker_witness, matches_worker, process_state, group_empty, stop_orphan


def http(url, token=None, body=None, method=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(
        url, data=None if body is None else json.dumps(body).encode(), headers=headers, method=method
    )
    with urllib.request.urlopen(req, timeout=15) as response:
        return json.load(response)


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Services(AbstractContextManager):
    def __enter__(self):
        self.temp = tempfile.TemporaryDirectory(prefix="splime-repro-", delete=False)
        self.root = Path(self.temp.name).resolve()
        self.children = []
        self.logs = []
        self.clients = {}
        self.machine_tokens = {}
        self.owned = {}
        return self

    def start(self, label, args):
        log = (self.root / (label + ".log")).open("wb")
        self.logs.append(log)
        env = dict(
            os.environ,
            PYTHONDONTWRITEBYTECODE="1",
            UV_LINK_MODE="copy",
            SPL_DAEMON_SECRET_BACKEND="file",
            XDG_CONFIG_HOME=str(self.root / "config"),
            XDG_DATA_HOME=str(self.root / "data"),
        )
        command = [sys.executable, *args]
        proc = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
        self.children.append(proc)
        self.owned[proc.pid] = worker_witness(proc, command)
        return proc

    def ready(self, predicate, proc):
        deadline = time.monotonic() + 25
        while not predicate():
            assert proc.poll() is None, "service stopped during startup"
            assert time.monotonic() < deadline, "service startup timeout"
            time.sleep(0.02)
        # macOS Python replaces argv[0] with its canonical framework executable during
        # startup. Freeze the actual full argv once ready, fencing the same birth/exe
        # and every requested argument before accepting that one startup normalization.
        initial = self.owned[proc.pid]
        process = psutil.Process(proc.pid)
        command = process.cmdline()
        # sys.executable starts this same interpreter; on macOS its short-lived launcher
        # execs Python.app. The parent's actual image is the expected completed image.
        expected_executable = psutil.Process().exe()
        assert process_state(initial) == "alive" and process.exe() == expected_executable, (
            "service startup identity changed"
        )
        assert command in (initial["command"], [expected_executable, *initial["command"][1:]]), (
            "service startup arguments changed"
        )
        self.owned[proc.pid] = worker_witness(process, command)

    def local(self, label="author", register=True):
        home = self.root / label
        p = port()
        proc = self.start(
            label, ["-m", "spl.daemon", "serve", "--host", "127.0.0.1", "--port", str(p), "--home", str(home)]
        )

        def endpoint_ready():
            path = home / "daemon-endpoint.json"
            return path.exists() and ("127.0.0.1:" + str(p)) in path.read_text()

        self.ready(endpoint_ready, proc)
        client = SPLClient(daemon_home=home)
        if register:
            client.register_env("default", python=sys.executable)
        self.clients[label] = client
        return client

    def central(self):
        home = self.root / "server"
        subprocess.run(
            [sys.executable, "-m", "daemon_server", "init-db", "--home", str(home)], check=True, capture_output=True
        )
        r = subprocess.run(
            [
                sys.executable,
                "-m",
                "daemon_server",
                "bootstrap-admin",
                "--home",
                str(home),
                "--user",
                "qa-owner",
                "--email",
                "qa@example.invalid",
                "--display-name",
                "QA Owner",
                "--session-minutes",
                "60",
            ],
            capture_output=True,
            text=True,
        )
        assert r.returncode == 0, r.stderr
        self.token = json.loads(r.stdout)["token"]["token"]
        p = port()
        self.server = "http://127.0.0.1:" + str(p)
        proc = self.start(
            "server",
            [
                "-m",
                "daemon_server",
                "serve",
                "--development",
                "--host",
                "127.0.0.1",
                "--port",
                str(p),
                "--home",
                str(home),
            ],
        )

        def health():
            try:
                return http(self.server + "/health") is not None
            except urllib.error.URLError:
                return False

        self.ready(health, proc)
        return self

    def connected(self, label):
        self.local(label)
        cred = http(
            self.server + "/daemon-enrollment",
            self.token,
            dict(machine_id=label, display_name=label, server_url=self.server),
            "POST",
        )
        self.machine_tokens[label] = cred["machine_token"]["token"]
        client = SPLClient(
            daemon_home=self.root / label,
            server_url=self.server,
            machine_id=label,
            machine_token=cred["machine_token"]["token"],
            user_token=self.token,
            heartbeat_interval_seconds=2,
        )
        self.clients[label] = client
        return client

    def _capture_owned(self):
        # Detached environment builders/workers can outlive the daemon leader. Capture
        # their complete identity before shutdown, including independent process groups.
        candidates = {}
        for witness in list(self.owned.values()):
            if process_state(witness) == "absent":
                continue
            if not matches_worker(witness):
                raise AssertionError("Owned process identity is unproven; END unknown")
            try:
                process = psutil.Process(witness["pid"])
                candidates.update((child.pid, child) for child in process.children(recursive=True))
            except psutil.NoSuchProcess:
                continue
        for process in psutil.process_iter(["cmdline"]):
            try:
                command = process.info["cmdline"] or []
                if any(arg == str(self.root) or arg.startswith(str(self.root) + os.sep) for arg in command):
                    candidates[process.pid] = process
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied:
                continue  # No evidence that an unrelated PID is ours.
        for process in candidates.values():
            try:
                self.owned[process.pid] = worker_witness(process, process.cmdline())
            except psutil.NoSuchProcess:
                continue

    def _stop_owned(self):
        self._capture_owned()
        # Two snapshots cover workers launched during the first shutdown. Never loop
        # indefinitely or delete a home if a writer still exists after the bounded stop.
        for pass_number in range(2):
            for witness in list(self.owned.values()):
                state = process_state(witness)
                if state == "absent":
                    continue
                if state != "alive" or not stop_orphan(witness, grace=5):
                    return False
            for proc in self.children:
                if proc.poll() is not None:
                    proc.wait()
            if pass_number == 0:
                self._capture_owned()
        return all(process_state(w) == "absent" and group_empty(w["pgid"]) for w in self.owned.values())

    def _diagnostics(self, primary, errors):
        if os.environ.get("SPL_GOLDEN_EVIDENCE"):
            out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
            out.mkdir(parents=True, exist_ok=True)
            from support import preserve_environment_diagnostics, redact_diagnostics

            credentials = [getattr(self, "token", ""), *self.machine_tokens.values()]
            preserve_environment_diagnostics(self.root, out, credentials)
            logs = {}
            for label in ["server", "worker", "author"]:
                path = self.root / (label + ".log")
                if path.is_file():
                    value = path.read_text(errors="replace")[-131072:]
                    logs[label] = redact_diagnostics(value, credentials)

            def detail(error):
                return redact_diagnostics("".join(traceback.format_exception(error)), credentials)

            record = {
                "schema": "spl.golden.cluster_failure.v1",
                "root": str(self.root),
                "logs": logs,
                "primary_exception": detail(primary) if primary is not None else None,
                "cleanup_errors": [detail(error) for error in errors],
            }
            with gzip.open(out / ("cluster-failure-" + str(time.time_ns()) + ".json.gz"), "wt") as stream:
                json.dump(record, stream)

    def __exit__(self, kind, primary, tb):
        errors = []
        try:
            if not self._stop_owned():
                errors.append(
                    AssertionError("Owned process END is unconfirmed; temporary root retained: " + str(self.root))
                )
        except (AssertionError, OSError, psutil.NoSuchProcess, psutil.AccessDenied) as error:
            errors.append(error)
        for log in self.logs:
            try:
                log.close()
            except OSError as error:
                errors.append(error)
        if primary is not None or errors:
            try:
                self._diagnostics(primary, errors)
            except (OSError, ValueError) as error:
                errors.append(error)
        if not errors:
            try:
                self.temp.cleanup()
            except OSError as error:
                errors.append(error)
                try:
                    self._diagnostics(primary, errors)
                except (OSError, ValueError) as diagnostic_error:
                    errors.append(diagnostic_error)
        if errors:
            from support import redact_diagnostics

            summary = redact_diagnostics(
                "; ".join(type(error).__name__ + ": " + str(error) for error in errors),
                [getattr(self, "token", ""), *self.machine_tokens.values()],
            )
            if primary is not None:
                primary.add_note("Cluster cleanup: " + summary)
            else:
                raise AssertionError("Cluster cleanup / END: " + summary) from errors[0]
        return False
