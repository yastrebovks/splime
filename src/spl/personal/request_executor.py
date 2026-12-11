"""Retire idle HTTP workers and their thread-local objects after bursts.

The normal asyncio executor keeps its peak number of threads until shutdown.
Keep its concurrency during work; retire finished workers immediately and
reclaim allocator memory after a quiet interval or explicit Unload/END.
No active or queued call is interrupted, and no model/Agent monitor is polled.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import RLock


class RequestExecutor(ThreadPoolExecutor):
    def __init__(self, loop, *, idle_seconds=30):
        super().__init__(max_workers=1)  # asyncio requires a ThreadPoolExecutor.
        self.loop = loop
        self.idle_seconds = idle_seconds
        self.guard = RLock()
        self.pool = None
        self.pending = 0
        self.closed = False
        self.idle = None
        self.retired = []

    def submit(self, fn, /, *args, **kwargs):
        with self.guard:
            if self.closed:
                raise RuntimeError("cannot schedule new futures after shutdown")
            if self.pool is None:
                self.pool = ThreadPoolExecutor(thread_name_prefix="personal-request")
            self.pending += 1
            try:
                future = self.pool.submit(fn, *args, **kwargs)
            except BaseException:
                self.pending -= 1
                raise
            future.add_done_callback(self._done)
            return future

    def _done(self, future):
        with self.guard:
            self.pending -= 1
            if self.closed or self.pending:
                return
        self.loop.call_soon_threadsafe(self._schedule_idle)

    def _schedule_idle(self):
        with self.guard:
            if self.idle:
                self.idle.cancel()
                self.idle = None
            if not self.closed and not self.pending and self.pool is not None:
                # Finished burst threads carry thread-local parser/catalog data.
                # Release them now; defer the expensive allocator cleanup.
                # Heartbeats can keep resetting the allocator timer. Do not
                # retain already terminated pools until that timer fires.
                self.retired = [p for p in self.retired if any(t.is_alive() for t in p._threads)]
                pool = self.pool
                self.pool = None
                pool.shutdown(wait=False)
                self.retired.append(pool)
                self.idle = self.loop.call_later(self.idle_seconds, self._retire)

    def _retire(self):
        with self.guard:
            self.idle = None
            if self.pending or self.closed:
                return
            pools = self.retired
            self.retired = []
            if self.pool:
                pools.append(self.pool)
                self.pool = None
        # All submitted Futures are done. Only idle queue waiters are joined.
        if pools:
            for pool in pools:
                pool.shutdown(wait=True)
            from .idle_memory import reclaim

            reclaim()

    def shutdown(self, wait=True, *, cancel_futures=False):
        with self.guard:
            self.closed = True
            if self.idle:
                self.idle.cancel()
                self.idle = None
            pools = self.retired
            self.retired = []
            if self.pool:
                pools.append(self.pool)
                self.pool = None
        for pool in pools:
            pool.shutdown(wait=wait, cancel_futures=cancel_futures)
        super().shutdown(wait=wait, cancel_futures=cancel_futures)


def install():
    loop = asyncio.get_running_loop()
    executor = RequestExecutor(loop)
    loop.set_default_executor(executor)
    loop._spl_request_executor = executor


def release_finished_burst():
    """Explicit END/Unload boundary; never interrupts an accepted request."""
    executor = getattr(asyncio.get_running_loop(), "_spl_request_executor", None)
    if executor is not None:
        if executor.idle:
            executor.idle.cancel()
            executor.idle = None
        executor._retire()
