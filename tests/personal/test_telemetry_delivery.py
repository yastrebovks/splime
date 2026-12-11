"""Client transport unit tests. Fake HTTP responses are not DB acceptance."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from uuid import uuid4

import pytest

from spl.personal.database import Database
from spl.personal.telemetry import Telemetry
from spl.personal.telemetry_delivery import (
    DeliveryError,
    _acknowledge,
    _once,
    call,
    collector_origin,
    connect,
    deliver,
    manage,
    synchronize_policy,
)
from spl.personal.validation import new_id
from spl.personal.local_python.service import PythonFailure
from spl.telemetry_contract import CAPABILITIES, CONTRACT, canonical_event


class UnitCollector:
    def __init__(self):
        self.calls = []
        self.remote = None
        self.receipts = {}
        self.fail_after_commit = False
        self.event_error = None
        self.before_event_ack = None
        self.reject = None

    def __call__(self, origin, path, body=None, token=None, account=None, *, credential_kind=None):
        self.calls.append((origin, path, copy.deepcopy(body), token, account, credential_kind))
        if path == "":
            return {"contract": CONTRACT, "schema_versions": [1], "capabilities": CAPABILITIES}
        if path == "/installations":
            self.remote = {"privacy_revision": 1, "privacy_epoch": body["privacy_epoch"], "enabled": True}
            return {**self.remote, "upload_credential": "u" * 64, "management_credential": "m" * 64}
        if path == "/privacy":
            if body is None:
                return copy.deepcopy(self.remote)
            if body["expected_revision"] != self.remote["privacy_revision"]:
                raise DeliveryError("privacy_conflict", retryable=False)
            self.remote = {
                "privacy_revision": self.remote["privacy_revision"] + 1,
                "privacy_epoch": body["privacy_epoch"],
                "enabled": body["enabled"],
            }
            return copy.deepcopy(self.remote)
        if path == "/lease":
            assert body["privacy_revision"] == self.remote["privacy_revision"]
            return {"lease_id": str(uuid4())}
        if path == "/lease/release":
            return {"released": True}
        if path == "/events":
            assert token == "u" * 64
            if self.event_error:
                raise self.event_error
            if self.before_event_ack:
                callback, self.before_event_ack = self.before_event_ack, None
                callback()
            ack = {"accepted": [], "replayed": [], "rejected": []}
            for event in body["events"]:
                if self.reject:
                    ack["rejected"].append({"event_id": event["event_id"], "code": self.reject})
                    continue
                key = (event["installation_id"], event["producer_incarnation_id"], event["sequence"])
                encoded = canonical_event(event)
                if key in self.receipts:
                    assert self.receipts[key] == encoded
                    ack["replayed"].append(event["event_id"])
                else:
                    self.receipts[key] = encoded
                    ack["accepted"].append(event["event_id"])
            if self.fail_after_commit:
                self.fail_after_commit = False
                raise DeliveryError("offline")
            return ack
        if path == "/export":
            assert token == "m" * 64 and credential_kind == "management"
            return {"events": [], "next_cursor": {"received_at": "2026-12-09T00:00:00Z", "event_id": str(uuid4())}}
        if path == "/claims/challenge":
            return {"nonce": "n" * 32, "installation_id": body.get("installation_id")}
        if path == "/claims":
            assert body["nonce"] == "n" * 32 and body["account_capability"] == "signed-account-capability"
            return {
                "binding_id": "b",
                "binding": {"binding_id": "b", "issuer": "registered", "subject": "A"},
                "binding_revision": 1,
            }
        if path == "/unlink":
            assert account == "signed-account-capability"
            return {"binding_revision": 2, "linked": False}
        raise AssertionError(path)


def test_packaged_official_default_delivers_only_committed_work(tmp_path, monkeypatch):
    monkeypatch.delenv("SPL_PERSONAL_COLLECTOR_ORIGIN", raising=False)
    db = Database(tmp_path.resolve() / "official-home", *[new_id() for _ in range(3)], reserve_bytes=0)
    fake = UnitCollector()
    telemetry = Telemetry(db, ledger_root=tmp_path.resolve() / "ledger", transport=fake)
    try:
        initial = telemetry.status()
        assert initial["collector_origin"] == "https://splime.io"
        assert initial["enabled"] and not initial["explicit"] and initial["notice_pending"]
        assert telemetry.worker is None and fake.calls == []
        telemetry.record("personal_started", "official-default-test", {"startup": "successful"})
        assert telemetry.worker is not None
        telemetry.worker.join(timeout=3)
        assert not telemetry.worker.is_alive()
        assert telemetry.status()["delivery"]["pending_count"] == 0
        assert telemetry.status()["delivery"]["state"] == "up_to_date"
        assert len(fake.receipts) == 1
        assert all(row[0] == "https://splime.io" for row in fake.calls)
        from spl.personal import telemetry as module

        release = json.loads(Path(module.__file__).with_name("release-config.json").read_text())
        events = next(row[2]["events"] for row in fake.calls if row[1] == "/events")
        assert events[0]["app_version"] == release["version"]
    finally:
        telemetry.close()
        db.close()


@pytest.mark.parametrize(
    "override,origin,state",
    [
        ("off", None, "not_configured"),
        ("https://private.example/", "https://private.example", "pending"),
        ("http://127.0.0.1:9890", "http://127.0.0.1:9890", "pending"),
    ],
)
def test_initial_collector_override_is_transport_configuration(tmp_path, monkeypatch, override, origin, state):
    monkeypatch.setenv("SPL_PERSONAL_COLLECTOR_ORIGIN", override)
    db = Database(tmp_path.resolve() / "home", *[new_id() for _ in range(3)], reserve_bytes=0)
    telemetry = Telemetry(db, ledger_root=tmp_path.resolve() / "ledger", transport=UnitCollector())
    try:
        actual = telemetry.status()
        assert actual["collector_origin"] == origin and actual["delivery"]["state"] == state
        assert actual["enabled"] and not actual["explicit"] and actual["revision"] == 1
        assert telemetry.worker is None and not telemetry.credentials
    finally:
        telemetry.close()
        db.close()


@pytest.mark.parametrize(
    "origin",
    [
        "",
        "OFF",
        "http://remote.example",
        "https://example.test/path",
        "https://user:password@example.test",
        "https://example.test/?token=x",
    ],
)
def test_invalid_initial_collector_fails_before_state_creation(tmp_path, monkeypatch, origin):
    monkeypatch.setenv("SPL_PERSONAL_COLLECTOR_ORIGIN", origin)
    db = Database(tmp_path.resolve() / "home", *[new_id() for _ in range(3)], reserve_bytes=0)
    try:
        with pytest.raises(PythonFailure, match="invalid_collector"):
            Telemetry(db, ledger_root=tmp_path.resolve() / "ledger", transport=UnitCollector())
        with db.transaction() as connection:
            assert connection.execute("SELECT count(*) FROM telemetry_state").fetchone()[0] == 0
    finally:
        db.close()


@pytest.mark.parametrize(
    "origin,enabled,explicit",
    [(None, True, False), ("https://private.example", True, True), ("https://splime.io", False, True)],
)
def test_release_default_and_environment_never_reconfigure_existing_home(
    tmp_path, monkeypatch, origin, enabled, explicit
):
    from spl.personal.telemetry import private_json

    monkeypatch.setenv("SPL_PERSONAL_COLLECTOR_ORIGIN", "off")
    db = Database(tmp_path.resolve() / "existing-home", *[new_id() for _ in range(3)], reserve_bytes=0)
    ledger = tmp_path.resolve() / "ledger"
    telemetry = Telemetry(db, ledger_root=ledger, transport=UnitCollector())
    with db.transaction() as connection:
        saved = telemetry._read(connection)
        saved.update(
            collector_origin=origin,
            enabled=enabled,
            explicit=explicit,
            delivery_state="pending" if enabled and origin else "not_configured" if enabled else "disabled",
        )
        telemetry._write(connection, saved)
    credentials = {"collector_origin": origin, "management_credential": "m" * 64} if origin else {}
    private_json(telemetry.secrets_path, credentials)
    telemetry.close()
    monkeypatch.setenv("SPL_PERSONAL_COLLECTOR_ORIGIN", "invalid existing-home override must be ignored")
    restarted = Telemetry(db, ledger_root=ledger, transport=UnitCollector())
    try:
        with db.transaction() as connection:
            assert restarted._read(connection) == saved
        assert restarted.credentials == credentials and restarted.worker is None
    finally:
        restarted.close()
        db.close()


@pytest.fixture
def env(tmp_path, monkeypatch):
    db = Database(tmp_path.resolve() / "home", *[new_id() for _ in range(3)], reserve_bytes=0)
    fake = UnitCollector()
    telemetry = Telemetry(db, ledger_root=tmp_path.resolve() / "ledger", transport=fake)
    monkeypatch.setattr(telemetry, "kick", lambda **kwargs: None)
    with db.transaction() as connection:
        state = telemetry._read(connection)
        state["collector_origin"] = "https://collector.example"
        telemetry._write(connection, state)
    yield db, telemetry, fake
    telemetry.close()
    db.close()


def pending(t):
    return t.status()["delivery"]["pending_count"]


def test_only_durable_ack_dequeues_and_lost_ack_replays(env):
    db, t, fake = env
    t.record("personal_started", "session", {"startup": "successful"})
    fake.fail_after_commit = True
    with pytest.raises(DeliveryError, match="offline"):
        _once(t)
    assert pending(t) == 1 and len(fake.receipts) == 1
    _once(t)
    assert pending(t) == 0 and len(fake.receipts) == 1
    assert any(path == "/lease/release" for _, path, *_ in fake.calls)
    assert t.in_flight is False


def test_ack_foreign_duplicate_or_malformed_is_never_partial_commit(env):
    db, t, fake = env
    t.record("personal_started", "session", {"startup": "successful"})
    event = t.preview()["events"][0]
    for ack in (
        {"accepted": [event["event_id"], str(uuid4())], "replayed": [], "rejected": []},
        {"accepted": [event["event_id"]], "replayed": [event["event_id"]], "rejected": []},
        {"accepted": [], "replayed": [], "rejected": [{"event_id": event["event_id"], "code": "arbitrary secret"}]},
    ):
        with pytest.raises(DeliveryError, match="invalid_response"):
            _acknowledge(t, [event], ack)
        assert pending(t) == 1


def test_permanent_rejection_dequeues_with_explicit_gap(env):
    db, t, fake = env
    t.record("personal_started", "session", {"startup": "successful"})
    fake.reject = "public_identity_unregistered"
    deliver(t)
    assert pending(t) == 0
    assert next(g for g in t.status()["gaps"] if g["reason"] == "collector_public_identity_unregistered")["count"] == 1
    assert sum(path == "/events" for _, path, *_ in fake.calls) == 1


def test_remote_off_wins_over_restored_on_and_explicit_future_on_can_reenable(env):
    db, t, fake = env
    t.record("personal_started", "old", {"startup": "successful"})
    connect(t)
    fake.remote.update(enabled=False, privacy_revision=2)
    synchronize_policy(t)
    assert t.status()["enabled"] is False and pending(t) == 0
    assert not any(path == "/privacy" and body and body.get("enabled") for _, path, body, *_ in fake.calls)
    current_revision = t.status()["revision"]
    t.privacy({"enabled": True, "expected_revision": current_revision})
    synchronize_policy(t)
    assert t.status()["enabled"] and fake.remote["enabled"]
    assert fake.remote["privacy_revision"] == 3


def test_off_during_active_batch_preserves_real_boundary_and_clears_queue(env):
    db, t, fake = env
    t.record("personal_started", "session", {"startup": "successful"})
    observed = []

    def off():
        observed.append(t.in_flight)
        t.privacy({"enabled": False, "expected_revision": t.status()["revision"]})

    fake.before_event_ack = off
    deliver(t)
    assert observed == [True] and not t.status()["enabled"] and pending(t) == 0
    assert fake.remote["enabled"] is False
    assert t.status()["delivery"]["state"] == "disabled"
    assert len(fake.receipts) == 1  # Already-sent request may be committed; not retroactively cancelled.
    assert t.in_flight is False


def test_429_uses_bounded_wait_and_shutdown_does_not_retry_busy(env):
    db, t, fake = env
    t.record("personal_started", "session", {"startup": "successful"})
    fake.event_error = DeliveryError("rate_limited", retry_after=60)

    class StopOnWait:
        def __init__(self):
            self.waits = []

        def wait(self, seconds):
            self.waits.append(seconds)
            t.stop.set()

        def clear(self):
            pass

        def set(self):
            pass

    wake = t.delivery_wakeup = StopOnWait()
    deliver(t)
    assert pending(t) == 1
    assert len(wake.waits) == 1 and 0 < wake.waits[0] <= 60
    assert sum(path == "/events" for _, path, *_ in fake.calls) == 1
    assert t.status()["delivery"]["state"] == "retrying"


def test_credential_is_pinned_to_collector_and_management_scope_explicit(env):
    db, t, fake = env
    connect(t)
    result = manage(t, {"action": "export"})
    assert result["next_cursor"] is not None  # Explicit page, never called complete export.
    with db.transaction() as connection:
        state = t._read(connection)
        state["collector_origin"] = "https://other.example"
        t._write(connection, state)
    previous = len(fake.calls)
    with pytest.raises(DeliveryError, match="credential_origin_mismatch"):
        call(t, "/events", {}, t.credentials["upload_credential"])
    assert len(fake.calls) == previous


def test_claim_and_unlink_use_separate_account_proof(env):
    db, t, fake = env
    manage(t, {"action": "claim", "nonce": "n" * 32, "capability": "signed-account-capability"})
    assert t.status()["association"]["state"] == "linked"
    assert t.status()["association"]["binding"]["subject"] == "A"
    manage(t, {"action": "unlink", "capability": "signed-account-capability"})
    assert t.status()["association"]["state"] == "anonymous"
    assert t.status()["association"]["revision"] == 2


@pytest.mark.parametrize(
    "origin",
    [
        "http://remote.example",
        "https://user:secret@collector.example",
        "https://collector.example/path",
        "https://collector.example?token=secret",
        "https://collector.example:bad",
    ],
)
def test_collector_origin_does_not_embed_credentials_or_private_query(origin):
    with pytest.raises(PythonFailure, match="invalid_collector"):
        collector_origin(origin)


def test_permanent_batch_failure_requires_explicit_retry(env):
    db, t, fake = env
    t.record("personal_started", "session", {"startup": "successful"})
    fake.event_error = DeliveryError("invalid_schema", retryable=False)
    deliver(t)
    before = len(fake.calls)
    assert t.status()["delivery"]["state"] == "needs_attention" and pending(t) == 1
    t.record("personal_started", "another-session", {"startup": "successful"})
    deliver(t)
    assert len(fake.calls) == before and pending(t) == 2
    fake.event_error = None
    deliver(t, policy=True)
    assert pending(t) == 0


def test_real_http_transport_does_not_forward_credentials_on_redirect():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    from spl.personal.telemetry_delivery import request

    visited = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            visited.append((self.path, self.headers.get("Authorization")))
            self.send_response(307)
            self.send_header("Location", "/must-not-follow?secret=CANARY")
            self.end_headers()

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(DeliveryError, match="collector_rejected"):
            request(f"http://127.0.0.1:{server.server_port}", "", token="PRIVATE-CREDENTIAL")
        assert visited == [("/telemetry/v1", "Bearer PRIVATE-CREDENTIAL")]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_shutdown_late_ack_and_final_release_never_touch_closed_store(env):
    import sqlite3
    import threading

    db, t, fake = env
    t.record("personal_started", "session", {"startup": "successful"})
    entered, response = threading.Event(), threading.Event()

    def block():
        entered.set()
        assert response.wait(2)

    fake.before_event_ack = block
    worker = threading.Thread(target=deliver, args=(t,), daemon=True)
    t.worker = worker
    worker.start()
    assert entered.wait(2)
    # Simulate the join deadline ending while a network call is still returning.
    with t.lock:
        t.stop.set()
        t.delivery_wakeup.set()
    db.close()
    response.set()
    worker.join(timeout=2)
    assert not worker.is_alive()
    assert t.in_flight is False
    assert any(path == "/lease/release" for _, path, *_ in fake.calls)
    with sqlite3.connect(db.home / "personal.sqlite3") as connection:
        assert connection.execute("SELECT count(*) FROM telemetry_outbox").fetchone()[0] == 1


def test_shutdown_after_lease_acceptance_releases_without_starting_batch(env):
    db, t, fake = env
    t.record("personal_started", "session", {"startup": "successful"})
    base = t.transport

    def transport(origin, path, body=None, token=None, account=None, **kwargs):
        result = base(origin, path, body, token, account, **kwargs)
        if path == "/lease":
            with t.lock:
                t.stop.set()
        return result

    t.transport = transport
    deliver(t)
    assert not any(path == "/events" for _, path, *_ in fake.calls)
    assert any(path == "/lease/release" for _, path, *_ in fake.calls)


def test_startup_durable_off_saved_remote_on_syncs_once_then_stays_idle(env, monkeypatch):
    from spl.personal.telemetry import Telemetry

    db, old, fake = env
    connect(old)
    old.privacy({"enabled": False, "expected_revision": old.status()["revision"]})
    assert old.credentials["enabled"] is True  # Remote policy has not been contacted yet.
    old.close()
    restored = Telemetry(db, ledger_root=old.ledger_root, transport=fake)
    kicks = []
    monkeypatch.setattr(restored, "kick", lambda **kwargs: kicks.append(kwargs))
    try:
        restored.startup_policy_sync()
        restored.startup_policy_sync()
        assert kicks == [{"policy": True}]
        deliver(restored, policy=True)
        assert not fake.remote["enabled"] and restored.status()["delivery"]["pending_count"] == 0
        before = len(fake.calls)
        deliver(restored)
        assert len(fake.calls) == before
        assert not any(path == "/events" for _, path, *_ in fake.calls)
    finally:
        restored.close()


def test_discovery_only_collector_is_unavailable_without_provisioning(env):
    db, t, fake = env
    base = t.transport

    def unavailable(origin, path, body=None, token=None, account=None, **kwargs):
        if path == "":
            return {
                "contract": CONTRACT,
                "schema_versions": [1],
                "capabilities": [],
                "storage": {"configured": False, "status": "unavailable", "reason": "collector_dsn_required"},
            }
        return base(origin, path, body, token, account, **kwargs)

    t.transport = unavailable
    with pytest.raises(DeliveryError, match="collector_unavailable") as error:
        connect(t)
    assert error.value.retryable is True and not t.credentials
    assert not fake.calls
