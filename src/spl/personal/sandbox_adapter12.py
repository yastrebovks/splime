"""Concrete owned Docker Engine v1.47 wire adapter. Never ambient Docker/CLI/pull.

Configuration is a request policy, not proof of isolation or kernel enforcement.
Only a separately qualified server binding may authorize production use.
"""

from __future__ import annotations
import http.client
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import time
from importlib.resources import files
from jsonschema import Draft202012Validator
from .validation import canonical, loads, digest
from .solutions12 import closed
from .errors import PersonalError, ErrorCode

SCHEMA = json.loads(files("spl.personal").joinpath("attempts12-v1.json").read_text())
FAMILY = "docker-engine-v1.47"


class BackendError(Exception):
    def __init__(self, code, *, unknown=False, partial=None, cleanup_errors=()):
        self.code, self.unknown, self.partial = code, unknown, partial
        self.cleanup_errors = tuple(cleanup_errors)
        super().__init__(code)


def checked_profile(value):
    try:
        Draft202012Validator({"$ref": "#/$defs/profile", "$defs": SCHEMA["$defs"]}).validate(value)
    except Exception:
        raise PersonalError(ErrorCode.INVALID_SCHEMA) from None
    local = value.get("local_image")
    if local is not None and any(
        local[k] != value[v]
        for k, v in [
            ("image_id", "image"),
            ("daemon_id", "daemon_id"),
            ("generation", "generation"),
            ("preparation_digest", "preparation_digest"),
        ]
    ):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    names = [v.split("=", 1)[0] for v in value["image_environment"]]
    limits = value["daemon_ulimits"]
    if (
        len(names) != len(set(names))
        or len({i["Name"] for i in limits}) != len(limits)
        or any(i["Soft"] > i["Hard"] for i in limits)
    ):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    return loads(canonical(value), max_bytes=16384)


def _nullable(value, kind):
    if value is None:
        return kind()
    if type(value) is not kind:
        raise BackendError("producer_field_type")
    if kind is list and any(type(i) is not str for i in value):
        raise BackendError("producer_field_type")
    if kind is dict and any(type(k) is not str or type(v) is not str for k, v in value.items()):
        raise BackendError("producer_field_type")
    return value


# Pinned Moby 27.5.1/Linux defaults; empty variants are not arbitrary additions.
MASKED_PATHS = [
    "/proc/asound",
    "/proc/acpi",
    "/proc/interrupts",
    "/proc/kcore",
    "/proc/keys",
    "/proc/latency_stats",
    "/proc/timer_list",
    "/proc/timer_stats",
    "/proc/sched_debug",
    "/proc/scsi",
    "/sys/firmware",
    "/sys/devices/virtual/powercap",
]
READONLY_PATHS = ["/proc/bus", "/proc/fs", "/proc/irq", "/proc/sys", "/proc/sysrq-trigger"]


class _DeadlineSocket(socket.socket):
    """HTTP buffered readers ultimately call recv_into, even for headers.

    Resetting a per-read timeout in the outer HTTP loop cannot bound a header
    line/body with continuing progress. Each underlying syscall uses the same
    absolute deadline; no worker survives a timed-out caller.
    """

    def __init__(self, deadline):
        super().__init__(socket.AF_UNIX, socket.SOCK_STREAM)
        self.deadline = deadline

    def budget(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("absolute HTTP action deadline")
        self.settimeout(min(2, remaining))

    def connect(self, address):
        self.budget()
        return super().connect(address)

    def recv_into(self, *a, **k):
        self.budget()
        return super().recv_into(*a, **k)

    def recv(self, *a, **k):
        self.budget()
        return super().recv(*a, **k)

    def sendall(self, data, flags=0):
        view = memoryview(data)
        while view:
            self.budget()
            sent = super().send(view, flags)
            if not sent:
                raise ConnectionError("HTTP socket send ended")
            view = view[sent:]


class OwnedUnixTransport:
    """No endpoint from API/env/context. Bounded response; no redirect/retry."""

    def __init__(self, prefix: Path, *, deadline=None):
        if not prefix.is_absolute():
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        self.prefix = prefix
        self.endpoint = prefix / "docker.sock"
        self.deadline = deadline

    def request(self, method, path, body, limit):
        if (
            method not in {"GET", "POST", "DELETE"}
            or not path.startswith("/v1.47/")
            or type(body) is not bytes
            or len(body) > 69632
            or type(limit) is not int
            or not 1 <= limit <= 131072
        ):
            raise BackendError("invalid_transport_request")
        connection = None
        response = None
        raw = bytearray()
        error = None
        stage = "endpoint_check"

        def check():
            if self.deadline is not None and time.monotonic() >= self.deadline:
                raise TimeoutError("absolute HTTP action deadline")

        try:
            check()
            current = Path(self.endpoint.anchor)
            for part in self.endpoint.parts[1:]:
                if part in {".", ".."}:
                    raise BackendError("endpoint_scope")
                current /= part
                info = current.lstat()
                if stat.S_ISLNK(info.st_mode):
                    raise BackendError("endpoint_symlink")
                if current == self.prefix and (info.st_uid != os.getuid() or info.st_mode & 0o077):
                    raise BackendError("endpoint_ownership")
            before = self.endpoint.lstat()
            if not stat.S_ISSOCK(before.st_mode) or before.st_uid != os.getuid() or before.st_mode & 0o077:
                raise BackendError("endpoint_ownership")
            connection = http.client.HTTPConnection("localhost", timeout=2)
            stage = "connect"
            connection.sock = (
                _DeadlineSocket(self.deadline)
                if self.deadline is not None
                else socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            )
            connection.sock.settimeout(2)
            connection.sock.connect(str(self.endpoint))
            check()
            after = self.endpoint.lstat()
            if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
                raise BackendError("endpoint_changed", unknown=method != "GET")
            stage = "request"
            check()
            connection.request(
                method, path, body=body, headers={"Content-Type": "application/json", "Connection": "close"}
            )
            stage = "response_headers"
            check()
            response = connection.getresponse()
            check()
            stage = "response_body"
            # read1 returns observed bytes before the next chunk/read can fail.
            # Keep one bounded accumulator; never lose earlier complete frames.
            while len(raw) <= limit:
                check()
                part = response.read1(min(16384, limit + 1 - len(raw)))
                if not part:
                    if (response.length is not None and response.length > 0) or (
                        response.chunked and response.chunk_left is not None
                    ):
                        raise http.client.IncompleteRead(b"")
                    break
                raw.extend(part)
            check()
            if len(raw) > limit:
                raise BackendError(
                    "backend_output_too_large",
                    unknown=method != "GET",
                    partial=bytes(raw[:limit]) if response.status == 200 else None,
                )
            if 300 <= response.status < 400:
                raise BackendError("backend_redirect_forbidden", unknown=method != "GET")
        except BackendError as exc:
            error = exc
        except (OSError, http.client.HTTPException) as exc:
            partial = getattr(exc, "partial", b"")
            if isinstance(partial, bytes):
                raw.extend(partial[: max(0, limit - len(raw))])
            expired = self.deadline is not None and time.monotonic() >= self.deadline
            error = BackendError(
                "backend_deadline_exceeded" if expired else "backend_transport_unknown",
                unknown=method != "GET",
                partial=bytes(raw[:limit])
                if raw and response is not None and response.status == 200 and method == "GET"
                else None,
            )
            error.diagnostics = (dict(stage=stage, cause=type(exc).__name__, errno=getattr(exc, "errno", None)),)
        finally:
            for resource, code in ((response, "backend_response_close_unknown"), (connection, "backend_close_unknown")):
                if resource is None:
                    continue
                try:
                    resource.close()
                except Exception:
                    if error is None:
                        error = BackendError(
                            code,
                            unknown=method != "GET",
                            partial=bytes(raw[:limit])
                            if raw and response is not None and response.status == 200 and method == "GET"
                            else None,
                        )
                    else:
                        error.cleanup_errors = error.cleanup_errors + (code,)
        if error is not None:
            raise error from None
        return response.status, bytes(raw)


class DockerSandboxAdapter:
    family = FAMILY

    def __init__(self, profile, transport):
        self.profile = checked_profile(profile)
        self.transport = transport

    def _wire(self, method, path, body=None, *, limit=131072, expected=(200,)):
        status, raw = self.transport.request(method, "/v1.47" + path, b"" if body is None else canonical(body), limit)
        if type(status) is not int or not isinstance(raw, bytes):
            raise BackendError("backend_protocol")
        if len(raw) > limit:
            raise BackendError("backend_output_too_large", partial=raw[:limit])
        if status not in expected:
            raise BackendError("backend_http_" + str(status), unknown=method != "GET")
        return raw

    def _json(self, method, path, body=None, **kw):
        return loads(self._wire(method, path, body, **kw), max_bytes=131072)

    def daemon(self):
        info = self._json("GET", "/info")
        if not isinstance(info, dict) or info.get("ID") != self.profile["daemon_id"]:
            raise BackendError("daemon_identity_changed")

    def binding(self, attempt):
        return dict(
            attempt_id=attempt["id"],
            nonce=attempt["nonce"],
            request_digest=attempt["request_digest"],
            manifest_digest=attempt["solution_ref"]["digest"],
            suite_digest=attempt["suite_ref"]["digest"],
            profile_digest=attempt["profile_digest"],
            generation=self.profile["generation"],
        )

    def labels(self, attempt):
        return {"splime.q12." + k: str(v) for k, v in self.binding(attempt).items()}

    def name(self, attempt):
        return "splime-q12-" + attempt["id"]

    def specification(self, attempt, valid_cases):
        p = self.profile
        l = p["limits"]
        b = self.binding(attempt)
        call = dict(
            protocol=2,
            deadline_ms=attempt["limits"]["max_active_ms"],
            binding=b,
            core_refs=attempt["core_refs"],
            cases=[dict(id=c["id"], input=c["input"]) for c in valid_cases],
        )
        if len(canonical(call)) > 65536:
            raise BackendError("batch_input_too_large")
        return dict(
            Image=p["image"],
            User="65532:65532",
            Entrypoint=["python3", "-I", "-B", "-m", "spl.personal.qualification_guest12"],
            Cmd=["--request-json", canonical(call).decode()],
            Env=[],
            WorkingDir="/output",
            Tty=False,
            OpenStdin=False,
            AttachStdout=False,
            AttachStderr=False,
            Labels=self.labels(attempt),
            HostConfig=dict(
                AutoRemove=False,
                Init=True,
                Privileged=False,
                ReadonlyRootfs=True,
                NetworkMode="none",
                IpcMode="none",
                PidMode="",
                CgroupnsMode="private",
                CgroupParent="splime-qualification12.slice",
                CapDrop=["ALL"],
                CapAdd=[],
                SecurityOpt=["no-new-privileges:true", "apparmor=splime-qualification12-v1"],
                Binds=[],
                VolumesFrom=[],
                Devices=[],
                DeviceRequests=[],
                PortBindings={},
                PublishAllPorts=False,
                ExtraHosts=[],
                Mounts=[
                    dict(
                        Type="volume",
                        Source=p["input_volume"],
                        Target="/inputs",
                        ReadOnly=True,
                        VolumeOptions=dict(NoCopy=True),
                    )
                ],
                Tmpfs={k: "rw,noexec,nosuid,nodev,size=" + str(l["tmp_bytes"]) for k in ["/tmp", "/output"]},
                Memory=l["memory_bytes"],
                MemorySwap=l["memory_bytes"],
                CpuPeriod=100000,
                CpuQuota=l["cpu_millicores"] * 100,
                PidsLimit=l["pids"],
                Ulimits=[
                    dict(Name="nofile", Soft=64, Hard=64),
                    dict(Name="fsize", Soft=l["output_bytes"], Hard=l["output_bytes"]),
                ],
                LogConfig=dict(Type="local", Config={"max-size": "128k", "max-file": "1"}),
            ),
        )

    def preflight(self, attempt):
        self.daemon()
        p = self.profile
        info = self._json("GET", "/info")
        if (
            info.get("ServerVersion") != "27.5.1"
            or info.get("OSType") != "linux"
            or info.get("Architecture") not in {"aarch64", "arm64"}
            or any(info.get(k) is not True for k in ("MemoryLimit", "SwapLimit", "CpuCfsQuota", "PidsLimit"))
        ):
            raise BackendError("mandatory_runtime_capability_unavailable")
        image = self._json("GET", "/images/" + p["image"] + "/json")
        local = p.get("local_image")
        if local is None:
            if p["image"] not in (image.get("RepoDigests") or []):
                raise BackendError("image_not_prepared")
        elif image.get("Id") != p["image"]:
            raise BackendError("image_not_prepared")
        config = image.get("Config")
        if not isinstance(config, dict):
            raise BackendError("image_defaults_unknown")
        if local is not None:
            if digest(config) != local["config_digest"]:
                raise BackendError("image_config_digest_changed")
            if config.get("Entrypoint") != ["python3", "-I", "-B", "-m", "spl.personal.qualification_guest12"]:
                raise BackendError("image_entrypoint_changed")
            labels = config.get("Labels") or {}
            if any(
                labels.get(k) != v
                for k, v in {
                    "splime.preparation74": p["preparation_digest"],
                    "splime.generation": local["preparation_generation"],
                    "splime.rootfs_manifest": local["rootfs_manifest_sha256"],
                }.items()
            ):
                raise BackendError("image_provenance_changed")
        if (
            _nullable(config.get("Env"), list) != p["image_environment"]
            or _nullable(config.get("Labels"), dict) != p["image_labels"]
        ):
            raise BackendError("image_defaults_changed")
        if config.get("Volumes") not in (None, {}) or config.get("Healthcheck") not in (None, {}):
            raise BackendError("unsupported_image_implicit_effects")
        volume = self._json("GET", "/volumes/" + p["input_volume"])
        expected = {"splime.q12.manifest": p["manifest_digest"], "splime.q12.preparation": p["preparation_digest"]}
        if (
            volume.get("Name") != p["input_volume"]
            or volume.get("Driver") != "local"
            or volume.get("Options") not in ({}, None)
            or (volume.get("Labels") or {}) != expected
        ):
            raise BackendError("input_volume_not_prepared")
        return dict(binding=self.binding(attempt), profile_digest=digest(p))

    def create(self, attempt, cases, notify):
        spec = self.specification(attempt, cases)
        created = self._json("POST", "/containers/create?name=" + self.name(attempt), spec, expected=(201,))
        cid = created.get("Id")
        self._id(cid)
        # Identity is durable even when warnings/policy refuse the first GO.
        notify("created", dict(container_id=cid, spec_digest=digest(spec), binding=self.binding(attempt)))
        if created.get("Warnings") not in (None, []):
            raise BackendError("mandatory_create_warning")
        view = self.inspect(attempt, cid, require_stopped=True)
        notify("validated", dict(container_id=cid, binding=self.binding(attempt)))
        return cid

    def start(self, attempt, cid, notify):
        self._wire("POST", "/containers/" + cid + "/start", expected=(204,))
        notify("started", dict(container_id=cid, binding=self.binding(attempt)))

    def launch(self, attempt, cases, notify):
        # Pure adapter entry: controller uses split phases and Host/deadline fences.
        self.preflight(attempt)
        cid = self.create(attempt, cases, notify)
        self.start(attempt, cid, notify)
        return cid

    @staticmethod
    def _id(cid):
        if not isinstance(cid, str) or re.fullmatch("[a-f0-9]{64}", cid) is None:
            raise BackendError("container_identity")

    def inspect(self, attempt, cid=None, *, policy=True, require_stopped=False):
        self.daemon()
        if cid:
            self._id(cid)
        raw = self._json("GET", "/containers/" + (cid or self.name(attempt)) + "/json")
        self._id(raw.get("Id"))
        if cid and raw["Id"] != cid or raw.get("Name") != "/" + self.name(attempt):
            raise BackendError("container_identity")
        config = raw.get("Config", {})
        if type(config) is not dict:
            raise BackendError("container_binding_changed")
        labels = _nullable(config.get("Labels"), dict)
        # Ownership is separate from suitability: own policy drift still permits stop.
        if config.get("Image") != self.profile["image"] or {
            k: v for k, v in labels.items() if k.startswith("splime.q12.") or k in self.labels(attempt)
        } != self.labels(attempt):
            raise BackendError("container_binding_changed")
        if policy:
            self._effective(attempt, raw)
        state = raw.get("State", {})
        if (
            type(state.get("Running")) is not bool
            or type(state.get("Pid")) is not int
            or type(state.get("ExitCode")) is not int
        ):
            raise BackendError("container_state_unknown")
        if require_stopped and (
            state["Running"] or state["Pid"] != 0 or state.get("Status") != "created" or state.get("Dead") is not False
        ):
            raise BackendError("container_not_stopped")
        positive = (
            not state["Running"]
            and state["Pid"] == 0
            and state.get("Dead") is False
            and state.get("Status") in {"exited", "created"}
            and (
                state.get("Status") == "created"
                or isinstance(state.get("FinishedAt"), str)
                and state["FinishedAt"] not in {"", "0001-01-01T00:00:00Z"}
            )
        )
        return dict(
            container_id=raw["Id"],
            running=state["Running"],
            exit_code=state["ExitCode"],
            status=state.get("Status"),
            end=dict(
                kind="qualified_docker_pid_namespace_end",
                binding=self.binding(attempt),
                container_id=raw["Id"],
                state=state,
            )
            if positive
            else None,
        )

    def _effective(self, attempt, raw):
        p = self.profile
        config = raw.get("Config", {})
        expected = self.specification(attempt, attempt["valid_cases"])
        for k in (
            "Image",
            "Entrypoint",
            "Cmd",
            "User",
            "WorkingDir",
            "Tty",
            "OpenStdin",
            "AttachStdout",
            "AttachStderr",
        ):
            if type(config.get(k)) is not type(expected[k]) or config.get(k) != expected[k]:
                raise BackendError("container_policy_changed")
        if (
            _nullable(config.get("Env"), list) != p["image_environment"]
            or _nullable(config.get("Labels"), dict) != {**p["image_labels"], **self.labels(attempt)}
            or config.get("Volumes") not in (None, {})
            or config.get("Healthcheck") not in (None, {})
        ):
            raise BackendError("container_policy_changed")
        config_defaults = dict(
            Hostname=raw["Id"][:12],
            Domainname="",
            AttachStdin=False,
            StdinOnce=False,
            ArgsEscaped=False,
            StopSignal="",
            StopTimeout=None,
            Shell=None,
            ExposedPorts=None,
            OnBuild=None,
            NetworkDisabled=False,
            MacAddress="",
        )
        for k, v in config.items():
            if k in expected or k in {"Volumes", "Healthcheck"}:
                continue
            if k not in config_defaults or type(v) is not type(config_defaults[k]) or v != config_defaults[k]:
                raise BackendError("unsupported_effective_config_default")
        actual = raw.get("HostConfig", {})
        wanted = expected["HostConfig"]
        if type(actual) is not dict:
            raise BackendError("container_policy_changed")
        # Engine slices/maps serialize nil as null; only known empty fields normalize.
        for k, v in wanted.items():
            got = actual.get(k)
            if k == "Ulimits":
                limits = p["daemon_ulimits"] + v
                if (
                    not isinstance(got, list)
                    or any(not isinstance(i, dict) or set(i) != {"Name", "Soft", "Hard"} for i in got)
                    or len({i["Name"] for i in got}) != len(got)
                    or any(type(i["Soft"]) is not int or type(i["Hard"]) is not int for i in got)
                    or sorted(got, key=lambda i: i["Name"]) != sorted(limits, key=lambda i: i["Name"])
                ):
                    raise BackendError("container_policy_changed")
            elif v in ([], {}) and got is None:
                continue
            elif type(got) is not type(v) or got != v:
                raise BackendError("container_policy_changed")
        # Reject safety-relevant additions; these known Engine defaults are inert.
        defaults = dict(
            ContainerIDFile="",
            ConsoleSize=[0, 0],
            Links=None,
            Dns=None,
            DnsOptions=None,
            DnsSearch=None,
            VolumeDriver="",
            GroupAdd=None,
            RestartPolicy={"Name": "no", "MaximumRetryCount": 0},
            Runtime="runc",
            Isolation="",
            UTSMode="",
            UsernsMode="",
            OomScoreAdj=0,
            Sysctls=None,
            Annotations=None,
            StorageOpt=None,
            DeviceCgroupRules=None,
            CpuShares=0,
            CpuPercent=0,
            NanoCpus=0,
            CpuRealtimePeriod=0,
            CpuRealtimeRuntime=0,
            CpusetCpus="",
            CpusetMems="",
            MemoryReservation=0,
            MemorySwappiness=None,
            OomKillDisable=None,
            BlkioWeight=0,
            BlkioWeightDevice=None,
            BlkioDeviceReadBps=None,
            BlkioDeviceWriteBps=None,
            BlkioDeviceReadIOps=None,
            BlkioDeviceWriteIOps=None,
            KernelMemory=0,
            KernelMemoryTCP=0,
            ShmSize=67108864,
            Privileged=False,
            MaskedPaths=MASKED_PATHS,
            ReadonlyPaths=READONLY_PATHS,
            Cgroup="",
            CpuCount=0,
            IOMaximumIOps=0,
            IOMaximumBandwidth=0,
        )
        for k, v in actual.items():
            if k in wanted:
                continue
            if k not in defaults or not (
                (type(v) is type(defaults[k]) and v == defaults[k])
                or (type(v) in (list, dict) and not v and defaults[k] is None)
            ):
                raise BackendError("unsupported_effective_host_default")
        mounts = raw.get("Mounts")
        if not isinstance(mounts, list) or len(mounts) != 1:
            raise BackendError("effective_mounts_changed")
        m = mounts[0]
        if (
            set(m) - {"Type", "Name", "Source", "Destination", "Driver", "Mode", "RW", "Propagation"}
            or m.get("Type") != "volume"
            or m.get("Name") != p["input_volume"]
            or m.get("Destination") != "/inputs"
            or m.get("RW") is not False
            or m.get("Driver", "local") != "local"
            or m.get("Mode", "") not in {"", "ro", "z"}
            or m.get("Propagation", "") not in {"", "rprivate"}
        ):
            raise BackendError("effective_mounts_changed")

    def results(self, cid, on_record=None):
        self._id(cid)
        limit = self.profile["limits"]["output_bytes"]
        failure = None
        try:
            raw = self._wire("GET", "/containers/" + cid + "/logs?stdout=1&stderr=0&timestamps=0", limit=limit + 8192)
        except BackendError as exc:
            if exc.partial is None:
                raise
            raw = exc.partial
            failure = exc
        out = bytearray()
        frames = 0
        pending = bytearray()
        records = []
        try:
            while raw:
                frames += 1
                if frames > 256 or len(raw) < 8 or raw[0] != 1 or raw[1:4] != b"\0\0\0":
                    raise BackendError("output_frame_invalid")
                n = struct.unpack(">I", raw[4:8])[0]
                chunk = raw[8 : 8 + n]
                raw = raw[8 + n :]
                if len(out) + len(chunk) > limit:
                    chunk = chunk[: max(0, limit - len(out))]
                out.extend(chunk)
                pending.extend(chunk)
                while b"\n" in pending:
                    line, _, tail = pending.partition(b"\n")
                    pending = bytearray(tail)
                    record = loads(bytes(line), max_bytes=limit)
                    records.append(record)
                    if on_record:
                        on_record(record)
                if len(chunk) != n:
                    raise BackendError("output_too_large_or_truncated")
            if pending:
                raise BackendError("output_record_truncated")
            if not records:
                raise BackendError("output_empty")
        except (BackendError, PersonalError) as exc:
            if failure is None:
                raise
            # Preserve the first observed transport failure and all independent
            # close diagnostics. Strict prefix rejection remains machine-visible.
            failure.diagnostics = tuple(getattr(failure, "diagnostics", ())) + (
                dict(stage="prefix_validation", code=str(exc.code)),
            )
            raise failure from None
        if failure:
            raise failure
        return records

    def cancel(self, attempt, cid, *, before_stop=None):
        view = self.inspect(attempt, cid, policy=False)
        if view["end"]:
            return view
        if before_stop:
            before_stop()
        self._wire("POST", "/containers/" + cid + "/stop?t=1", expected=(204, 304))
        return self.inspect(attempt, cid, policy=False)

    def cleanup(self, attempt, cid):
        view = self.inspect(attempt, cid, policy=False)
        if not view["end"]:
            raise BackendError("descendant_end_unknown", unknown=True)
        self._wire("DELETE", "/containers/" + cid + "?v=0&force=0", expected=(204,))
        return dict(removed=True, container_id=cid, end=view["end"])
