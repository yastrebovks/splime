"""Bounded optional collector transport; no redirects, idle probes or content logs.

The tests inject a transport only to exercise client failure boundaries. Production
always uses the independent HTTP collector and its durable PostgreSQL ACK.
"""

from __future__ import annotations

import json
import random
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from threading import Event
from contextlib import contextmanager
from uuid import UUID
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

from spl.telemetry_contract import CONTRACT, MAX_BATCH_BYTES, MAX_BATCH_EVENTS
from .database import decode
from .local_python.service import PythonFailure

CODES = frozenset(
    {
        "privacy_conflict",
        "privacy_fence",
        "lease_expired",
        "incarnation_closed",
        "producer_collision",
        "invalid_schema",
        "invalid_batch",
        "invalid_identifier",
        "expired",
        "identity_conflict",
        "identity_fence",
        "public_identity_unregistered",
        "credential_denied",
        "scope_denied",
        "installation_exists",
        "binding_conflict",
        "challenge_expired",
        "account_period_denied",
        "claim_proof_mismatch",
        "new_privacy_epoch_required",
        "historical_scope_conflict",
        "historical_scope_outside_retained_raw",
        "rate_limited",
        "postgres_driver_unavailable",
        "collector_storage_unavailable",
        "collector_timeout",
        "collector_busy",
        "collector_dsn_required",
        "origin_denied",
        "json_required",
        "request_too_large",
    }
)
PERMANENT_EVENTS = frozenset(
    {
        "invalid_schema",
        "public_identity_unregistered",
        "expired",
        "identity_conflict",
        "identity_fence",
        "erased",
        "conflict",
    }
)


class DeliveryStopped(Exception):
    """Internal shutdown fence; no database/error-state writes after stop."""


@contextmanager
def _transaction(t):
    # Telemetry.close sets stop while holding this same lock. A socket may
    # finish later, but it cannot enter a transaction after the store can close.
    with t.lock:
        if t.stop.is_set():
            raise DeliveryStopped()
        with t.store.transaction() as connection:
            yield connection


class DeliveryError(Exception):
    def __init__(self, code, *, retryable=True, retry_after=None, current=None):
        super().__init__(code)
        self.code, self.retryable, self.retry_after, self.current = code, retryable, retry_after, current


def collector_origin(value):
    if not isinstance(value, str) or len(value) > 2048:
        raise PythonFailure("invalid_collector", 422, "Use an HTTPS collector origin, or a loopback test service.")
    try:
        parsed = urlsplit(value)
        parsed.port
    except ValueError:
        raise PythonFailure("invalid_collector", 422, "Use a valid collector origin.") from None
    if (
        parsed.scheme not in ("https", "http")
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
    ):
        raise PythonFailure("invalid_collector", 422, "Use an origin without credentials, paths or query parameters.")
    if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise PythonFailure("invalid_collector", 422, "Remote collector connections require HTTPS.")
    return value.rstrip("/")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _retry_after(value):
    try:
        delay = int(value)
    except (ValueError, TypeError):
        try:
            delay = (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return None
    return min(21600, max(5, delay))


def request(origin, path, body=None, token=None, account_capability=None, *, credential_kind=None, timeout=3):
    origin = collector_origin(origin)
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    if account_capability:
        headers["X-Account-Capability"] = account_capability
    if credential_kind:
        headers["X-Credential-Kind"] = credential_kind
    payload = json.dumps(body, allow_nan=False, separators=(",", ":")).encode() if body is not None else None
    if payload is not None and len(payload) > MAX_BATCH_BYTES:
        raise DeliveryError("batch_limit", retryable=False)
    req = Request(
        origin + "/telemetry/v1" + path, data=payload, headers=headers, method="POST" if payload is not None else "GET"
    )
    limit = 16 * 2**20 if path == "/export" else 2**20
    try:
        with build_opener(NoRedirect).open(req, timeout=timeout) as response:
            data = response.read(limit + 1)
            if len(data) > limit:
                raise DeliveryError("response_limit", retryable=False)
            value = json.loads(data)
            if not isinstance(value, dict):
                raise DeliveryError("invalid_response", retryable=False)
            return value
    except HTTPError as exc:
        try:
            value = json.loads(exc.read(4096))
        except (ValueError, OSError):
            value = {}
        finally:
            exc.close()
        error = value.get("error") if isinstance(value, dict) else None
        reason = error.get("code") if isinstance(error, dict) else None
        if not isinstance(reason, str) or reason not in CODES:
            reason = "rate_limited" if exc.code == 429 else "collector_rejected"
        raise DeliveryError(
            reason,
            retryable=exc.code >= 500 or exc.code == 429,
            retry_after=_retry_after(exc.headers.get("Retry-After")),
        ) from None
    except (URLError, TimeoutError, OSError):
        raise DeliveryError("offline") from None
    except (ValueError, TypeError, RecursionError):
        raise DeliveryError("invalid_response", retryable=False) from None


def _save_credentials(t):
    from .telemetry import private_json

    private_json(t.secrets_path, t.credentials)


def _state(t):
    with _transaction(t) as connection:
        return t._read(connection)


def call(
    t, path, body=None, token=None, account_capability=None, *, credential_kind=None, allow_stopped_response=False
):
    state = _state(t)
    origin = state["collector_origin"]
    if not origin:
        raise DeliveryError("not_configured", retryable=False)
    origin = collector_origin(origin)
    pinned = t.credentials.get("collector_origin")
    if token and pinned and pinned != origin:
        raise DeliveryError("credential_origin_mismatch", retryable=False)
    if t.stop.is_set():
        raise DeliveryStopped()
    if t.transport:
        if credential_kind:
            result = t.transport(origin, path, body, token, account_capability, credential_kind=credential_kind)
        else:
            result = t.transport(origin, path, body, token, account_capability)
    else:
        result = request(origin, path, body, token, account_capability, credential_kind=credential_kind)
    if t.stop.is_set() and not allow_stopped_response:
        raise DeliveryStopped()
    return result


def _valid_uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def _valid_policy(value):
    return (
        isinstance(value, dict)
        and type(value.get("privacy_revision")) is int
        and value["privacy_revision"] > 0
        and type(value.get("enabled")) is bool
        and _valid_uuid(value.get("privacy_epoch"))
    )


def connect(t, *, management=False):
    state = _state(t)
    if not state["enabled"] and not t.credentials and not management:
        return
    discovery = call(t, "")
    if (
        isinstance(discovery, dict)
        and isinstance(discovery.get("storage"), dict)
        and discovery["storage"].get("status") == "unavailable"
    ):
        raise DeliveryError("collector_unavailable")
    if (
        not isinstance(discovery, dict)
        or discovery.get("contract") != CONTRACT
        or not isinstance(discovery.get("schema_versions"), list)
        or 1 not in discovery["schema_versions"]
        or not isinstance(discovery.get("capabilities"), list)
        or "spl.personal_telemetry.ingest.v1" not in discovery["capabilities"]
    ):
        raise DeliveryError("unsupported_schema", retryable=False)
    if not t.credentials:
        result = call(
            t,
            "/installations",
            {
                "installation_id": state["telemetry_installation_id"],
                "producer_incarnation_id": state["producer_incarnation_id"],
                "privacy_epoch": state["privacy_epoch"],
            },
        )
        needed = {"upload_credential", "management_credential", "privacy_revision", "privacy_epoch", "enabled"}
        if (
            not isinstance(result, dict)
            or not needed <= result.keys()
            or not _valid_policy(result)
            or result["upload_credential"] == result["management_credential"]
            or any(
                not isinstance(result[k], str) or not 32 <= len(result[k]) <= 200
                for k in ("upload_credential", "management_credential")
            )
        ):
            raise DeliveryError("invalid_response", retryable=False)
        with t.lock:
            current = _state(t)
            if (current["telemetry_installation_id"], current["collector_origin"]) != (
                state["telemetry_installation_id"],
                state["collector_origin"],
            ):
                raise DeliveryError("identity_changed", retryable=False)
            t.credentials = {key: result[key] for key in needed}
            t.credentials.update(collector_origin=state["collector_origin"], local_policy_revision=state["revision"])
            _save_credentials(t)
    if management and not state["enabled"] and t.credentials.get("enabled"):
        synchronize_policy(t)


def _adopt_off(t, remote, reason):
    from .telemetry import private_json

    with t.lock, t.store.transaction() as connection:
        state = t._read(connection)
        state.update(
            enabled=False,
            explicit=True,
            notice_pending=False,
            revision=state["revision"] + 1,
            privacy_epoch=remote["privacy_epoch"],
            delivery_state="disabled",
            delivery_reason=reason,
            next_attempt_at=0,
        )
        connection.execute("DELETE FROM telemetry_outbox")
        try:
            private_json(
                t.ledger_root / (state["telemetry_installation_id"] + ".json"),
                {key: state[key] for key in ("enabled", "explicit", "revision", "privacy_epoch")},
            )
        except OSError:
            t.coverage_unknown = True
        t._write(connection, state)
        t.credentials.update(
            privacy_revision=remote["privacy_revision"],
            privacy_epoch=remote["privacy_epoch"],
            enabled=remote["enabled"],
            local_policy_revision=state["revision"],
        )
        _save_credentials(t)


def synchronize_policy(t):
    if not t.credentials:
        return
    state = _state(t)
    remote = call(t, "/privacy", token=t.credentials["upload_credential"])
    if not _valid_policy(remote):
        raise DeliveryError("invalid_response", retryable=False)
    known_remote = t.credentials.get("privacy_revision") == remote["privacy_revision"]
    explicit_future = bool(
        state["explicit"] and state["revision"] > t.credentials.get("local_policy_revision", state["revision"])
    )
    if (
        state["enabled"]
        and not remote["enabled"]
        and not (known_remote and not t.credentials.get("enabled") and explicit_future)
    ):
        _adopt_off(t, remote, "remote_off")
        return
    if state["enabled"] and not known_remote:
        _adopt_off(t, remote, "privacy_reconciliation_required")
        raise DeliveryError("privacy_reconciliation_required", retryable=False)
    mismatch = remote["enabled"] != state["enabled"] or remote["privacy_epoch"] != state["privacy_epoch"]
    if mismatch:
        result = call(
            t,
            "/privacy",
            {
                "expected_revision": remote["privacy_revision"],
                "enabled": state["enabled"],
                "privacy_epoch": state["privacy_epoch"],
                "explicit": state["explicit"],
            },
            t.credentials["upload_credential"],
        )
        if not _valid_policy(result):
            raise DeliveryError("invalid_response", retryable=False)
        remote = result
    with t.lock:
        t.credentials.update(
            privacy_revision=remote["privacy_revision"],
            privacy_epoch=remote["privacy_epoch"],
            enabled=remote["enabled"],
            local_policy_revision=state["revision"],
        )
        _save_credentials(t)


def _acknowledge(t, batch, ack):
    if not isinstance(ack, dict) or set(ack) != {"accepted", "replayed", "rejected"}:
        raise DeliveryError("invalid_response", retryable=False)
    accepted, replayed, rejected = (ack[key] for key in ("accepted", "replayed", "rejected"))
    if not all(isinstance(group, list) for group in (accepted, replayed, rejected)):
        raise DeliveryError("invalid_response", retryable=False)
    valid = {event["event_id"] for event in batch}
    ids = accepted + replayed
    if not all(isinstance(value, str) and value in valid for value in ids):
        raise DeliveryError("invalid_response", retryable=False)
    for item in rejected:
        if (
            not isinstance(item, dict)
            or set(item) != {"event_id", "code"}
            or not isinstance(item["event_id"], str)
            or item["event_id"] not in valid
            or not isinstance(item["code"], str)
            or item["code"] not in PERMANENT_EVENTS
        ):
            raise DeliveryError("invalid_response", retryable=False)
    all_ids = ids + [item["event_id"] for item in rejected]
    if len(all_ids) != len(set(all_ids)):
        raise DeliveryError("invalid_response", retryable=False)
    # Validate every receipt before touching the queue. An absent ID remains
    # pending; never infer acceptance from an HTTP200 or an incomplete response.
    with _transaction(t) as connection:
        for event_id in all_ids:
            connection.execute("DELETE FROM telemetry_outbox WHERE event_id=?", (event_id,))
        for item in rejected:
            t.gap(connection, "collector_" + item["code"])
        state = t._read(connection)
        state.update(
            last_success_at=time.time(),
            delivery_state="disabled"
            if not state["enabled"]
            else "up_to_date"
            if len(all_ids) == len(batch)
            else "pending",
            delivery_reason=None,
            failures=0,
            next_attempt_at=0,
        )
        t._write(connection, state)
    if len(all_ids) < len(batch):
        raise DeliveryError("incomplete_ack")


def _once(t):
    connect(t)
    synchronize_policy(t)
    lease = None
    lease_origin = lease_token = None
    try:
        for _ in range(8):
            if t.stop.is_set():
                return
            with _transaction(t) as connection:
                state = t._read(connection)
                if not state["enabled"] or state.get("fenced"):
                    return
                t.expire(connection)
                rows = connection.execute(
                    "SELECT body,bytes FROM telemetry_outbox ORDER BY sequence LIMIT ?", (MAX_BATCH_EVENTS,)
                ).fetchall()
            batch = []
            for row in rows:
                candidate = [*batch, decode(row["body"])]
                if (
                    len(
                        json.dumps(
                            {"lease_id": "0" * 36, "events": candidate}, allow_nan=False, separators=(",", ":")
                        ).encode()
                    )
                    > MAX_BATCH_BYTES
                ):
                    break
                batch = candidate
            if not batch:
                return
            if lease is None:
                lease_origin, lease_token = state["collector_origin"], t.credentials["upload_credential"]
                result = call(
                    t,
                    "/lease",
                    {
                        "producer_incarnation_id": state["producer_incarnation_id"],
                        "process_session_id": t.process_session_id,
                        "privacy_revision": t.credentials["privacy_revision"],
                        "privacy_epoch": state["privacy_epoch"],
                    },
                    lease_token,
                    allow_stopped_response=True,
                )
                if not isinstance(result, dict) or not _valid_uuid(result.get("lease_id")):
                    raise DeliveryError("invalid_response", retryable=False)
                lease = result["lease_id"]
                if t.stop.is_set():
                    raise DeliveryStopped()
            with t.lock:
                current = _state(t)
                if not current["enabled"] or current["privacy_epoch"] != state["privacy_epoch"] or t.stop.is_set():
                    return
                t.in_flight = True
            try:
                ack = call(t, "/events", {"lease_id": lease, "events": batch}, t.credentials["upload_credential"])
            finally:
                with t.lock:
                    t.in_flight = False
            _acknowledge(t, batch, ack)
    finally:
        if lease:
            try:
                # The final release has an independent one-second socket bound
                # and uses the accepted lease snapshot, never a closing DB or a
                # replacement identity's credential. No local writes follow it.
                if t.transport:
                    t.transport(lease_origin, "/lease/release", {"lease_id": lease}, lease_token, None)
                else:
                    request(lease_origin, "/lease/release", {"lease_id": lease}, lease_token, timeout=1)
            except DeliveryError:
                pass


def _failure(t, error):
    with _transaction(t) as connection:
        state = t._read(connection)
        failures = min(20, state["failures"] + 1)
        delay = (
            error.retry_after
            if error.retry_after is not None
            else random.uniform(0, min(21600, 5 * 2 ** (failures - 1)))
        )
        state.update(
            failures=failures,
            delivery_state="disabled" if not state["enabled"] else "retrying" if error.retryable else "needs_attention",
            delivery_reason=error.code,
            next_attempt_at=time.time() + max(0.1, delay),
        )
        t._write(connection, state)


def _deliver(t, policy=False):
    wakeup = getattr(t, "delivery_wakeup", None)
    if wakeup is None:
        wakeup = t.delivery_wakeup = Event()
    while not t.stop.is_set():
        state = _state(t)
        with _transaction(t) as connection:
            pending = bool(connection.execute("SELECT 1 FROM telemetry_outbox LIMIT 1").fetchone())
        if not policy and state.get("delivery_state") == "needs_attention":
            return
        if not policy and (not state["enabled"] or not pending):
            if not state["enabled"] and t.credentials and t.credentials.get("enabled"):
                try:
                    synchronize_policy(t)
                except DeliveryError as error:
                    _failure(t, error)
            return
        delay = 0 if policy else max(0, state["next_attempt_at"] - time.time())
        if delay:
            wakeup.wait(min(delay, 21600))
            wakeup.clear()
            continue
        policy = False
        try:
            _once(t)
        except DeliveryError as error:
            if error.code == "privacy_conflict":
                try:
                    synchronize_policy(t)
                except DeliveryError:
                    pass
            _failure(t, error)
            if not error.retryable:
                return
        except OSError:
            # Only independent credential/ledger files use OSError here. Primary
            # SQLite errors propagate rather than hiding a broken product DB.
            t.coverage_unknown = True
            with _transaction(t) as connection:
                t.gap(connection, "credential_storage")
            return
        state = _state(t)
        if not state["enabled"]:
            # OFF may have committed during an in-flight request; synchronize its
            # fence now. Already accepted network work cannot be revoked retroactively.
            try:
                synchronize_policy(t)
            except DeliveryError as error:
                _failure(t, error)
            return
        # More than eight batches continue in this same bounded work-driven
        # worker; it exits immediately when the real queue becomes empty.


def deliver(t, policy=False):
    try:
        _deliver(t, policy)
    except DeliveryStopped:
        return


def manage(t, value):
    if not isinstance(value, dict):
        raise PythonFailure("invalid_schema", 422, "Choose a supported statistics management action.")
    action = value.get("action")
    allowed = {
        "action",
        "capability",
        "nonce",
        "historical_from",
        "historical_to",
        "expected_binding_revision",
        "cursor",
    }
    if set(value) - allowed:
        raise PythonFailure("invalid_schema", 422, "Use a supported explicit statistics management action.")
    try:
        connect(t, management=True)
        if not t.credentials:
            raise DeliveryError("not_configured", retryable=False)
        upload = t.credentials["upload_credential"]
        revision = value.get("expected_binding_revision", t.status()["association"]["revision"])
        capability = value.get("capability")
        if action == "challenge":
            return call(t, "/claims/challenge", {"expected_binding_revision": revision}, upload)
        if action == "claim":
            result = call(t, "/claims", {"nonce": value.get("nonce"), "account_capability": capability}, upload)
        elif action == "unlink":
            result = call(t, "/unlink", {"expected_binding_revision": revision}, upload, capability)
        elif action == "history":
            return call(
                t,
                "/history",
                {
                    "from_at": value.get("historical_from"),
                    "to_at": value.get("historical_to"),
                    "expected_binding_revision": revision,
                },
                upload,
                capability,
            )
        elif action in ("export", "delete"):
            state = _state(t)
            payload = {"installation_id": state["telemetry_installation_id"]}
            if action == "export" and value.get("cursor") is not None:
                payload["cursor"] = value["cursor"]
            result = call(
                t,
                "/" + action,
                payload,
                capability or t.credentials["management_credential"],
                credential_kind=None if capability else "management",
            )
            if action == "delete" and result.get("status") == "completed":
                remote = {
                    "enabled": False,
                    "privacy_epoch": state["privacy_epoch"],
                    "privacy_revision": t.credentials["privacy_revision"] + 1,
                }
                _adopt_off(t, remote, "collected_data_deleted")
            return result
        else:
            raise PythonFailure("invalid_schema", 422, "Choose a supported statistics management action.")
        with _transaction(t) as connection:
            state = t._read(connection)
            state.update(
                binding=result.get("binding"),
                binding_revision=result.get("binding_revision", revision + 1),
                account_label=None,
            )
            if action == "unlink":
                state["binding"] = None
            t._write(connection, state)
        return result
    except DeliveryStopped:
        raise PythonFailure("service_closing", 503, "Personal is closing. Retry after restarting it.") from None
    except DeliveryError as error:
        raise PythonFailure(
            error.code,
            503 if error.retryable else 409,
            "Statistics service could not complete this action. Check delivery details and retry explicitly.",
        ) from None
