"""Owned no-follow path traversal for context files in an existing Personal home."""

from contextlib import contextmanager
import os
import stat
import hashlib
from pathlib import Path
from .model_catalog import ModelError


@contextmanager
def directory(store, path: Path, *, create: bool = False):
    store._assert_root()
    home = store.home
    if not path.is_relative_to(home) or path != Path(os.path.abspath(path)):
        raise ModelError("context_path_invalid")
    fds = []
    primary = None
    try:
        fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        fds.append(fd)
        for part in path.relative_to(home).parts:
            if part in (".", "..") or "/" in part:
                raise ModelError("context_path_invalid")
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            fds.append(fd)
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ModelError("context_path_not_private")
        yield fd
    except BaseException as exc:
        primary = exc
        raise
    finally:
        errors = []
        for fd in reversed(fds):
            try:
                os.close(fd)
            except OSError as exc:
                errors.append(exc)
        if errors:
            error = BaseExceptionGroup("Context directory errors", ([primary] if primary else []) + errors)
            error.physical_io_end_unknown = True
            raise error


def read_file(fd: int, name: str, *, maximum: int) -> bytes:
    child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
    primary = None
    try:
        info = os.fstat(child)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_mode & 0o022
            or info.st_size > maximum
        ):
            raise ModelError("context_file_invalid")
        data = bytearray()
        while chunk := os.read(child, min(1 << 20, maximum - len(data) + 1)):
            data.extend(chunk)
            if len(data) > maximum:
                raise ModelError("context_file_limit")
        after = os.fstat(child)
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
        ):
            raise ModelError("context_file_changed")
        return bytes(data)
    except BaseException as exc:
        primary = exc
        raise
    finally:
        close_file(child, primary)


def hash_file(fd: int, name: str, *, maximum: int) -> str:
    child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
    primary = None
    try:
        before = os.fstat(child)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.getuid()
            or before.st_nlink != 1
            or before.st_mode & 0o022
            or before.st_size > maximum
        ):
            raise ModelError("context_file_invalid")
        h = hashlib.sha256()
        total = 0
        while chunk := os.read(child, 1 << 20):
            total += len(chunk)
            if total > maximum:
                raise ModelError("context_file_limit")
            h.update(chunk)
        after = os.fstat(child)
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
        ):
            raise ModelError("context_file_changed")
        return h.hexdigest()
    except BaseException as exc:
        primary = exc
        raise
    finally:
        close_file(child, primary)


def close_file(fd: int, primary: BaseException | None) -> None:
    try:
        os.close(fd)
    except OSError as cleanup:
        error = BaseExceptionGroup("Context file errors", ([primary] if primary else []) + [cleanup])
        error.physical_io_end_unknown = True
        raise error


def diagnostic(exc: BaseException | None) -> dict:
    from .context_diagnostics import diagnostic as bounded

    return bounded(exc)
