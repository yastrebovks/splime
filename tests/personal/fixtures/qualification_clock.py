"""Coherent manual time for controlled qualification journal/expiry tests.

The production watchdog and its native threads still execute. Only waits inside
those owned timer targets follow manual time; readiness and joins stay bounded
by the real clock. This facade never modifies a stdlib module globally.
"""

from contextvars import ContextVar
from contextlib import contextmanager
from types import SimpleNamespace
import threading
import time


class QualificationClock:
    def __init__(self):
        self._wall = time.time()
        self._mono = time.monotonic()
        self._condition = threading.Condition()
        self._timer_wait = ContextVar("qualification_test_timer_wait", default=False)

    def time(self):
        with self._condition:
            return self._wall

    def monotonic(self):
        with self._condition:
            return self._mono

    def advance_ms(self, milliseconds):
        assert type(milliseconds) is int and milliseconds >= 0
        with self._condition:
            self._wall += milliseconds / 1000
            self._mono += milliseconds / 1000
            self._condition.notify_all()

    def event(self):
        return _ClockEvent(self)

    def thread(self, *, target, name, daemon):
        def run():
            token = self._timer_wait.set(True)
            try:
                target()
            finally:
                self._timer_wait.reset(token)

        return threading.Thread(target=run, name=name, daemon=daemon)

    def bind(self, controller, monkeypatch):
        import spl.personal.qualification_attempts12 as module

        # No live timer/owner may be abandoned when installing manual time.
        assert controller._watcher is None and not controller._guards
        assert not controller._closing.is_set()
        monkeypatch.setattr(module, "time", SimpleNamespace(time=self.time, monotonic=self.monotonic))
        monkeypatch.setattr(
            module, "threading", SimpleNamespace(Event=self.event, Thread=self.thread, Lock=threading.Lock)
        )
        monkeypatch.setattr(controller, "_closing", self.event())


class _ClockEvent:
    def __init__(self, clock):
        self._clock = clock
        self._event = threading.Event()
        self.wait_entered = threading.Event()
        self.wait_deadline = None

    def is_set(self):
        return self._event.is_set()

    def set(self):
        with self._clock._condition:
            self._event.set()
            self._clock._condition.notify_all()

    def clear(self):
        with self._clock._condition:
            self._event.clear()

    def wait(self, timeout=None):
        if not self._clock._timer_wait.get():
            # The _arm readiness ACK retains its original real .5s bound.
            return self._event.wait(timeout)
        with self._clock._condition:
            deadline = None if timeout is None else self._clock._mono + max(0, timeout)
            # The test advances time only after this SAME timer enrolled its
            # absolute deadline under the clock lock, never merely after start.
            self.wait_deadline = deadline
            self.wait_entered.set()
            while not self._event.is_set():
                if deadline is not None and self._clock._mono >= deadline:
                    return False
                self._clock._condition.wait()
            return True


@contextmanager
def controlled_infrastructure_clock(host, monkeypatch):
    """Logical time for synthetic bring-up only; real lock bounds stay intact.

    Infrastructure setup has no timer assertion or physical backend. Restore
    both module facades and the synthetic sampler before any test body executes.
    The later opt-in QualificationClock uses its own fresh attempt-time origin.
    """
    from spl.daemon import host_resources, admission11

    clock = QualificationClock()
    sampler = host.sample

    def sample(path):
        value = sampler(path)
        assert value["hardware_id"] == "e" * 64
        assert value["readings"]["physical_memory"]["source"] == "review40 synthetic"
        return {**value, "sampled_at": clock.time()}

    facade = SimpleNamespace(time=clock.time, monotonic=time.monotonic, sleep=time.sleep)
    with monkeypatch.context() as scoped:
        scoped.setattr(host_resources, "time", facade)
        scoped.setattr(admission11, "time", facade)
        scoped.setattr(host, "sample", sample)
        yield clock
