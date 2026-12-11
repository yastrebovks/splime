"""Publish waits for its own acknowledgement and times out without replaying."""

from unittest.mock import Mock
from spl.daemon.server import DaemonRuntime
from spl.daemon.store import RegistryStore


def test_exact_receipt_required_and_timeout_never_republishes(tmp_path):
    store = RegistryStore(tmp_path)
    store.save_server_connection(
        server_url="http://127.0.0.1:1",
        token="machine-synthetic",
        user_token="user-synthetic",
        connection=dict(
            id="connection-a",
            owner_id="owner",
            subject_type="machine",
            subject_id="machine",
            machine_id="machine",
            display_name="Machine",
            capabilities={},
            status="connected",
            heartbeat_interval_seconds=60,
        ),
        heartbeat_interval_seconds=60,
    )
    runtime = DaemonRuntime(store, heartbeat_service=Mock())
    try:
        wanted = store.enqueue_sync_event("object_version", {"name": "wanted"})
        unrelated = store.enqueue_sync_event("object_version", {"name": "unrelated"})
        store.mark_sync_event_sent(unrelated["id"])
        timed = runtime.confirm_object_publication(wanted, timeout_seconds=0.01)
        assert timed == dict(confirmed=False, code="publication_confirmation_timeout", event_id=wanted["id"])
        assert store.get_sync_event(wanted["id"])["status"] == "pending"
        store.mark_sync_event_sent(wanted["id"])
        assert runtime.confirm_object_publication(wanted, timeout_seconds=0.01) == dict(
            confirmed=True, event_id=wanted["id"]
        )
        failed = store.enqueue_sync_event("object_version", {"name": "rejected"})
        store.mark_sync_event_failed(failed["id"], "synthetic rejection", retryable=False)
        assert runtime.confirm_object_publication(failed, timeout_seconds=0.01)["code"] == "publication_rejected"
        assert store._conn.execute("SELECT count(*) FROM sync_events").fetchone()[0] == 3
    finally:
        runtime.shutdown()
        store.close()
