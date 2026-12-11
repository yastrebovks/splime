"""Completed request bookkeeping retires only with positive lifecycle proof."""

import json
from threading import Event, Thread

from .test_generation_history_memory import runtime
from .test_local_python import python_service as python_service
from .test_stage2_b3_wire import native_wire as native_wire


def owner(tmp_path):
    r = runtime(tmp_path)
    r.threads = {}
    r.cancels = {}
    r.guards = {}
    return r


def saved(r, entity, *, confirmed=True, state="succeeded"):
    record = {
        "id": entity,
        "profile_id": "exact-profile",
        "state": state,
        "request_end_confirmed": confirmed,
        "text": "Exact response " + entity,
        "model_identity": {"status": "recorded", "revision": "immutable"},
    }
    r.generations[entity] = record
    r._generation(entity)
    return record


def dead_thread():
    thread = Thread(target=lambda: None)
    thread.start()
    thread.join(2)
    assert not thread.is_alive()
    return thread


def test_dead_confirmed_request_retires_bookkeeping_without_losing_public_history(tmp_path):
    r = owner(tmp_path)
    expected = saved(r, "ended")
    r.threads["ended"] = dead_thread()
    r.cancels["ended"] = Event()
    assert r.generation("ended") == expected
    assert not r.threads and not r.cancels
    assert r.cancel("ended") == expected
    assert json.loads((tmp_path / "generation-ended.json").read_text()) == expected
    assert r.generations["ended"]["request_end_confirmed"]


def test_positive_end_does_not_retire_a_still_alive_request_thread(tmp_path):
    r = owner(tmp_path)
    expected = saved(r, "alive")
    release = Event()
    thread = Thread(target=release.wait)
    r.threads["alive"] = thread
    r.cancels["alive"] = Event()
    thread.start()
    try:
        assert r.generation("alive") == expected
        assert r.threads["alive"] is thread and "alive" in r.cancels
    finally:
        release.set()
        thread.join(2)
    assert r.generation("alive") == expected
    assert not r.threads and not r.cancels


def test_dead_unknown_end_keeps_cancellation_and_resource_reservation(tmp_path):
    r = owner(tmp_path)
    expected = saved(r, "unknown", confirmed=False, state="unknown")
    r.threads["unknown"] = dead_thread()
    r.cancels["unknown"] = Event()
    r.loaded = {"state": "unknown", "memory_bytes": 3 << 30, "threads": 2}
    r.slots = []
    reservation = r.reservation()
    assert r.generation("unknown") == expected
    assert "unknown" in r.threads and "unknown" in r.cancels
    assert r.reservation() == reservation == {"memory_bytes": 3 << 30, "cpu_millicores": 2000, "processes": 2}


def test_missing_thread_is_not_positive_proof_to_retire_cancellation(tmp_path):
    r = owner(tmp_path)
    expected = saved(r, "unobserved")
    cancel = Event()
    r.cancels["unobserved"] = cancel
    assert r.generation("unobserved") == expected
    assert r.cancels["unobserved"] is cancel


def test_new_accept_retires_prior_dead_requests_without_a_history_poll(native_wire):
    ai, wire = native_wire
    previous = []
    for i in range(6):
        entity = "previous-" + str(i)
        expected = saved(ai, entity)
        ai.threads[entity] = dead_thread()
        ai.cancels[entity] = Event()
        previous.append((entity, expected))

        # Accept's callback runs before the newly accepted worker exists.
        def accepted(record):
            assert all(entity not in ai.threads and entity not in ai.cancels for entity, _ in previous)

        current = ai.chat(
            {
                "profile_id": "qwen3.5-4b",
                "session_id": "registry-fixture",
                "messages": [{"role": "user", "content": "A note"}],
                "tools": [],
                "max_tokens": 32,
                "cache": False,
            },
            on_accepted=accepted,
        )
        thread = ai.threads.get(current["id"])
        if thread:
            thread.join(3)
            assert not thread.is_alive()
        assert ai.generation(current["id"])["request_end_confirmed"]
        assert not ai.threads and not ai.cancels
    assert len(wire["requests"]) == 6
    for entity, expected in previous:
        assert ai.generation(entity) == expected


def unloadable(r):
    r.server = r.loaded = None
    r.last_runtime = {}
    r.bound_profile = None
    r.leases = []
    r.slots = []
    r._checkpoint = lambda: None
    r._runtime_view = lambda: {"exit_confirmed": True}


def test_positive_unload_retires_dead_confirmed_but_keeps_unknown_request(tmp_path):
    r = owner(tmp_path)
    unloadable(r)
    for entity, confirmed in [("ended", True), ("unknown", False)]:
        saved(r, entity, confirmed=confirmed, state="succeeded" if confirmed else "unknown")
        r.threads[entity] = dead_thread()
        r.cancels[entity] = Event()
    with r.lock:
        assert r._unload()["exit_confirmed"]
    assert set(r.threads) == set(r.cancels) == {"unknown"}


def test_shutdown_uses_stable_snapshots_when_explicit_read_retires_requests(tmp_path):
    r = owner(tmp_path)
    unloadable(r)
    expected = saved(r, "ended")

    class ReadOnCancel(Event):
        def set(self):
            super().set()
            assert r.generation("ended") == expected

    r.threads["ended"] = dead_thread()
    r.cancels["ended"] = ReadOnCancel()
    r.stopping = Event()
    r.maintenance = Event()
    r.pause = lambda: None
    r.download_thread = r.watcher = None
    r.close()
    assert not r.threads and not r.cancels


def test_shutdown_joins_workers_outside_owner_lock_and_preserves_their_end(tmp_path):
    r = owner(tmp_path)
    unloadable(r)
    saved(r, "active", confirmed=False, state="generating")
    cancel = Event()
    r.cancels["active"] = cancel

    def finish():
        assert cancel.wait(2)
        with r.lock:
            r._generation("active", state="succeeded", request_end_confirmed=True)

    thread = Thread(target=finish)
    r.threads["active"] = thread
    thread.start()
    r.stopping = Event()
    r.maintenance = Event()
    r.pause = lambda: None
    r.download_thread = r.watcher = None
    r.close()
    assert not thread.is_alive() and not r.threads and not r.cancels
    assert r.generation("active")["request_end_confirmed"]
