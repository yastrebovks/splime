"""Actual burst concurrency, thread-local cleanup and idle reuse."""

import asyncio
from concurrent.futures import CancelledError
import threading
import time
import pytest
from spl.personal.request_executor import RequestExecutor


def test_idle_pool_releases_thread_locals_preserves_burst_concurrency_and_reopens():
    async def exercise():
        loop = asyncio.get_running_loop()
        pool = RequestExecutor(loop, idle_seconds=0.03)
        local = threading.local()
        released = []

        class Resource:
            def __del__(self):
                released.append(1)

        barrier = threading.Barrier(8)

        def work():
            local.resource = Resource()
            barrier.wait(timeout=3)
            return threading.get_ident()

        try:
            results = await asyncio.gather(*(asyncio.wrap_future(pool.submit(work)) for _ in range(8)))
            assert len(set(results)) == 8
            for _ in range(100):
                if len(released) == 8:
                    break
                await asyncio.sleep(0.01)
            assert len(released) == 8 and pool.pool is None
            assert await asyncio.wrap_future(pool.submit(lambda: 17)) == 17
        finally:
            pool.shutdown(wait=True)
        with pytest.raises(RuntimeError):
            pool.submit(lambda: 0)

    asyncio.run(exercise())


def test_idle_retirement_never_cancels_running_or_queued_work_and_exception_settles():
    async def exercise():
        pool = RequestExecutor(asyncio.get_running_loop(), idle_seconds=0.02)
        release = threading.Event()
        started = threading.Event()

        def work():
            started.set()
            release.wait(3)
            return 19

        try:
            future = pool.submit(work)
            while not started.is_set():
                await asyncio.sleep(0.001)
            await asyncio.sleep(0.08)
            assert not future.done() and pool.pool is not None and pool.pending == 1
            release.set()
            assert await asyncio.wrap_future(future) == 19

            def fail():
                raise ValueError("Expected test failure")

            with pytest.raises(ValueError, match="Expected test failure"):
                await asyncio.wrap_future(pool.submit(fail))
            for _ in range(100):
                if pool.pool is None:
                    break
                await asyncio.sleep(0.01)
            assert pool.pool is None and pool.pending == 0
        finally:
            release.set()
            pool.shutdown(wait=True)

    asyncio.run(exercise())


def test_finished_burst_releases_threads_before_idle_timer():
    async def exercise():
        pool = RequestExecutor(asyncio.get_running_loop(), idle_seconds=60)
        barrier = threading.Barrier(6)
        try:
            futures = [pool.submit(lambda: barrier.wait(timeout=3)) for _ in range(6)]
            await asyncio.gather(*(asyncio.wrap_future(f) for f in futures))
            for _ in range(100):
                if pool.pool is None and all(not t.is_alive() for p in pool.retired for t in p._threads):
                    break
                await asyncio.sleep(0.005)
            assert pool.pool is None and pool.retired
            assert all(not t.is_alive() for p in pool.retired for t in p._threads)
            assert pool.idle is not None
            assert await asyncio.wrap_future(pool.submit(lambda: 23)) == 23
        finally:
            pool.shutdown(wait=True)

    asyncio.run(exercise())


def test_regular_heartbeats_do_not_accumulate_finished_pools():
    async def exercise():
        pool = RequestExecutor(asyncio.get_running_loop(), idle_seconds=60)
        try:
            for _ in range(6):
                assert await asyncio.wrap_future(pool.submit(lambda: 7)) == 7
                for _ in range(100):
                    if pool.pool is None and all(not t.is_alive() for p in pool.retired for t in p._threads):
                        break
                    await asyncio.sleep(0.005)
            assert len(pool.retired) <= 1
        finally:
            pool.shutdown(wait=True)

    asyncio.run(exercise())
