"""A maintenance wake must never invert the caller's Store → Agent lock order."""

from threading import Thread, Event, current_thread
from .test_local_python import python_service as python_service
from .test_stage2_b5 import question


def test_wait_monitor_releases_agent_when_an_outer_transaction_owns_store(python_service, monkeypatch):
    service = python_service.service
    agent = service.agents
    agent.stopping.set()
    agent.maintenance.set()
    agent.monitor.join(2)
    assert not agent.monitor.is_alive()
    question(service)
    attempted = Event()
    original = service.store._lock

    class TrackedStoreLock:
        def acquire(self, *args, **kwargs):
            if current_thread().name == "stage21-monitor-probe":
                attempted.set()
            return original.acquire(*args, **kwargs)

        def release(self):
            original.release()

        def __enter__(self):
            self.acquire()
            return self

        def __exit__(self, *args):
            self.release()

    monkeypatch.setattr(service.store, "_lock", TrackedStoreLock())
    agent.stopping.clear()
    worker = None
    probe = None
    results = []

    def acquire_agent():
        acquired = agent.lock.acquire(timeout=0.3)
        results.append(acquired)
        if acquired:
            agent.lock.release()

    try:
        with agent.transaction():
            worker = Thread(target=agent._expire_waiting, name="stage21-monitor-probe", daemon=True)
            worker.start()
            agent.monitor = worker
            assert attempted.wait(2), "Monitor never attempted the held store lock"
            probe = Thread(target=acquire_agent, daemon=True)
            probe.start()
            probe.join(1)
            assert results == [True], "Maintenance held Agent while blocking on an outer Store transaction"
    finally:
        agent.stopping.set()
        agent.maintenance.set()
        if worker:
            worker.join(2)
            assert not worker.is_alive()
        if probe:
            probe.join(1)
            assert not probe.is_alive()
