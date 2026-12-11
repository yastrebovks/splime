"""Adapter tests assert terminal completion, not a 20-second machine-speed SLA."""

import threading
from types import SimpleNamespace
from tests.daemon.test_runtime_port_adapters_local import _RuntimeDaemon


def test_adapter_wait_uses_terminal_event_when_clock_advances(monkeypatch):
    state = {"id": "case", "status": "running"}

    class Store:
        def get_run(self, key):
            return dict(state)

        def update_run(self, key, **changes):
            state.update(changes)
            return dict(state)

    store = Store()
    daemon = _RuntimeDaemon(SimpleNamespace(), store)
    # Simulate a scheduler delay beyond the old arbitrary 20s wall timer,
    # without slowing this semantic regression test down by 20 seconds.
    ticks = iter([0, 30, 31, 32, 33])
    monkeypatch.setattr("tests.daemon.test_runtime_port_adapters_local.time.monotonic", lambda: next(ticks, 34))
    thread = threading.Timer(0.05, lambda: store.update_run("case", status="succeeded"))
    thread.start()
    try:
        assert daemon.wait_run("case")["status"] == "succeeded"
    finally:
        thread.join()
