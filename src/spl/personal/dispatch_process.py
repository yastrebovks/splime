"""Owned POSIX process witnesses and bounded files. No PID-only adoption/kill."""

from __future__ import annotations

import hashlib
import math
import re
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time
from typing import Any
from uuid import uuid4

from .errors import ErrorCode, PersonalError
from .launcher_ownership15 import c_environment, parse_snapshot, same_start
from .dispatch_argv import native_argv, same_argv, valid_argv
from .validation import loads, canonical


def boot_identity() -> str:
    if sys.platform == "darwin":
        value = (
            subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.boottime"], timeout=2, env=c_environment())
            .decode()
            .strip()
        )
    elif sys.platform.startswith("linux"):
        value = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    else:
        raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
    return hashlib.sha256(value.encode()).hexdigest()


def snapshot(pid: int) -> dict[str, Any] | None:
    if type(pid) is not int or pid <= 1:
        return None
    result = subprocess.run(
        [
            "/bin/ps",
            "-ww",
            "-p",
            str(pid),
            "-o",
            "lstart=",
            "-o",
            "ppid=",
            "-o",
            "pgid=",
            "-o",
            "stat=",
            "-o",
            "command=",
        ],
        capture_output=True,
        timeout=2,
        env=c_environment(),
    )
    return None if result.returncode else parse_snapshot(result.stdout.decode(errors="replace").strip(), pid)


def identity(pid: int, nonce: str) -> dict[str, Any]:
    boot = boot_identity()
    value = snapshot(pid)
    argv = native_argv(pid)
    after = snapshot(pid)
    if (
        value is None
        or argv is None
        or after is None
        or any(value[k] != after[k] for k in ("pid", "ppid", "pgid", "start"))
    ):
        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
    witness = {**after, "nonce": nonce, "boot": boot, "argv_version": 2, "argv": argv, "command": " ".join(argv)}
    if process_argv(witness, legacy_run_path=True) is None or boot_identity() != boot:
        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
    return witness


def _old_argv(command: str, nonce: str, legacy_run_path: bool) -> list[str] | None:
    """Read only qualified simple-token v1 producer layouts; never shell-decode.

    Old display cannot prove general argument boundaries. Ambiguous historical
    paths/code remain unknown. No old record is rewritten or promoted to v2.
    """
    argv = command.split(" ")
    if not argv or any(not v or re.search(r"[\s\"'\\]", v) for v in argv):
        return None
    if legacy_run_path and len(argv) >= 8 and len(argv) % 2 == 0:
        allowed = {
            "--input",
            "--result",
            "--artifacts-dir",
            "--module",
            "--module-name",
            "--entrypoint",
            "--env-spec",
            "--object-yaml",
            "--remote-signatures",
            "--daemon-url",
        }
        flags = argv[2::2]
        if all(v in allowed for v in flags) and len(set(flags)) == len(flags):
            return argv
    if len(argv) < 4 or argv[1] != "-m":
        return None
    if argv[2] == "spl.personal.dispatch_worker":
        if argv[3] == "execute" and len(argv) == 8:
            return (
                argv
                if argv[4] == "--run-dir" and Path(argv[5]).is_absolute() and argv[6:] == ["--nonce", nonce]
                else None
            )
        if argv[3] == "supervise" and len(argv) in {14, 15}:
            return (
                argv
                if (
                    argv[4] == "--home"
                    and Path(argv[5]).is_absolute()
                    and argv[6] == "--task-id"
                    and argv[8] == "--attempt-id"
                    and argv[10:12] == ["--nonce", nonce]
                    and argv[12] == "--reserve-bytes"
                    and argv[13].isdecimal()
                    and (len(argv) == 14 or argv[14] == "--observe-only")
                )
                else None
            )
        return None
    # Established simple module witnesses used by trusted owner controls.
    return argv if re.fullmatch(r"[\w.]+", argv[2]) and argv[3:] in ([nonce], ["--nonce", nonce]) else None


def process_argv(value: Any, *, legacy_run_path: bool = False) -> list[str] | None:
    """Validate bounded durable witness data before trusting or parsing it.

    Shape validation does not establish physical ownership. v2 stores OS argv;
    v1 compatibility is limited to known simple-token layouts, not shell text.
    """
    required = {"pid", "pgid", "ppid", "start", "command", "nonce", "boot"}
    if (
        not isinstance(value, dict)
        or not required <= value.keys()
        or value.keys() - required - {"state", "argv_version", "argv"}
    ):
        return None
    for field in ("pid", "pgid", "ppid"):
        number = value[field]
        if type(number) is not int or not (0 if field == "ppid" else 2) <= number <= 2**31 - 1:
            return None
    for field, limit in (("start", 128), ("nonce", 128), ("boot", 128), ("command", 16384), ("state", 32)):
        if field not in value:
            continue
        item = value[field]
        if not isinstance(item, str) or not 0 < len(item) <= limit or "\0" in item:
            return None
    argv: list[str] | None
    if "argv_version" in value or "argv" in value:
        if (
            type(value.get("argv_version")) is not int
            or value["argv_version"] != 2
            or not valid_argv(value.get("argv"))
        ):
            return None
        argv = value["argv"]
        if value["command"] != " ".join(argv):
            return None
    else:
        argv = _old_argv(value["command"], value["nonce"], legacy_run_path)
    if argv is None or not valid_argv(argv):
        return None
    if value["nonce"] not in argv:
        # Accepted managed legacy workers used the exact32hex Run directory as
        # their identity token. Keep only this producer's bounded CLI binding;
        # Personal result comparison/import always uses the strict default.
        if not legacy_run_path or re.fullmatch(r"[a-f0-9]{32}", value["nonce"]) is None or len(argv) < 2:
            return None
        script = Path(argv[1])
        directory = script.parent
        if (
            not script.is_absolute()
            or directory.name != value["nonce"]
            or directory.parent.name != "runs"
            or script.name not in {"spl_free_runner.py", "worker.py"}
        ):
            return None
        for flag, name in (("--input", "input.json"), ("--result", "result.json"), ("--artifacts-dir", "artifacts")):
            if argv.count(flag) != 1:
                return None
            index = argv.index(flag) + 1
            if index >= len(argv) or argv[index] != str(directory / name):
                return None
    return argv


def alive(value: dict[str, Any]) -> bool:
    argv = process_argv(value, legacy_run_path=True)
    if argv is None:
        return False
    current = snapshot(value["pid"])
    actual = native_argv(value["pid"])
    after = snapshot(value["pid"])
    return bool(
        current
        and after
        and actual
        and not current["state"].startswith("Z")
        and not after["state"].startswith("Z")
        and all(current[k] == after[k] for k in ("start", "pgid", "ppid"))
        and same_start(current["start"], value["start"])
        and current["pgid"] == value["pgid"]
        and same_argv(argv, actual)
        and boot_identity() == value["boot"]
    )


def group_members(pgid: int) -> list[dict[str, Any]]:
    raw = subprocess.check_output(
        ["/bin/ps", "-axo", "pid=,ppid=,pgid=,stat="], timeout=2, start_new_session=True, env=c_environment()
    ).decode()
    rows = []
    for line in raw.splitlines():
        fields = line.split()
        if len(fields) == 4 and int(fields[2]) == pgid:
            rows.append({"pid": int(fields[0]), "ppid": int(fields[1]), "pgid": pgid, "state": fields[3]})
    return rows


def linux_loopback_listener(pid: int, port: int, *, proc_root: Path = Path("/proc")) -> bool:
    """Match a TCP LISTEN inode to this process's own descriptors.

    /proc uses fixed machine fields. A listening port alone never proves
    ownership; callers must also verify the process witness before and after.
    """
    if type(pid) is not int or pid <= 1 or type(port) is not int or not 0 < port < 65536:
        return False
    try:
        process = proc_root / str(pid)
        sockets = set()
        for count, fd in enumerate((process / "fd").iterdir()):
            if count >= 4096:
                return False
            try:
                target = os.readlink(fd)
            except FileNotFoundError:
                continue  # An unrelated descriptor may close during census.
            match = re.fullmatch(r"socket:\[(\d+)\]", target)
            if match:
                sockets.add(match[1])
        with (process / "net" / "tcp").open("rb") as stream:
            raw = stream.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            return False
        endpoint = f"0100007F:{port:04X}"
        for line in raw.decode("ascii").splitlines()[1:]:
            fields = line.split()
            if len(fields) >= 10 and fields[1] == endpoint and fields[3] == "0A" and fields[9] in sockets:
                return True
    except (OSError, UnicodeError):
        pass
    return False


def terminate_owned(value: dict[str, Any], *, child: subprocess.Popen[bytes] | None = None) -> bool:
    rows = group_members(value["pgid"])
    if not any(not r["state"].startswith("Z") for r in rows):
        if child is not None:
            child.wait(timeout=1)
        return True
    current = snapshot(value["pid"])
    # An unreaped direct child cannot have its PID reused, including a zombie
    # leader. Recovery without that handle must verify its live nonce as well.
    retained_child = bool(
        child is not None
        and child.pid == value["pid"]
        and child.returncode is None
        and current
        and current["ppid"] == os.getpid()
        and same_start(current["start"], value["start"])
        and current["pgid"] == value["pgid"]
    )
    if value["pgid"] != value["pid"] or not (retained_child or alive(value)):
        return not group_members(value["pgid"])
    for sig, seconds in [(signal.SIGTERM, 0.5), (signal.SIGKILL, 1.5)]:
        try:
            os.killpg(value["pgid"], sig)
        except ProcessLookupError:
            pass
        except PermissionError:
            return False
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            rows = group_members(value["pgid"])
            if not any(not r["state"].startswith("Z") for r in rows):
                if child is not None:
                    child.wait(timeout=1)
                return True
            time.sleep(0.025)
    return False


def read_bytes(path: Path, limit: int = 65536) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > limit:
            raise PersonalError(ErrorCode.RESULT_INVALID)
        raw = b""
        while part := os.read(fd, min(65536, limit - len(raw) + 1)):
            raw += part
            if len(raw) > limit:
                raise PersonalError(ErrorCode.RESULT_INVALID)
        after = os.fstat(fd)
        linked = path.lstat()
        if (
            (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
            or linked.st_ino != before.st_ino
            or linked.st_nlink != 1
        ):
            raise PersonalError(ErrorCode.RESULT_INVALID)
        return raw
    finally:
        os.close(fd)


def read_json(path: Path, limit: int = 65536) -> dict[str, Any]:
    value = loads(read_bytes(path, limit), max_bytes=limit)
    if not isinstance(value, dict):
        raise PersonalError(ErrorCode.RESULT_INVALID)
    return value


def publish(path: Path, value: Any) -> None:
    raw = canonical(value)
    if len(raw) > 65536:
        raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + "." + uuid4().hex)
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb", closefd=False) as f:
            f.write(raw)
            f.flush()
            os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def child_environment(tmp: Path, host_binding: dict[str, Any] | None = None) -> dict[str, str]:
    tmp.mkdir(mode=0o700, exist_ok=True)
    value = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(tmp), "LANG": "en_US.UTF-8"}
    # Source tests explicitly use the checkout. Installed site-packages never
    # require source injection and never inherit arbitrary parent credentials.
    module = Path(__file__).resolve()
    if "site-packages" not in module.parts:
        value["PYTHONPATH"] = str(module.parents[2])
    if host_binding is not None:
        import json

        value["SPL_PERSONAL_HOST_ROOT"] = host_binding["root"]
        value["SPL_PERSONAL_HOST_BINDING"] = json.dumps(host_binding)
    return value


def elapsed_ms(start_ns: int) -> int:
    return max(0, math.ceil((time.monotonic_ns() - start_ns) / 1_000_000))
