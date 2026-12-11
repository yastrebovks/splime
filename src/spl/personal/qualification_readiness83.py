"""Fixed-probe readiness, not a workload-supplied authority or END witness.

Guest observation runs in the pinned watchdog outside the candidate group.
Host validation binds that observation to the existing exact attempt/GO.
"""

import json
import os
import select
import stat
import time
import sys
from pathlib import Path

KIND = "FIXED_HANG_CORE_AND_IGNORING_CHILD83"
MARKER = "/tmp/splime-core-ready83.json"


def observe(cfg, current, raw):
    """Read one bounded marker, independently inspect both live process births."""
    from qualification_probe83 import SOURCE_SHA256

    if cfg["core_source_sha256"] != SOURCE_SHA256:
        raise RuntimeError("readiness83_source")
    if (
        current.get("start_count") != 1
        or current.get("go_returned") is not True
        or current.get("launch_closed")
        or raw["State"].get("Running") is not True
    ):
        raise RuntimeError("readiness83_not_active")
    init = raw["State"]["Pid"]
    fds = []
    try:
        # Engine-derived init/root, fixed path; marker is data and not proof.
        fd = os.open("/proc/" + str(init) + "/root" + MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        fds.append(fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 65532 or info.st_nlink != 1 or info.st_size > 2048:
            raise RuntimeError("readiness83_marker")
        marker = json.loads(os.read(fd, 2049))
        if (
            set(marker) != {"kind", "core_pid", "child_pid", "core_start", "child_start", "pid_namespace"}
            or marker["kind"] != KIND
        ):
            raise RuntimeError("readiness83_marker")
        if (
            any(type(marker[k]) is not int or marker[k] <= 1 for k in ("core_pid", "child_pid", "pid_namespace"))
            or marker["core_pid"] == marker["child_pid"]
        ):
            raise RuntimeError("readiness83_marker")
        initroot = Path("/proc") / str(init)
        cg = (initroot / "cgroup").read_text().strip()
        if not cg.startswith("0::" + cfg["cgroup"].removeprefix("/sys/fs/cgroup") + "/"):
            raise RuntimeError("readiness83_cgroup")
        ns = os.stat(initroot / "ns/pid").st_ino
        if ns != marker["pid_namespace"]:
            raise RuntimeError("readiness83_namespace")
        group = Path("/sys/fs/cgroup" + cg[3:])
        procs = (group / "cgroup.procs").read_text().splitlines()
        if len(procs) > 16:
            raise RuntimeError("readiness83_pid_bound")
        found = {}
        poll = select.poll()
        for p in procs:
            root = Path("/proc") / p
            status = dict(line.split(":", 1) for line in (root / "status").read_text().splitlines() if ":" in line)
            nspid = int(status["NSpid"].split()[-1])
            if nspid not in (marker["core_pid"], marker["child_pid"]):
                continue
            role = "core" if nspid == marker["core_pid"] else "child"
            birth = (root / "stat").read_text().rsplit(")", 1)[1].split()[19]
            if (
                birth != marker[role + "_start"]
                or (root / "cgroup").read_text().strip() != cg
                or os.stat(root / "ns/pid").st_ino != ns
                or set(status["Uid"].split()) != {"65532"}
                or not (int(status["SigIgn"].strip(), 16) & (1 << 14))
            ):
                raise RuntimeError("readiness83_process_changed")
            pidfd = os.pidfd_open(int(p))
            fds.append(pidfd)
            poll.register(pidfd, select.POLLIN)
            found[role] = dict(
                pid=int(p),
                namespace_pid=nspid,
                start_ticks=birth,
                parent_pid=int(status["PPid"]),
                sigterm_ignored=True,
                cgroup=cg,
                pid_namespace=ns,
            )
        if set(found) != {"core", "child"} or found["child"]["parent_pid"] != found["core"]["pid"] or poll.poll(0):
            raise RuntimeError("readiness83_descendant")
        for role, proof in found.items():
            if (Path("/proc") / str(proof["pid"]) / "stat").read_text().rsplit(")", 1)[1].split()[19] != proof[
                "start_ticks"
            ]:
                raise RuntimeError("readiness83_birth_changed")
        return dict(
            kind=KIND,
            binding=current["binding"],
            container_id=current["container_id"],
            boot_id=cfg["boot_id"],
            watchdog_source=cfg["source_sha256"],
            core_source_sha256=SOURCE_SHA256,
            cgroup_identity=cfg["cgroup_identity"],
            start_count=1,
            go_returned=True,
            observed_mono=time.monotonic(),
            start_intent_mono=current["start_intent_mono"],
            marker=marker,
            processes=found,
        )
    finally:
        primary = sys.exception()
        errors = []
        for fd in reversed(fds):
            try:
                os.close(fd)
            except OSError as exc:
                errors.append(str(exc))
        if errors:
            if primary is None:
                raise RuntimeError("readiness83_handle_close:" + ",".join(errors))
            primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + tuple(errors)


def validate(proof, *, binding, cid, cfg):
    from .qualification_probe83 import SOURCE_SHA256
    from .sandbox_adapter12 import BackendError

    expected = dict(
        kind=KIND,
        binding=binding,
        container_id=cid,
        boot_id=cfg["boot_id"],
        watchdog_source=cfg["source_sha256"],
        core_source_sha256=SOURCE_SHA256,
        cgroup_identity=cfg["cgroup_identity"],
        start_count=1,
        go_returned=True,
    )
    try:
        if not isinstance(proof, dict) or any(proof.get(k) != v for k, v in expected.items()):
            raise ValueError("binding")
        marker = proof["marker"]
        rows = proof["processes"]
        core = rows["core"]
        child = rows["child"]
        if (
            marker["kind"] != KIND
            or set(rows) != {"core", "child"}
            or child["parent_pid"] != core["pid"]
            or core["pid"] == child["pid"]
        ):
            raise ValueError("descendant")
        if not 0 <= proof["observed_mono"] - proof["start_intent_mono"] <= 25:
            raise ValueError("phase")
        for role, row in rows.items():
            if (
                row["sigterm_ignored"] is not True
                or type(row["pid"]) is not int
                or row["pid"] <= 1
                or row["namespace_pid"] != marker[role + "_pid"]
                or row["start_ticks"] != marker[role + "_start"]
                or row["pid_namespace"] != marker["pid_namespace"]
                or not row["cgroup"].startswith("0::" + cfg["cgroup"].removeprefix("/sys/fs/cgroup") + "/")
            ):
                raise ValueError("process")
        if core["cgroup"] != child["cgroup"]:
            raise ValueError("membership")
    except (KeyError, ValueError, TypeError) as exc:
        raise BackendError("active_Core_readiness83_unproven") from exc
    return proof
