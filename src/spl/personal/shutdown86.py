"""One inherited shutdown endpoint; incomplete callbacks retain their owners.

This cooperative budget bounds joins/locks. The native phase supervisor is the
independent boundary for opaque SDK/OS I/O; a timeout here is never resource END.
"""

from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from threading import Thread
import time

_deadline = ContextVar("spl_shutdown_deadline", default=None)


def remaining(cap: float) -> float:
    end = _deadline.get()
    return max(0.0, min(cap, end - time.monotonic())) if end is not None else cap


@contextmanager
def scope(deadline: float):
    previous = _deadline.get()
    token = _deadline.set(min(previous, deadline) if previous is not None else deadline)
    try:
        yield
    finally:
        _deadline.reset(token)


@contextmanager
def lock(value):
    end = _deadline.get()
    acquired = value.acquire() if end is None else value.acquire(timeout=remaining(60))
    if not acquired:
        raise TimeoutError("shutdown_lock_end_unknown")
    try:
        yield
    finally:
        value.release()


class Closers:
    """One callback per component, including across close retries.

    Never abandon the callback handle or start another while it can still act.
    Successful components are not closed twice; failed ones may be retried by
    an explicit subsequent close. Callers keep dependencies until all succeed.
    """

    def __init__(self):
        self.calls = {}
        self.done = {}
        self.owners = {}

    def close(self, values, cap=24):
        errors = []
        until = time.monotonic() + remaining(cap)
        for name, value in values:
            if value is None or self.done.get(name) is value or name in self.calls:
                continue
            if time.monotonic() >= until:
                errors.append(TimeoutError("shutdown_not_started:" + name))
                continue
            result = []

            def run(value=value, result=result):
                try:
                    value.close()
                except BaseException as exc:
                    result.append(exc)

            context = copy_context()
            thread = Thread(target=context.run, args=(run,), name="spl-close-" + name, daemon=True)
            self.calls[name] = (thread, result)
            self.owners[name] = value
            try:
                thread.start()
            except BaseException as exc:
                # A lost start ACK is not a no-start proof. Keep its handle;
                # only CPython's definitive thread-create refusal may retry.
                if (
                    type(exc) is RuntimeError
                    and str(exc) == "can't start new thread"
                    and thread.ident is None
                    and not thread._started.is_set()
                ):
                    del self.calls[name]
                    del self.owners[name]
                exc.add_note("LocalService.close:start:" + name)
                errors.append(exc)
        for name, value in values:
            call = self.calls.get(name)
            if call is None:
                continue
            owner = self.owners[name]
            if owner is not value:
                # Retain and drain the old handle first. This call cannot claim
                # the replacement ended; explicit retry will address it.
                errors.append(RuntimeError("shutdown_owner_changed:" + name))
            thread, result = call
            if thread.ident is None and not thread._started.is_set():
                errors.append(TimeoutError("shutdown_thread_start_unknown:" + name))
                continue
            thread.join(max(0.0, min(remaining(cap), until - time.monotonic())))
            if thread.is_alive():
                errors.append(TimeoutError("shutdown_callback_end_unknown:" + name))
                continue
            del self.calls[name]
            del self.owners[name]
            if result:
                for exc in result:
                    exc.add_note("LocalService.close:" + name)
                    errors.append(exc)
            else:
                self.done[name] = owner
        return errors
