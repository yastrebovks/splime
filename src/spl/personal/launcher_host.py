"""Pin a new home's host authority without moving or resetting legacy data."""

import os
from pathlib import Path
import stat
from .validation import canonical, loads


def binding(home, *, new_home):
    path = home / "launcher-host.json"
    override = os.environ.get("SPL_PERSONAL_HOST_ROOT")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        fd = None
    if fd is not None:
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_nlink != 1
                or info.st_mode & 0o077
            ):
                raise RuntimeError("unsafe_launcher_host")
            saved = loads(os.read(fd, 8193), max_bytes=8192)
        finally:
            os.close(fd)
        if (
            not isinstance(saved, dict)
            or set(saved) != {"schema_version", "root", "source"}
            or saved["schema_version"] != 1
        ):
            raise RuntimeError("unsafe_launcher_host")
        root = saved["root"]
        if override is not None and override != root:
            raise RuntimeError(
                "This home is bound to another host authority. Use its saved resource directory; no resource settings were changed."
            )
    else:
        from spl.daemon.host_resources import root_path

        root = override if override is not None else str(home / "host-authority") if new_home else str(root_path())
        source = "environment" if override is not None else "new_home" if new_home else "legacy_default"
        saved = {"schema_version": 1, "root": root, "source": source}
    if not isinstance(root, str) or not Path(root).is_absolute() or Path(root) != Path(root).resolve():
        raise RuntimeError("unsafe_launcher_host")
    if fd is None:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.write(descriptor, canonical(saved))
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    return root
