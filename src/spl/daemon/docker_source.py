"""Data-only source extension of DockerNodeRuntime; no host source imports."""

from pathlib import Path
import http.client
import json
import os
import socket
import stat
import subprocess
import time
from urllib.parse import quote


class DockerSourceError(RuntimeError):
    pass


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, endpoint, timeout=3):
        super().__init__("localhost", timeout=timeout)
        self.endpoint = endpoint

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.endpoint)


class Engine:
    def __init__(self, endpoint, identity=None):
        self.endpoint = endpoint
        self.identity = identity

    def call(self, method, path, body=None, *, limit=4 << 20, raw=False, missing=False, timeout=3):
        c = UnixConnection(self.endpoint, timeout)
        try:
            data = None if body is None else json.dumps(body, allow_nan=False).encode()
            c.request(method, "/v1.47" + path, body=data, headers={"Content-Type": "application/json"})
            r = c.getresponse()
            data = r.read(limit + 1)
            if len(data) > limit:
                raise DockerSourceError("Docker response exceeded its bounded limit.")
            if r.status == 404 and missing:
                return None
            if r.status >= 300:
                raise DockerSourceError(
                    "Docker refused " + method + " " + path.split("?")[0] + " (HTTP " + str(r.status) + ")."
                )
            return data if raw else json.loads(data) if data else None
        finally:
            c.close()

    def verify(self):
        info = self.call("GET", "/info", limit=1 << 20)
        if self.identity is not None and info.get("ID") != self.identity:
            raise DockerSourceError("Docker engine identity changed. Existing work remains unproven.")
        self.identity = info["ID"]
        return info

    def inspect(self, target):
        return self.call("GET", "/containers/" + quote(target, safe="") + "/json", missing=True)


def pin_engine():
    docker = __import__("shutil").which("docker")
    if not docker:
        raise DockerSourceError("Install Docker Desktop to run generated code.")
    env = {k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "TMPDIR", "USER", "LOGNAME"}}
    r = subprocess.run([docker, "context", "inspect"], env=env, capture_output=True, text=True, timeout=5, check=False)
    if r.returncode:
        raise DockerSourceError("Start Docker Desktop to run generated code.")
    try:
        host = json.loads(r.stdout)[0]["Endpoints"]["docker"]["Host"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise DockerSourceError("Docker Desktop did not provide a local Unix endpoint.") from None
    if not isinstance(host, str) or not host.startswith("unix:///"):
        raise DockerSourceError(
            "Generated code requires a local Unix Docker Desktop endpoint; remote Docker is unavailable."
        )
    endpoint = str(Path(host[7:]).resolve(strict=True))
    info = os.stat(endpoint)
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid not in {0, os.getuid()}:
        raise DockerSourceError("The local Docker socket has an unexpected owner or type.")
    engine = Engine(endpoint)
    engine.verify()
    return engine


def owned(engine, record):
    current = engine.inspect(record.get("cid") or record["name"])
    if current is None:
        return None
    if (
        current.get("Name") != "/" + record["name"]
        or any(current.get("Config", {}).get("Labels", {}).get(k) != v for k, v in record["labels"].items())
        or record.get("cid")
        and current.get("Id") != record["cid"]
    ):
        raise DockerSourceError("Docker container ownership does not match this exact invocation.")
    return current


def streams(data):
    result = {"stdout": bytearray(), "stderr": bytearray()}
    offset = 0
    while offset < len(data):
        if len(data) - offset < 8:
            raise DockerSourceError("Docker log frame was truncated.")
        kind = data[offset]
        size = int.from_bytes(data[offset + 4 : offset + 8], "big")
        offset += 8
        if kind not in {1, 2} or size > len(data) - offset:
            raise DockerSourceError("Docker log framing was invalid.")
        result["stdout" if kind == 1 else "stderr"].extend(data[offset : offset + size])
        offset += size
    return {k: bytes(v) for k, v in result.items()}


def execute_source(job, directory, stopped, snapshot, *, cleanup_continue=None):
    """Called only by the existing independent LocalPython owner-pipe watchdog."""
    from spl.personal.local_python.environment import write_json
    from spl.personal.errors import PersonalError
    from spl.daemon.docker_pool import docker_source_config

    directory = Path(directory)
    private = job["docker"]
    engine = Engine(private["endpoint"], private["engine_id"])
    state = {
        "state": "starting",
        "exit_confirmed": False,
        "memory_bytes": 0,
        "cpu_millicores": 0,
        "processes": 0,
        "logs_truncated": False,
        "events": [{"phase": "docker", "message": "Container limits enforced by Docker"}],
        "sandbox_digest": job["sandbox_digest"],
        "sandbox_weakenings": job["sandbox_weakenings"],
        "sandbox_warnings": job["sandbox_warnings"],
    }
    journal = directory / "docker-ownership.json"
    records = []
    networks = []
    receipt = None
    started = time.monotonic()
    outcome = None
    durable = {
        "engine_id": private["engine_id"],
        "endpoint": private["endpoint"],
        "containers": records,
        "networks": networks,
        "end_confirmed": False,
    }

    def save():
        write_json(journal, durable)

    def check_stop():
        reason = stopped()
        if reason:
            return reason
        if time.monotonic() - started >= job["timeout_seconds"]:
            return "timed_out"
        return None

    def create(role, config, *, network=None):
        import uuid

        token = uuid.uuid4().hex
        record = {
            "name": "spl-source-" + role + "-" + token,
            "labels": {"splime.kind": "source-" + role, "splime.invocation": token, "splime.task": directory.name},
            "cid": None,
            "create_attempted": False,
        }
        config["Labels"] = {**config.get("Labels", {}), **record["labels"]}
        records.append(record)
        save()
        if check_stop():
            raise DockerSourceError("The task was cancelled before Docker create.")
        record["create_attempted"] = True
        save()
        response = engine.call("POST", "/containers/create?name=" + record["name"], config)
        record["cid"] = response["Id"]
        save()
        if network is not None:
            engine.call("POST", "/networks/" + network + "/connect", {"Container": record["cid"]})
        if check_stop():
            raise DockerSourceError("The task was cancelled before Docker start.")
        engine.call("POST", "/containers/" + record["cid"] + "/start")
        record["started"] = True
        save()
        return record

    try:
        engine.verify()
        if (
            engine.call("GET", "/images/" + quote(job["sandbox_profile"]["image"], safe="") + "/json", missing=True)
            is None
        ):
            raise DockerSourceError("Prepare the pinned Python image in Setup before running generated code.")
        p = job["sandbox_profile"]
        public = directory / "public"
        proxy = None
        network = None
        if p["network"]["mode"] == "allowlist":
            import uuid

            name = "spl-source-net-" + uuid.uuid4().hex
            network_record = {
                "name": name,
                "id": None,
                "labels": {"splime.task": directory.name, "splime.kind": "source-network"},
            }
            networks.append(network_record)
            save()
            response = engine.call(
                "POST",
                "/networks/create",
                {
                    "Name": name,
                    "Driver": "bridge",
                    "Internal": True,
                    "EnableIPv6": False,
                    "Labels": network_record["labels"],
                    "Options": {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"},
                },
            )
            network = network_record["id"] = response["Id"]
            save()
            actual = engine.call("GET", "/networks/" + network)
            if (
                actual.get("Internal") is not True
                or actual.get("EnableIPv6") is not False
                or actual.get("Options", {}).get("com.docker.network.bridge.gateway_mode_ipv4") != "isolated"
            ):
                raise DockerSourceError(
                    "Docker did not confirm an isolated internal bridge. No source container started."
                )
            proxy_config = docker_source_config(p, public, role="proxy", proxy_private=directory / "proxy-private")
            proxy = create("proxy", proxy_config, network=network)
            ready_deadline = time.monotonic() + 5
            while True:
                helper = owned(engine, proxy)
                if helper is None or helper["State"].get("Running") is not True:
                    raise DockerSourceError("The isolated HTTP(S) proxy could not start.")
                raw = engine.call(
                    "GET", "/containers/" + proxy["cid"] + "/logs?stdout=1&stderr=0&tail=5", raw=True, limit=4096
                )
                if b"SPLIME_PROXY_READY_V1" in streams(raw)["stdout"]:
                    break
                if check_stop() or time.monotonic() >= ready_deadline:
                    raise DockerSourceError("The isolated HTTP(S) proxy did not confirm readiness within5seconds.")
                time.sleep(0.05)
            current = owned(engine, proxy)
            proxy_ip = current["NetworkSettings"]["Networks"][name]["IPAddress"]
            # Worker has no external route/DNS. Only this job's bounded proxy is reachable.
            config = docker_source_config(p, public, role="worker", network=name, proxy_ip=proxy_ip)
        else:
            config = docker_source_config(p, public, role="worker")
        worker = create("worker", config)
        state["state"] = "running"
        snapshot(state)
        previous = None
        while True:
            engine.verify()
            current = owned(engine, worker)
            if current is None:
                raise DockerSourceError("The exact Docker container disappeared before END could be recorded.")
            current_state = current.get("State", {})
            if current_state.get("Running") is False and current_state.get("Status") in {"exited", "dead"}:
                receipt = current_state
                break
            if proxy:
                helper = owned(engine, proxy)
                if helper is None or helper.get("State", {}).get("Running") is not True:
                    raise DockerSourceError("The isolated HTTP(S) proxy ended before the task.")
            outcome = check_stop()
            if outcome:
                break
            sample = engine.call(
                "GET", "/containers/" + worker["cid"] + "/stats?stream=false&one-shot=true", limit=1 << 20
            )
            used = sample.get("memory_stats", {}).get("usage", 0)
            pids = sample.get("pids_stats", {}).get("current", 0)
            if proxy:
                extra = engine.call(
                    "GET", "/containers/" + proxy["cid"] + "/stats?stream=false&one-shot=true", limit=1 << 20
                )
                used += extra.get("memory_stats", {}).get("usage", 0)
                pids += extra.get("pids_stats", {}).get("current", 0)
            import psutil

            own = psutil.Process()
            used += own.memory_info().rss
            pids += 1
            state["memory_bytes"] = max(state["memory_bytes"], used)
            state["processes"] = max(state["processes"], pids)
            cpu = sample.get("cpu_stats", {}).get("cpu_usage", {}).get("total_usage", 0)
            now = time.monotonic()
            if previous and now > previous[0]:
                state["cpu_millicores"] = max(
                    state["cpu_millicores"], int(max(0, cpu - previous[1]) / (now - previous[0]) / 1e6)
                )
            previous = (now, cpu)
            snapshot(state)
            time.sleep(0.05)
    except (DockerSourceError, OSError, ValueError, KeyError, http.client.HTTPException) as exc:
        state["error"] = {"type": "DockerExecutionError", "message": str(exc)[:1024], "frames": [], "traceback": ""}
        outcome = check_stop() or "failed"
    finally:
        proven = True
        facts = []
        if not any(r["create_attempted"] for r in records) and not networks:
            durable.update(end_confirmed=True, end_facts=[], no_dispatch=True, recorded_at=time.time())
            save()
        try:
            engine.verify()
            for record in reversed(records):
                if not record["create_attempted"] and not record.get("cid"):
                    continue
                current = owned(engine, record)
                if current is None:
                    proven = False
                    continue
                if current["State"].get("Running"):
                    engine.call("POST", "/containers/" + current["Id"] + "/kill")
                    current = owned(engine, record)
                    deadline = time.monotonic() + 2
                    while current and current["State"].get("Running") and time.monotonic() < deadline:
                        time.sleep(0.05)
                        current = owned(engine, record)
                if (
                    current is None
                    or current["State"].get("Running") is not False
                    or current["State"].get("Status") not in {"exited", "dead", "created"}
                ):
                    proven = False
                    continue
                facts.append(
                    {
                        "cid": current["Id"],
                        "name": record["name"],
                        "labels": record["labels"],
                        "state": current["State"],
                    }
                )
                if record.get("started") and record["name"].startswith("spl-source-worker-"):
                    receipt = current["State"]
                    try:
                        raw = engine.call(
                            "GET", "/containers/" + current["Id"] + "/logs?stdout=1&stderr=1&tail=all", raw=True
                        )
                        logs = streams(raw)
                        marker = b"\x1eSPLIME_RESULT_V1 "
                        frames = []
                        output = []
                        for line in logs["stdout"].splitlines():
                            if line.startswith(marker):
                                frames.append(line[len(marker) :])
                            else:
                                output.append(line)
                        for name, data in [("stdout", b"\n".join(output)), ("stderr", logs["stderr"])]:
                            (directory / (name + ".log")).write_bytes(data[:65536])
                            state["logs_truncated"] |= len(data) > 65536
                        if frames:
                            frame = frames[-1]
                            if len(frame) > 262144:
                                raise DockerSourceError("Container result exceeded256KiB.")
                            from spl.model_client import private_json

                            result_path = directory / "docker-result.json"
                            result_path.write_bytes(frame)
                            value = private_json(result_path, limit=262144)
                            if (
                                type(value) is not dict
                                or set(value) != {"state", "result", "error"}
                                or value["state"] not in ("succeeded", "failed")
                            ):
                                raise DockerSourceError("Invalid container result.")
                            if outcome is None:
                                state.update(value)
                    except (DockerSourceError, OSError, ValueError, KeyError, RecursionError, PersonalError):
                        state.update(
                            state="failed",
                            error={
                                "type": "InvalidResult",
                                "message": "Docker ended without a valid bounded JSON result.",
                                "frames": [],
                                "traceback": "",
                            },
                        )
            durable.update(end_confirmed=proven, end_facts=facts, recorded_at=time.time())
            save()
            # Positive exact END is made durable before removal. A404 never creates END.
            if proven:
                for fact in facts:
                    engine.call("DELETE", "/containers/" + fact["cid"] + "?v=true")
                for net in networks:
                    if net["id"]:
                        engine.call("DELETE", "/networks/" + net["id"])
                for path in (directory / "proxy-private").glob("*"):
                    if path.is_file():
                        path.unlink()
        except (DockerSourceError, OSError, ValueError, KeyError, http.client.HTTPException) as exc:
            # Retain an already durable positive END even if post-END cleanup fails.
            proven = durable.get("end_confirmed", False)
            state["cleanup_error"] = "Docker cleanup needs review: " + str(exc)[:300]
        state["exit_confirmed"] = proven
        if not proven:
            state["state"] = "unknown"
            state["error"] = {
                "type": "DockerOutcomeUnknown",
                "message": "Exact Docker END is not proven. Resources remain reserved; execution is never replayed.",
                "frames": [],
                "traceback": "",
            }
        elif outcome:
            state["state"] = outcome
        elif receipt and receipt.get("OOMKilled") is True:
            state.update(
                state="failed",
                error={
                    "type": "ContainerOutOfMemory",
                    "message": "The container exceeded its Docker memory limit.",
                    "frames": [],
                    "traceback": "",
                },
            )
        elif receipt and receipt.get("ExitCode") != 0 and state.get("state") != "failed":
            state.update(
                state="failed",
                error={
                    "type": "ContainerExited",
                    "message": "Container exited with code " + str(receipt.get("ExitCode")) + ".",
                    "exit_code": receipt.get("ExitCode"),
                    "frames": [],
                    "traceback": "",
                },
            )
        elif state["state"] not in {"succeeded", "failed"}:
            state.update(
                state="failed",
                error={
                    "type": "InvalidResult",
                    "message": "The container ended without a bounded JSON result.",
                    "frames": [],
                    "traceback": "",
                },
            )
        state["duration_seconds"] = time.monotonic() - started
        snapshot(state)
        # The existing watchdog must not abandon possibly-live containers when
        # the daemon is temporarily unreachable. Retry CLEANUP only, by exact
        # identities; never create/start/replay. Unknown retains the task hold.
        while not proven and (cleanup_continue is None or cleanup_continue()):
            time.sleep(0.5)
            proven = recover_source(directory)
            if proven:
                state.update(
                    exit_confirmed=True,
                    state=outcome if outcome in {"cancelled", "interrupted", "timed_out"} else "failed",
                )
                state["duration_seconds"] = time.monotonic() - started
                state["recovery"] = {"action": "Late exact Docker END confirmed. No code was replayed."}
                snapshot(state)
    return state


def recover_source(directory):
    """Cleanup only. Never create/start/attach code after a controller restart."""
    from spl.personal.local_python.environment import write_json

    directory = Path(directory)
    path = directory / "docker-ownership.json"
    if not path.is_file():
        return False
    saved = json.loads(path.read_text())
    engine = Engine(saved["endpoint"], saved["engine_id"])
    facts = []
    try:
        engine.verify()
        if saved.get("end_confirmed"):
            return True
        for record in saved["containers"]:
            if not record["create_attempted"] and not record.get("cid"):
                continue
            current = owned(engine, record)
            if current is None:
                return False
            if current["State"].get("Running"):
                engine.call("POST", "/containers/" + current["Id"] + "/kill")
                deadline = time.monotonic() + 2
                current = owned(engine, record)
                while current and current["State"].get("Running") and time.monotonic() < deadline:
                    time.sleep(0.05)
                    current = owned(engine, record)
            if (
                current is None
                or current["State"].get("Running") is not False
                or current["State"].get("Status") not in {"exited", "dead", "created"}
            ):
                return False
            facts.append(
                {"cid": current["Id"], "name": record["name"], "labels": record["labels"], "state": current["State"]}
            )
        saved.update(end_confirmed=True, end_facts=facts, recorded_at=time.time(), recovery="cleanup_only_no_replay")
        write_json(path, saved)
        for fact in facts:
            engine.call("DELETE", "/containers/" + fact["cid"] + "?v=true")
        for net in saved["networks"]:
            if net["id"]:
                engine.call("DELETE", "/networks/" + net["id"])
        for key in (directory / "proxy-private").glob("*"):
            if key.is_file():
                key.unlink()
        return True
    except (DockerSourceError, OSError, ValueError, KeyError, http.client.HTTPException):
        return saved.get("end_confirmed", False)
