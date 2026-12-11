"""Small owner-only Unix client shared by CLI and the optional tray.

No web server, registry, resource runtime or schema engine is imported here.
"""

import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys

ID = re.compile(r"[a-f0-9]{8}-[a-f0-9]{4}-7[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}")


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeError("invalid_control_reply")
        result[key] = value
    return result


def _decode(raw):
    try:
        return json.loads(raw, object_pairs_hook=_object)
    except (ValueError, UnicodeError):
        raise RuntimeError("invalid_control_reply") from None


def rpc(home, command):
    home = Path(home).absolute()
    address = str(home / "control.sock")
    if len(os.fsencode(address)) <= 100:
        return rpc_at(home, command, address)
    # Darwin's sun_path is 104 bytes. Only a bounded helper changes cwd.
    code = (
        "import json,sys;from pathlib import Path;from spl.personal.desktop_control import rpc_at;"
        "print(json.dumps(rpc_at(Path(sys.argv[1]),sys.argv[2],'control.sock')))"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code, str(home), command],
        cwd=home,
        capture_output=True,
        text=True,
        timeout=45 if command == "repair-runtime" else 8,
    )
    if result.returncode:
        raise RuntimeError("control_unavailable")
    return _decode(result.stdout)


def rpc_at(home, command, address):
    info = home.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("unsafe_control_home")
    descriptor = os.open(home / "installation.json", os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077:
            raise RuntimeError("unsafe_installation_identity")
        raw = os.read(descriptor, 8193)
        if len(raw) > 8192:
            raise RuntimeError("unsafe_installation_identity")
        identity = _decode(raw)
    finally:
        os.close(descriptor)
    if (
        not isinstance(identity, dict)
        or set(identity) != {"installation_id", "project_id", "owner_id"}
        or any(not isinstance(v, str) or not ID.fullmatch(v) for v in identity.values())
    ):
        raise RuntimeError("unsafe_installation_identity")
    info = (home / "control.sock").lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("unsafe_control_socket")
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(40 if command == "repair-runtime" else 5)
        conn.connect(address)
        conn.sendall(
            json.dumps(
                {"command": command, "installation_id": identity["installation_id"]}, separators=(",", ":")
            ).encode()
            + b"\n"
        )
        raw = b""
        while b"\n" not in raw:
            chunk = conn.recv(4097 - len(raw))
            if not chunk or len(raw) + len(chunk) > 4096:
                raise RuntimeError("control_unavailable")
            raw += chunk
    value = _decode(raw)
    if (
        not isinstance(value, dict)
        or value.get("installation_id") != identity["installation_id"]
        or value.get("status") != "ok"
    ):
        raise RuntimeError("identity_mismatch")
    if not isinstance(value.get("generation"), str) or not ID.fullmatch(value["generation"]):
        raise RuntimeError("identity_mismatch")
    origin = value.get("origin", "")
    if (
        not isinstance(origin, str)
        or not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{4,5}", origin)
        or not 1024 <= int(origin.rsplit(":", 1)[1]) <= 65535
    ):
        raise RuntimeError("identity_mismatch")
    return value
