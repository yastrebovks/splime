"""Single-attempt close of owned FDs; primary and cleanup facts stay separate."""

from __future__ import annotations

from contextlib import contextmanager
import os
from typing import Any, Callable


def has_unknown_end(error: BaseException) -> bool:
    """A scoped end fact outranks the primary class; never clears caller state."""
    marker = getattr(error, "end_unknown", None)
    return marker if type(marker) is bool else isinstance(error, OSError)


def cleanup_record(error: BaseException, handle: str) -> dict[str, Any]:
    return dict(handle=handle[:24], type=type(error).__name__[:16], errno=getattr(error, "errno", None))


def append_cleanup(primary: BaseException, failures: list[dict[str, Any]]) -> None:
    primary.cleanup_failures = list(getattr(primary, "cleanup_failures", [])) + failures


def close_owned(
    fd: int,
    *,
    primary: BaseException | None = None,
    end_unknown: Callable[[], None] = lambda: None,
    handle: str = "reader",
) -> None:
    # The caller transfers ownership before calling. Never retry an ambiguous
    # close: the numeric slot may already refer to someone else's descriptor.
    close_resource(lambda: os.close(fd), primary=primary, end_unknown=end_unknown, handle=handle)


def close_resource(
    close: Callable[[], None],
    *,
    primary: BaseException | None = None,
    end_unknown: Callable[[], None] = lambda: None,
    handle: str = "reader",
) -> None:
    try:
        close()
    except OSError as error:
        error.end_unknown = True
        end_unknown()
        if primary is None:
            raise
        primary.end_unknown = True
        append_cleanup(primary, [cleanup_record(error, handle)])
    else:
        if primary is not None and not hasattr(primary, "end_unknown"):
            primary.end_unknown = False


@contextmanager
def owned_fd(fd: int, *, end_unknown: Callable[[], None] = lambda: None, handle: str = "reader"):
    primary = None
    try:
        yield fd
    except BaseException as error:
        primary = error
        raise
    finally:
        close_owned(fd, primary=primary, end_unknown=end_unknown, handle=handle)
