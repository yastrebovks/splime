"""Pinned guest-only Engine profile; independent of physical host process caps.

Also shipped as a hashed standalone preparation input for system Python. This
module has no effect on import and exposes no public launch or ready selector.
"""

import hashlib
import json
import os
from pathlib import Path

VERSION = "owned-guest-engine82-v1"
GENERATIONS = {
    "prep82a": 64,
    "prep82b": 128,
    "prep82c": 64,
    "prep83a": 64,
    "prep83b": 64,
    "prep85a": 64,
    "prep85b": 64,
    "prep85c": 64,
}
COUNTERS = (
    "pids.max",
    "pids.current",
    "pids.events",
    "memory.max",
    "memory.current",
    "memory.events",
    "memory.swap.max",
    "cpu.max",
    "cpu.stat",
)


def checked(value, generation):
    expected = dict(
        version=VERSION,
        generation=generation,
        guest_engine_tasks_max=GENERATIONS.get(generation),
        engine_memory_bytes=1536 << 20,
        gomaxprocs=1,
        candidate_tasks_max=16,
        watchdog_tasks_max=8,
        host_parent_processes=32,
        host_policy_processes=36,
    )
    if generation not in GENERATIONS or type(value) is not dict or value != expected:
        raise ValueError("guest_engine_profile82_changed")
    if any(type(value[k]) is not int for k in expected if type(expected[k]) is int):
        raise ValueError("guest_engine_profile82_type")
    return dict(value)


def profile(generation):
    return checked(
        dict(
            version=VERSION,
            generation=generation,
            guest_engine_tasks_max=GENERATIONS[generation],
            engine_memory_bytes=1536 << 20,
            gomaxprocs=1,
            candidate_tasks_max=16,
            watchdog_tasks_max=8,
            host_parent_processes=32,
            host_policy_processes=36,
        ),
        generation,
    )


def load(root, plan):
    generation = plan["generation"]
    if generation not in GENERATIONS:
        if generation.startswith(("prep82", "prep83", "prep85")):
            raise ValueError("guest_engine_profile82_foreign_generation")
        if "engine_profile82.json" in plan["inputs"]:
            raise ValueError("guest_engine_profile82_foreign_input")
        return None  # Historical, immutable generation32; never a new82 fallback.
    pin = plan["inputs"]["engine_profile82.json"]
    pin = plan["inputs"]["engine_profile82.json"]
    if type(pin.get("bytes")) is not int or not 1 <= pin["bytes"] <= 2048:
        raise ValueError("guest_engine_profile82_size")
    fd = os.open(Path(root) / "inputs/engine_profile82.json", os.O_RDONLY | os.O_NOFOLLOW)
    try:
        before = os.fstat(fd)
        raw = os.read(fd, 2049)
        after = os.fstat(fd)
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
        ):
            raise ValueError("guest_engine_profile82_replaced")
    finally:
        os.close(fd)
    if len(raw) != pin["bytes"] or hashlib.sha256(raw).hexdigest() != pin["sha256"]:
        raise ValueError("guest_engine_profile82_input_changed")
    return checked(json.loads(raw), generation)


def service_properties(value):
    value = checked(value, value["generation"])
    return [
        "--property=CPUQuota=200%",
        "--property=MemoryMax=1536M",
        "--property=TasksMax=" + str(value["guest_engine_tasks_max"]),
        "--setenv=GOMAXPROCS=1",
    ]


def hierarchy(path, *, root=Path("/sys/fs/cgroup")):
    """Bounded openat read of each effective cgroup ancestor, with identities.

    The v2 root has no resource-controller knobs by definition; that explicit
    root observation differs from a missing/unknown knob at any nonroot level.
    No writes, service adoption, or limit changes are performed here.
    """
    path, root = Path(path), Path(root)
    if not path.is_relative_to(root) or ".." in path.parts:
        raise ValueError("guest_engine_cgroup_path82")
    rows = []
    while True:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        primary = None
        try:
            st = os.fstat(fd)
            row = dict(path=str(path), identity=dict(dev=st.st_dev, ino=st.st_ino), counters={})
            for name in COUNTERS:
                try:
                    cf = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
                except FileNotFoundError:
                    if path != root:
                        raise
                    row["counters"][name] = dict(scope="CGROUP_V2_ROOT_NO_CONTROLLER_KNOB")
                    continue
                try:
                    raw = os.read(cf, 4097)
                    if len(raw) > 4096:
                        raise ValueError("guest_engine_cgroup_read_bound82")
                    row["counters"][name] = raw.decode().strip()
                except BaseException as exc:
                    primary = exc
                    raise
                finally:
                    try:
                        os.close(cf)
                    except BaseException as exc:
                        if primary is None:
                            raise
                        primary.add_note("independent_counter_close82:" + repr(exc))
            now = os.stat(path, follow_symlinks=False)
            if (now.st_dev, now.st_ino) != (st.st_dev, st.st_ino):
                raise ValueError("guest_engine_cgroup_replaced82")
            rows.append(row)
        except BaseException as exc:
            primary = exc
            raise
        finally:
            try:
                os.close(fd)
            except BaseException as exc:
                if primary is None:
                    raise
                primary.add_note("independent_cgroup_close82:" + repr(exc))
        if path == root:
            return rows
        if len(rows) >= 16:
            raise ValueError("guest_engine_ancestor_bound82")
        path = path.parent


def effective(rows, expected, identity):
    if not rows or rows[0]["identity"] != identity:
        raise ValueError("guest_engine_cgroup_identity82")
    if rows[0]["counters"]["pids.max"] != str(expected):
        raise ValueError("guest_engine_ceiling_readback82")
    first = Path(rows[0]["path"])
    root = Path("/sys/fs/cgroup")
    if not first.is_relative_to(root) or ".." in first.parts or len(rows) > 16:
        raise ValueError("guest_engine_ancestor_topology82")
    wanted = [str(first), *[str(p) for p in first.parents if p.is_relative_to(root)]]
    if [r["path"] for r in rows] != wanted or len({(r["identity"]["dev"], r["identity"]["ino"]) for r in rows}) != len(
        rows
    ):
        raise ValueError("guest_engine_ancestor_topology82")
    for row in rows:
        cap = row["counters"]["pids.max"]
        if type(cap) is dict:
            if row["path"] != str(root) or cap != dict(scope="CGROUP_V2_ROOT_NO_CONTROLLER_KNOB"):
                raise ValueError("guest_engine_unknown_ancestor82")
        elif cap != "max" and (not cap.isdecimal() or int(cap) < expected):
            raise ValueError("guest_engine_narrow_ancestor82")
        if row["path"] != str(root):
            current = row["counters"]["pids.current"]
            events = row["counters"]["pids.events"]
            if (
                type(current) is not str
                or not current.isdecimal()
                or type(events) is not str
                or not events.startswith("max ")
                or not events[4:].isdecimal()
            ):
                raise ValueError("guest_engine_unknown_counters82")
    return True


def validate_config(config, value, *, require_watchdog=True):
    value = checked(value, config["generation"])
    if config.get("engine_profile82") != value:
        raise ValueError("guest_engine_config82_changed")
    hs = config["runtime_hierarchy82"]
    effective(hs["Engine"], value["guest_engine_tasks_max"], config["engine_cgroup_identity"])
    effective(hs["candidate"], 16, config["cgroup_identity"])
    if require_watchdog:
        effective(hs["watchdog"], 8, config["watchdog_cgroup_identity82"])
        if hs["watchdog"][0]["counters"]["memory.max"] != str(64 << 20):
            raise ValueError("guest_watchdog_memory_readback82")
    if hs["Engine"][0]["counters"]["memory.max"] != str(1536 << 20):
        raise ValueError("guest_engine_memory_readback82")
    if hs["candidate"][0]["counters"]["memory.max"] != str(256 << 20):
        raise ValueError("guest_candidate_memory_readback82")
    return value
