"""Bounded native-carrier witnesses; no argv-only adoption or sampling-as-END."""

import contextlib
import ctypes
import datetime
import fcntl
import hashlib
import os
import re
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

# The same verified stdlib module is loaded by bootstrap before its operation
# lock. It receives only these file primitives; ordinary SDK use imports them.
if "read" not in globals():
    from .deployment15 import read, write, file_info, sha, private_dir


class OwnerError(RuntimeError):
    pass


def c_environment():
    return {**os.environ, "LC_ALL": "C"}


def canonical_start(value):
    """Normalize historical ps dates without changing process-global locale.

    English records keep their existing witness bytes. Russian, German and
    French records are read as the same instant; no ownership is inferred from
    a date alone, and no durable record is rewritten.
    """
    months = {
        "jan": 1,
        "january": 1,
        "января": 1,
        "janv": 1,
        "januar": 1,
        "feb": 2,
        "february": 2,
        "февраля": 2,
        "févr": 2,
        "februar": 2,
        "mar": 3,
        "march": 3,
        "марта": 3,
        "mars": 3,
        "mär": 3,
        "märz": 3,
        "apr": 4,
        "april": 4,
        "апреля": 4,
        "avr": 4,
        "may": 5,
        "мая": 5,
        "mai": 5,
        "jun": 6,
        "june": 6,
        "июня": 6,
        "juin": 6,
        "juni": 6,
        "jul": 7,
        "july": 7,
        "июля": 7,
        "juil": 7,
        "juli": 7,
        "aug": 8,
        "august": 8,
        "августа": 8,
        "août": 8,
        "sep": 9,
        "sept": 9,
        "september": 9,
        "сентября": 9,
        "oct": 10,
        "october": 10,
        "октября": 10,
        "okt": 10,
        "oktober": 10,
        "nov": 11,
        "november": 11,
        "ноября": 11,
        "dec": 12,
        "december": 12,
        "декабря": 12,
        "déc": 12,
        "dez": 12,
        "dezember": 12,
    }
    if not isinstance(value, str):
        return None
    fields = value.split()
    try:
        if len(fields) == 6 and fields[4] in {"г.", "г"}:
            _, day, month, year, _, clock = fields
        elif len(fields) == 5 and fields[1].rstrip(".").lower() in months:
            _, month, day, clock, year = fields
        elif len(fields) == 5:
            _, day, month, clock, year = fields
        else:
            return None
        month = months[month.rstrip(".").lower()]
        if re.fullmatch(r"\d{2}:\d{2}:\d{2}", clock) is None:
            return None
        hour, minute, second = map(int, clock.split(":"))
        date = datetime.datetime(int(year), month, int(day), hour, minute, second)
    except (KeyError, ValueError):
        return None
    weekday = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[date.weekday()]
    month_name = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")[month - 1]
    return f"{weekday} {month_name} {date.day} {clock} {date.year:04d}"


def same_start(left, right):
    a, b = canonical_start(left), canonical_start(right)
    return a == b if a is not None and b is not None else left == right


def parse_snapshot(raw, pid):
    fields = raw.split()
    for size in (5, 6):
        if len(fields) < size + 4:
            continue
        start = canonical_start(" ".join(fields[:size]))
        if start is None:
            continue
        try:
            return dict(
                pid=pid,
                start=start,
                ppid=int(fields[size]),
                pgid=int(fields[size + 1]),
                state=fields[size + 2],
                command=" ".join(fields[size + 3 :]),
            )
        except ValueError:
            return None
    return None


def boot_identity():
    value = subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.boottime"], timeout=2, env=c_environment())
    return hashlib.sha256(value.strip()).hexdigest()


def snapshot(pid):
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


def executable_path(pid):
    if sys.platform != "darwin":
        return None
    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    call = lib.proc_pidpath
    call.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    call.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(4096)
    if call(pid, buffer, len(buffer)) <= 0:
        return None
    return os.fsdecode(buffer.value)


def absent(pid):
    try:
        result = subprocess.run(["/bin/ps", "-axo", "pid="], capture_output=True, timeout=2, env=c_environment())
    except (OSError, subprocess.TimeoutExpired):
        return False
    fields = result.stdout.split()
    return (
        result.returncode == 0
        and bool(fields)
        and all(x.isdigit() for x in fields)
        and pid not in {int(x) for x in fields}
    )


def owners(home):
    p = home / "launcher15-owner.json"
    values = read(p).get("owners", []) if p.exists() else []
    for value in values:
        witness = value.get("witness", {})
        normalized = canonical_start(witness.get("start"))
        if normalized is not None:
            witness["start"] = normalized
    return values


def expected(home):
    return str(home.parent.parent / "SPLime Personal.app/Contents/MacOS/applet")


def image(home):
    path = Path(expected(home))
    before = file_info(path)
    digest = sha(path)
    after = file_info(path)
    fields = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    if fields(before) != fields(after):
        raise OwnerError("process_uncertain")
    return dict(path=str(path), device=after.st_dev, inode=after.st_ino, sha256=digest)


def observe_one(home, owner):
    witness = owner["witness"]
    now = snapshot(witness["pid"])
    # kern.boottime can drift within the same OS session. A legacy hash
    # mismatch alone proves neither process END nor permission to signal it.
    if witness["boot"] != boot_identity():
        return (None, True) if now is None and absent(witness["pid"]) else (owner, False)
    if now is None:
        return (None, True) if absent(witness["pid"]) else (owner, False)
    if not same_start(now["start"], witness["start"]) or now["state"].startswith("Z"):
        return None, True
    path = executable_path(witness["pid"])
    after = snapshot(witness["pid"])
    known = (
        path == owner["executable"] == expected(home)
        and owner.get("image") == image(home)
        and after is not None
        and all(now[k] == after[k] == witness[k] for k in ("pid", "pgid", "command"))
        and same_start(now["start"], after["start"])
        and same_start(now["start"], witness["start"])
    )
    return owner, bool(known)


def observe(home):
    live = []
    known = True
    for owner in owners(home):
        value, positive = observe_one(home, owner)
        known = known and positive
        if value is not None:
            live.append(value["witness"])
    return live, known


def _register(home, pid):
    if not (home / "deployment15.json").exists():
        return False
    found = None
    for _ in range(12):
        before = snapshot(pid)
        if before is None:
            break
        path = executable_path(pid)
        after = snapshot(pid)
        if after is None or any(before[k] != after[k] for k in ("pid", "ppid", "pgid", "start", "command")):
            break
        if path == expected(home):
            found = dict(witness={**after, "boot": boot_identity()}, executable=path, image=image(home))
            break
        pid = after["ppid"]
        if pid <= 1:
            break
    if found is None:
        raise OwnerError("process_uncertain")
    retained = []
    for value in owners(home):
        current, known = observe_one(home, value)
        if current is not None:
            retained.append(current)
    identity = lambda v: (v["witness"]["boot"], v["witness"]["pid"], v["witness"]["start"])
    if not any(identity(v) == identity(found) for v in retained):
        retained.append(found)
    # Never replace a live witness. Multiple OS carriers stay separately owned.
    write(home / "launcher15-owner.json", dict(owners=retained))
    if len(retained) > 4:
        raise OwnerError("resource_wait")
    return True


@contextlib.contextmanager
def owner_lock(home):
    # Bootstrap registration can race an already-running control observer.
    # A failed lock never erases a witness or authorizes an unregistered alert.
    private_dir(home, create=False)
    fd = os.open(home / "launcher15.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise OwnerError("process_uncertain")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise OwnerError("process_uncertain") from None
        yield
    finally:
        os.close(fd)


def register(home, pid):
    with owner_lock(home):
        if any((home / name).exists() for name in ("maintenance15.json", "moved15.json")):
            raise OwnerError("maintenance_pending")
        return _register(home, pid)


def close(home):
    try:
        with owner_lock(home):
            return _close(home)
    except OwnerError:
        return False


def _close(home):
    values = owners(home)
    for owner in values:
        current, known = observe_one(home, owner)
        if current is None:
            continue
        if not known or current["witness"]["pid"] == os.getpid():
            return False
        try:
            os.kill(current["witness"]["pid"], signal.SIGTERM)
        except ProcessLookupError:
            pass  # Still requires positive census below.
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        live, known = observe(home)
        if not live and known:
            return True
        time.sleep(0.025)
    return False
