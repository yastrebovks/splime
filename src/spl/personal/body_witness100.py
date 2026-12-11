"""Closed, read-only live-root body observation. Never GO, END or execution.

Standalone preparation input as well as SDK parser. No caller supplied path,
command, PID or source bytes. Only the original container's fixed solve marker
is readable. Kernel visibility is qualified by the first actual DIRECT gate;
software fixtures do not establish that visibility.
"""

import errno
import json
import os
import re
import select
import stat
import time
import sys
from pathlib import Path

KIND = "SOLUTION_LIVE_BODY100"
STATES = frozenset(
    {
        "LIVE_BODY",
        "NOT_YET_PUBLISHED",
        "INVALID_DATA",
        "IDENTITY_MISMATCH",
        "READ_UNAVAILABLE",
        "ATTEMPT_ENDED",
        "DEADLINE_EXCEEDED",
    }
)
MAX_BYTES = 2048
MAX_BUDGET_MS = 1500


class Refused(Exception):
    def __init__(self, state, stage, code):
        self.state, self.stage, self.code = state, stage, code
        super().__init__(code)


def require(ok, state, stage, code):
    if not ok:
        raise Refused(state, stage, code)


def within(deadline, stage):
    require(time.monotonic() < deadline, "DEADLINE_EXCEEDED", stage, "absolute_deadline")


def loads(raw, cap):
    require(type(raw) is bytes and 0 < len(raw) <= cap, "INVALID_DATA", "parse", "size")

    def pairs(rows):
        out = {}
        for k, v in rows:
            require(k not in out, "INVALID_DATA", "parse", "duplicate_key")
            out[k] = v
        return out

    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError, RecursionError):
        raise Refused("INVALID_DATA", "parse", "json") from None


def expectation(value):
    require(
        type(value) is dict and set(value) == {"task_id", "attempt_digest", "case_id", "source_sha256", "n", "nonce"},
        "INVALID_DATA",
        "expectation",
        "closed_fields",
    )
    for k in ("task_id", "case_id", "nonce"):
        require(
            type(value[k]) is str
            and re.fullmatch("[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}", value[k]),
            "INVALID_DATA",
            "expectation",
            k,
        )
    for k in ("attempt_digest", "source_sha256"):
        require(type(value[k]) is str and re.fullmatch("[a-f0-9]{64}", value[k]), "INVALID_DATA", "expectation", k)
    require(type(value["n"]) is int and value["n"] in (7, -3, -5), "INVALID_DATA", "expectation", "n")
    return dict(value)


def identity(st):
    return [st.st_dev, st.st_ino, st.st_uid, st.st_gid, st.st_nlink, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def directory(st):
    return [st.st_dev, st.st_ino, st.st_uid, st.st_gid]


def read_fd(fd, cap, deadline, stage):
    within(deadline, stage)
    value = os.read(fd, cap + 1)
    within(deadline, stage)
    require(len(value) <= cap, "INVALID_DATA", stage, "size")
    return value


def proc(pid, deadline):
    """One exact owned PID only; all proc records are bounded."""
    within(deadline, "process_identity")
    root = Path("/proc") / str(pid)

    def read(name, cap):
        fd = os.open(root / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            return read_fd(fd, cap, deadline, "proc_" + name)
        finally:
            os.close(fd)

    fields = read("stat", 4096).decode().rsplit(")", 1)[1].split()
    status = dict(x.split(":", 1) for x in read("status", 8192).decode().splitlines() if ":" in x)
    out = dict(
        pid=pid,
        start_ticks=fields[19],
        parent_pid=int(fields[1]),
        namespace_pid=int(status["NSpid"].split()[-1]),
        uid=status["Uid"].split(),
        gid=status["Gid"].split(),
        cgroup=read("cgroup", 4096).decode().strip(),
        pid_namespace=os.stat(root / "ns/pid").st_ino,
        mount_namespace=os.stat(root / "ns/mnt").st_ino,
        argv=read("cmdline", 8192).decode().rstrip("\0").split("\0"),
    )
    within(deadline, "process_identity")
    return out


def registered(cfg, current, raw, ex):
    # The exact Engine inspect/registration, never the caller's source assertion,
    # selects the readonly source volume and original single case invocation.
    try:
        from solution_registration85 import require_container
    except ImportError:
        from .solution_registration85 import require_container
    try:
        r = require_container(cfg, current["binding"], raw)
    except (ValueError, KeyError, AssertionError, TypeError):
        raise Refused("IDENTITY_MISMATCH", "registration", "exact_registration") from None
    require(r["source_sha256"] == ex["source_sha256"], "IDENTITY_MISMATCH", "registration", "source")
    c = raw["Config"]
    require(
        c["WorkingDir"] == "/output"
        and c["Entrypoint"] == ["/opt/python/bin/python3.13", "-I", "-B", "-m", "spl.personal.solution_guest85"],
        "IDENTITY_MISMATCH",
        "invocation",
        "guest_cwd",
    )
    cmd = c["Cmd"]
    require(
        type(cmd) is list and len(cmd) == 2 and cmd[0] == "--request-json" and type(cmd[1]) is str,
        "IDENTITY_MISMATCH",
        "invocation",
        "command",
    )
    request = loads(cmd[1].encode(), 65536)
    require(
        type(request) is dict
        and set(request) == {"protocol", "binding", "core_refs", "cases", "deadline_ms"}
        and type(request["protocol"]) is int
        and request["protocol"] == 2
        and type(request["deadline_ms"]) is int
        and 1 <= request["deadline_ms"] <= 30000,
        "IDENTITY_MISMATCH",
        "invocation",
        "protocol",
    )
    require(
        request["binding"] == current["binding"]
        and request["core_refs"] == [r["core_ref"]]
        and request["cases"] == [dict(id=ex["case_id"], input=dict(n=ex["n"]))],
        "IDENTITY_MISMATCH",
        "invocation",
        "original_case",
    )
    return r


def marker(raw, ex, start, now):
    m = loads(raw, MAX_BYTES)
    require(
        type(m) is dict and set(m) == {"kind", "n", "nonce", "pid", "entered_mono_ns"},
        "INVALID_DATA",
        "marker",
        "closed_fields",
    )
    require(
        m["kind"] == "SPLIME_CORE_BODY96" and type(m["n"]) is int and m["n"] == ex["n"] and m["nonce"] == ex["nonce"],
        "IDENTITY_MISMATCH",
        "marker",
        "kind_n_nonce",
    )
    require(
        type(m["pid"]) is int
        and 1 < m["pid"] < 2**31
        and type(m["entered_mono_ns"]) is int
        and int(start * 1e9) <= m["entered_mono_ns"] <= int(now * 1e9),
        "INVALID_DATA",
        "marker",
        "pid_time",
    )
    return m


def worker_argv(version, case):
    base = "/output/" + case
    return [
        "/opt/python/bin/python3.13",
        "-I",
        "-B",
        "-m",
        "spl.daemon.worker",
        "--object-yaml",
        "/inputs/" + version + ".yaml",
        "--entrypoint",
        "solve",
        "--input",
        base + "/input.json",
        "--result",
        base + "/result.json",
        "--artifacts-dir",
        base + "/artifacts",
        "--env-spec",
        base + "/env.json",
        "--remote-signatures",
        base + "/remote.json",
        "--daemon-url",
        "http://127.0.0.1:0",
    ]


def process_value(p):
    keys = {
        "pid",
        "start_ticks",
        "parent_pid",
        "namespace_pid",
        "uid",
        "gid",
        "cgroup",
        "pid_namespace",
        "mount_namespace",
        "argv",
    }
    require(type(p) is dict and set(p) == keys, "INVALID_DATA", "receipt", "process_fields")
    for k in ("pid", "parent_pid", "namespace_pid", "pid_namespace", "mount_namespace"):
        require(type(p[k]) is int and p[k] > 0, "INVALID_DATA", "receipt", "process_integer")
    require(all(p[k] < 2**31 for k in ("pid", "parent_pid", "namespace_pid")), "INVALID_DATA", "receipt", "pid_domain")
    require(
        p["pid"] > 1
        and type(p["start_ticks"]) is str
        and p["start_ticks"].isdecimal()
        and int(p["start_ticks"]) > 0
        and type(p["cgroup"]) is str
        and type(p["argv"]) is list
        and 0 < len(p["argv"]) <= 40
        and all(type(a) is str and len(a) <= 8192 for a in p["argv"]),
        "INVALID_DATA",
        "receipt",
        "process_types",
    )
    require(p["uid"] == ["65532"] * 4 and p["gid"] == ["65532"] * 4, "IDENTITY_MISMATCH", "receipt", "process_owner")
    return p


def observe(cfg, current, raw, ex, deadline):
    """No state write, Engine mutation, GO or END. Raises bounded Refused."""
    ex = expectation(ex)
    within(deadline, "before_read")
    fds = []
    stage = "current"
    try:
        require(
            current
            and current.get("start_count") == 1
            and current.get("go_returned") is True
            and not current.get("launch_closed")
            and not current.get("end_proof")
            and not current.get("first_go_error")
            and time.monotonic() < current.get("deadline_mono", 0),
            "ATTEMPT_ENDED",
            stage,
            "not_original_live_GO",
        )
        require(raw["Id"] == current["container_id"], "IDENTITY_MISMATCH", stage, "container_id")
        require(
            raw["State"].get("Running") is True
            and raw["State"].get("Status") == "running"
            and raw["State"].get("Dead") is False
            and type(raw["State"].get("Pid")) is int
            and raw["State"]["Pid"] > 1,
            "ATTEMPT_ENDED",
            stage,
            "not_running",
        )
        r = registered(cfg, current, raw, ex)
        init = raw["State"]["Pid"]
        stage = "init_identity"
        before = proc(init, deadline)
        prefix = "0::" + cfg["cgroup"].removeprefix("/sys/fs/cgroup") + "/"
        require(before["cgroup"].startswith(prefix), "IDENTITY_MISMATCH", stage, "owned_cgroup")
        initfd = os.pidfd_open(init)
        fds.append(initfd)
        poll = select.poll()
        poll.register(initfd, select.POLLIN)
        stage = "live_root"
        root = os.open("/proc/" + str(init) + "/root", os.O_RDONLY | os.O_DIRECTORY)
        fds.append(root)
        root_id = directory(os.fstat(root))
        out = os.open("output", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
        fds.append(out)
        out_id = directory(os.fstat(out))
        require(out_id[2:] == [65532, 65532], "IDENTITY_MISMATCH", stage, "output_owner")
        stage = "fixed_marker"
        missing = False
        m = None
        file_id = None
        try:
            fd = os.open(
                "splime-body96-" + str(ex["n"]) + ".json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=out
            )
        except FileNotFoundError:
            missing = True
        else:
            fds.append(fd)
            st = os.fstat(fd)
            file_id = identity(st)
            require(
                stat.S_ISREG(st.st_mode)
                and st.st_uid == 65532
                and st.st_gid == 65532
                and st.st_nlink == 1
                and 0 < st.st_size <= MAX_BYTES,
                "INVALID_DATA",
                stage,
                "unsafe_file",
            )
            data = read_fd(fd, MAX_BYTES, deadline, "marker_read")
            require(len(data) == st.st_size, "READ_UNAVAILABLE", "marker_read", "short_read")
            m = marker(data, ex, current["start_intent_mono"], time.monotonic())
            require(identity(os.fstat(fd)) == file_id, "IDENTITY_MISMATCH", stage, "file_changed")
        stage = "owned_processes"
        group = Path("/sys/fs/cgroup" + before["cgroup"][3:])
        gfd = os.open(group, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        fds.append(gfd)
        child_cgroup_identity = directory(os.fstat(gfd))[:2]
        pf = os.open("cgroup.procs", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=gfd)
        fds.append(pf)
        members = read_fd(pf, 1024, deadline, stage).decode().splitlines()
        require(
            0 < len(members) <= 16 and all(p.isdecimal() and int(p) > 1 for p in members),
            "IDENTITY_MISMATCH",
            stage,
            "pid_bound",
        )
        # Do not scan ambient processes; namespace PID only maps within owned cgroup.
        rows = {int(p): proc(int(p), deadline) for p in members}
        worker = None
        if m is not None:
            matches = [p for p in rows.values() if p["namespace_pid"] == m["pid"]]
            require(len(matches) == 1, "IDENTITY_MISMATCH", "worker", "namespace_pid")
            worker = matches[0]
            require(
                worker["uid"] == ["65532"] * 4
                and worker["gid"] == ["65532"] * 4
                and all(worker[k] == before[k] for k in ("cgroup", "pid_namespace", "mount_namespace")),
                "IDENTITY_MISMATCH",
                "worker",
                "uid_gid_namespace",
            )
            require(
                worker["argv"] == worker_argv(r["core_ref"]["version_id"], ex["case_id"]),
                "IDENTITY_MISMATCH",
                "worker",
                "source_case_argv",
            )
            guest = rows.get(worker["parent_pid"])
            require(
                guest is not None
                and guest["parent_pid"] == init
                and guest["argv"] == raw["Config"]["Entrypoint"] + raw["Config"]["Cmd"]
                and guest["uid"] == ["65532"] * 4
                and guest["gid"] == ["65532"] * 4
                and all(guest[k] == before[k] for k in ("cgroup", "pid_namespace", "mount_namespace")),
                "IDENTITY_MISMATCH",
                "guest",
                "original_guest_parent",
            )
            workerfd = os.pidfd_open(worker["pid"])
            fds.append(workerfd)
            poll.register(workerfd, select.POLLIN)
            require(
                directory(os.stat("/proc/" + str(worker["pid"]) + "/cwd")) == out_id,
                "IDENTITY_MISMATCH",
                "worker",
                "cwd",
            )
        stage = "identity_after"
        require(
            proc(init, deadline) == before and not poll.poll(0), "IDENTITY_MISMATCH", stage, "init_changed_or_ended"
        )
        if worker is not None:
            require(
                proc(worker["pid"], deadline) == worker
                and proc(guest["pid"], deadline) == guest
                and directory(os.stat("/proc/" + str(worker["pid"]) + "/cwd")) == out_id,
                "IDENTITY_MISMATCH",
                stage,
                "worker_guest_cwd_changed",
            )
        require(
            directory(os.stat("/proc/" + str(init) + "/root")) == root_id
            and directory(os.stat("output", dir_fd=root, follow_symlinks=False)) == out_id,
            "IDENTITY_MISMATCH",
            stage,
            "root_output_changed",
        )
        if file_id is not None:
            require(
                identity(os.fstat(fd)) == file_id
                and identity(os.stat("splime-body96-" + str(ex["n"]) + ".json", dir_fd=out, follow_symlinks=False))
                == file_id,
                "IDENTITY_MISMATCH",
                stage,
                "marker_replaced",
            )
        require(
            directory(os.fstat(gfd))[:2] == child_cgroup_identity
            and directory(os.stat(group, follow_symlinks=False))[:2] == child_cgroup_identity,
            "IDENTITY_MISMATCH",
            stage,
            "cgroup_replaced",
        )
        require(not poll.poll(0), "IDENTITY_MISMATCH", stage, "ended")
        within(deadline, stage)
        return dict(
            status="NOT_YET_PUBLISHED" if missing else "LIVE_BODY",
            stage="fixed_marker" if missing else "complete",
            code="marker_ENOENT" if missing else "validated",
            marker=m,
            init=before,
            worker=worker,
            guest=guest if m is not None else None,
            core_version_id=r["core_ref"]["version_id"],
            boot_id=cfg["boot_id"],
            watchdog_source=cfg["source_sha256"],
            output_identity=out_id,
            marker_identity=file_id,
            source_sha256=r["source_sha256"],
            registration_digest=r["digest"],
            cgroup_identity=cfg["cgroup_identity"],
            child_cgroup_identity=child_cgroup_identity,
            observed_mono=time.monotonic(),
            start_intent_mono=current["start_intent_mono"],
        )
    except Refused:
        raise
    except (KeyError, ValueError, TypeError, AssertionError, UnicodeError):
        raise Refused("IDENTITY_MISMATCH", stage, "structure_or_identity") from None
    except OSError as exc:
        state = "IDENTITY_MISMATCH" if exc.errno in (errno.ENOENT, errno.ESRCH, errno.ELOOP) else "READ_UNAVAILABLE"
        raise Refused(state, stage, "os_errno_" + str(exc.errno)) from None
    finally:
        primary = sys.exception()
        errors = []
        for fd0 in reversed(fds):
            try:
                os.close(fd0)
            except OSError as exc:
                errors.append(exc.errno)
        if errors:
            if primary is not None:
                primary.cleanup_errors = tuple(errors)
            else:
                raise Refused("READ_UNAVAILABLE", "close", "owned_fd_close")


def validate(value, *, binding, cid, ex, context):
    """Context is canonical prepared runtime; ex comes from original Task record."""
    ex = expectation(ex)
    require(
        type(context) is dict
        and set(context)
        == {
            "registration_digest",
            "core_version_id",
            "cgroup",
            "deadline_ms",
            "boot_id",
            "watchdog_source",
            "cgroup_identity",
        },
        "INVALID_DATA",
        "receipt",
        "context",
    )
    require(
        type(value) is dict and set(value) == {"scope", "ready", "binding", "container_id", "body_witness"},
        "INVALID_DATA",
        "receipt",
        "closed_envelope",
    )
    require(
        value["scope"] == "SOLUTION_RUNTIME85"
        and value["ready"] is False
        and value["binding"] == binding
        and value["container_id"] == cid,
        "IDENTITY_MISMATCH",
        "receipt",
        "binding",
    )
    w = value["body_witness"]
    require(
        type(w) is dict and set(w) == {"kind", "expectation", "status", "stage", "code", "proof", "body_entry_only"},
        "INVALID_DATA",
        "receipt",
        "closed_witness",
    )
    require(
        w["kind"] == KIND
        and w["expectation"] == ex
        and w["body_entry_only"] is True
        and w["status"] in STATES
        and type(w["stage"]) is str
        and len(w["stage"]) <= 80
        and type(w["code"]) is str
        and len(w["code"]) <= 100,
        "INVALID_DATA",
        "receipt",
        "witness",
    )
    if w["status"] == "LIVE_BODY":
        p = w["proof"]
        keys = {
            "status",
            "stage",
            "code",
            "marker",
            "init",
            "worker",
            "guest",
            "output_identity",
            "marker_identity",
            "source_sha256",
            "registration_digest",
            "observed_mono",
            "start_intent_mono",
            "core_version_id",
            "boot_id",
            "watchdog_source",
            "cgroup_identity",
            "child_cgroup_identity",
        }
        require(
            type(p) is dict
            and set(p) == keys
            and p["status"] == "LIVE_BODY"
            and p["stage"] == w["stage"] == "complete"
            and p["code"] == w["code"] == "validated"
            and p["source_sha256"] == ex["source_sha256"]
            and all(
                p[k] == context[k]
                for k in ("registration_digest", "core_version_id", "boot_id", "watchdog_source", "cgroup_identity")
            ),
            "IDENTITY_MISMATCH",
            "receipt",
            "source_registration",
        )
        require(
            all(type(p[k]) in (int, float) and 0 < p[k] < float("inf") for k in ("start_intent_mono", "observed_mono"))
            and 0 <= p["observed_mono"] - p["start_intent_mono"] <= 25,
            "INVALID_DATA",
            "receipt",
            "phase_time",
        )
        marker(json.dumps(p["marker"], allow_nan=False).encode(), ex, p["start_intent_mono"], p["observed_mono"])
        worker = process_value(p["worker"])
        init = process_value(p["init"])
        guest = process_value(p["guest"])
        require(
            len({worker["pid"], init["pid"], guest["pid"]}) == 3
            and worker["parent_pid"] == guest["pid"]
            and guest["parent_pid"] == init["pid"]
            and worker["namespace_pid"] == p["marker"]["pid"]
            and init["namespace_pid"] == 1
            and init["cgroup"].startswith("0::" + context["cgroup"].removeprefix("/sys/fs/cgroup") + "/")
            and all(worker[k] == init[k] == guest[k] for k in ("cgroup", "pid_namespace", "mount_namespace")),
            "IDENTITY_MISMATCH",
            "receipt",
            "process_identity",
        )
        request = dict(
            protocol=2,
            binding=binding,
            core_refs=[dict(version_id=context["core_version_id"])],
            cases=[dict(id=ex["case_id"], input=dict(n=ex["n"]))],
            deadline_ms=context["deadline_ms"],
        )
        a = guest["argv"]
        require(
            len(a) == 7
            and a[:6]
            == ["/opt/python/bin/python3.13", "-I", "-B", "-m", "spl.personal.solution_guest85", "--request-json"],
            "IDENTITY_MISMATCH",
            "receipt",
            "guest_argv",
        )
        req = loads(a[6].encode(), 65536)
        # core_ref includes name/version metadata; version id is the actual YAML pin.
        require(
            type(req) is dict
            and set(req) == set(request)
            and all(req[k] == request[k] for k in request if k != "core_refs")
            and type(req["core_refs"]) is list
            and len(req["core_refs"]) == 1
            and req["core_refs"][0].get("version_id") == context["core_version_id"]
            and worker["argv"] == worker_argv(context["core_version_id"], ex["case_id"]),
            "IDENTITY_MISMATCH",
            "receipt",
            "guest_worker_invocation",
        )
        child = p["child_cgroup_identity"]
        require(
            type(child) is list and len(child) == 2 and all(type(i) is int and i >= 0 for i in child) and child[1] > 0,
            "INVALID_DATA",
            "receipt",
            "child_cgroup_identity",
        )
        for key, count in (("output_identity", 4), ("marker_identity", 8)):
            v = p[key]
            require(
                type(v) is list
                and len(v) == count
                and all(type(i) is int and i >= 0 for i in v)
                and v[1] > 0
                and v[2:4] == [65532, 65532],
                "INVALID_DATA",
                "receipt",
                key,
            )
        require(
            p["marker_identity"][4] == 1 and 0 < p["marker_identity"][5] <= MAX_BYTES,
            "INVALID_DATA",
            "receipt",
            "marker_size_links",
        )
    else:
        require(w["proof"] is None, "INVALID_DATA", "receipt", "failure_has_no_proof")
    return value
