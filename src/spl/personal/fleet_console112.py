"""Trusted production Local API relay over the selected Server connection.

Only explicit calls contact the selected Server. No controller, Task, outbox,
account ledger, listener, device credential or implicit remote selection.
Local API retains LocalAuth/CSRF/origin/session-generation ownership.
"""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from urllib.parse import quote, urlsplit
import base64
import secrets
from threading import RLock

from spl.fleet import FleetError, closed, fingerprint, identifier, instant, integer, wire
from spl.fleet.console112 import CONSOLE, gateway_origin, selection
from spl.fleet.delivery110 import blob_ref, sha, validate_delivery, validate_submission
from spl.fleet.transport110 import FleetTransport, SAFE_CODES
from .database import decode, encode
from .restore15 import pending, archived

SCOPE = "fleet112:selected_connection"


class FleetConsoleReply(dict):
    """DTO stays unchanged; Local API may emit safe scope response headers."""

    def __init__(self, value, binding):
        super().__init__(value)
        self.fleet_binding = dict(binding)


def _authority(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 2048:
        raise FleetError("fleet_authority_invalid", 409)
    try:
        u = urlsplit(value)
        port = u.port
    except (ValueError, TypeError):
        raise FleetError("fleet_authority_invalid", 409) from None
    if (
        any(ord(c) <= 32 for c in value)
        or u.username
        or u.password
        or u.query
        or u.fragment
        or not u.hostname
        or u.scheme not in ("http", "https")
        or u.scheme == "http"
        and u.hostname not in ("127.0.0.1", "localhost", "::1")
    ):
        raise FleetError("fleet_authority_invalid", 409)
    return value.rstrip("/")


class FleetConsole:
    def __init__(self, service, *, _client_factory=None):
        # Private seam replaces only HTTP I/O for owned in-process fixtures.
        self.service = service
        self.store = service.store
        self.registry = service.registry.store
        self._client_factory = _client_factory
        # A remote timeout must never hold the local Draft/Task owner lock.
        with service.lock:
            if not hasattr(service, "_fleet_console_lock112"):
                service._fleet_console_lock112 = RLock()
            self.lock = service._fleet_console_lock112

    def _selected(self, conn):
        row = conn.execute("SELECT revision,body FROM input10 WHERE scope=?", (SCOPE,)).fetchone()
        if row is None:
            return 0, None
        value = closed(decode(row["body"]), {"text"})
        identifier(value["text"])
        return integer(row["revision"], 1), value["text"]

    def _state(self, conn=None):
        if conn is None:
            with self.store.transaction() as c:
                return self._state(c)
        revision, selected = self._selected(conn)
        connection = None
        if selected is not None:
            try:
                row = self.registry.get_server_connection(selected)
                account = identifier(row["owner_id"])
                connection = dict(
                    connection_id=selected,
                    authority=_authority(row["server_url"]),
                    account_id=account,
                    status=str(row["status"])[:64],
                )
            except (KeyError, TypeError, ValueError, FleetError):
                pass
        public = dict(
            installation_id=self.store.installation_id,
            selection_revision=revision,
            selected_connection_id=selected,
            connection=connection,
        )
        return dict(revision=revision, selected=selected, connection=connection, generation=fingerprint(public))

    @staticmethod
    def _expect(state, generation):
        if (
            not isinstance(generation, str)
            or len(generation) != 64
            or not generation.isascii()
            or not secrets.compare_digest(state["generation"], generation)
        ):
            raise FleetError("fleet_connection_changed", 409)

    def connections(self):
        # SecretStore and HTTP are deliberately not touched by this safe view.
        state = self._state()
        values = []
        for row in self.registry.list_server_connections():
            try:
                values.append(
                    dict(
                        id=identifier(row["id"]),
                        authority=_authority(row["server_url"]),
                        account_id=identifier(row["owner_id"]),
                        status=str(row["status"])[:64],
                    )
                )
            except (KeyError, TypeError, ValueError, FleetError):
                continue
        # Show the explicit selection even if it is older than the first page.
        values.sort(key=lambda r: (r["id"] != state["selected"], r["id"]))
        return dict(selected_connection_id=state["selected"], connections=values[:10], generation=state["generation"])

    def select(self, value, *, generation):
        with self.lock:
            return self._select(value, generation=generation)

    def _select(self, value, *, generation):
        value = closed(deepcopy(value), {"connection_id"})
        selected = identifier(value["connection_id"])
        try:
            row = self.registry.get_server_connection(selected)
            identifier(row["owner_id"])
            _authority(row["server_url"])
        except (KeyError, TypeError, ValueError):
            raise FleetError("fleet_connection_required", 409) from None
        with self.store.transaction() as c:
            state = self._state(c)
            self._expect(state, generation)
            revision = state["revision"] + 1
            c.execute(
                "INSERT INTO input10 VALUES(?,?,?) ON CONFLICT(scope) DO UPDATE SET revision=excluded.revision,body=excluded.body",
                (SCOPE, revision, encode(dict(text=selected))),
            )
        return self.connections()

    def _snapshot(self, generation):
        state = self._state()
        self._expect(state, generation)
        if state["connection"] is None:
            raise FleetError("fleet_connection_required", 409)
        value = dict(state["connection"], generation=state["generation"])
        if pending(self.store.home) or archived(self.store.home, "fleet_connection", value["connection_id"]):
            raise FleetError("fleet_restored_binding_archived", 403)
        return value

    def _check(self, binding, *, credential_hash=None):
        state = self._snapshot(binding["generation"])
        if any(state[k] != binding[k] for k in ("connection_id", "authority", "account_id")):
            raise FleetError("fleet_connection_changed", 409)
        if credential_hash is not None:
            current = self._credentials(binding)
            if sha256(current.encode()).hexdigest() != credential_hash:
                raise FleetError("fleet_connection_changed", 409)

    def _credentials(self, binding):
        try:
            row = self.registry.get_server_connection_credentials(binding["connection_id"])
        except FleetError:
            raise
        except Exception:
            raise FleetError("fleet_remote_auth_required", 403) from None
        if row.get("owner_id") != binding["account_id"] or _authority(row.get("server_url")) != binding["authority"]:
            raise FleetError("fleet_connection_changed", 409)
        value = row.get("user_token")
        if not isinstance(value, str) or not 1 <= len(value) <= 256:
            raise FleetError("fleet_remote_auth_required", 403)
        return value

    @staticmethod
    def _remote_error(exc):
        status = getattr(exc, "status_code", getattr(exc, "status", 503))
        if status == 401:
            return FleetError("fleet_remote_auth_required", 403)
        code = getattr(exc, "code", None)
        from spl.fleet.offline114 import SAFE_CODES as offline_codes

        if code not in SAFE_CODES | offline_codes:
            code = "fleet_transport_unknown"
        return FleetError(code, status if type(status) is int and 400 <= status <= 599 else 503)

    @staticmethod
    def _validate_reply(value, binding, *, key=None, result=False):
        if not isinstance(value, dict):
            raise FleetError("fleet_console_response_invalid", 503)
        wire(value)
        if result:
            value = closed(value, {"ref", "body", "availability", "expires_at"})
            ref = blob_ref(value["ref"])
            if value["availability"] != "available" or not isinstance(value["body"], str):
                raise FleetError("fleet_result_unavailable", 409)
            try:
                raw = base64.b64decode(value["body"], validate=True)
            except (ValueError, TypeError):
                raise FleetError("fleet_blob_corrupt", 409) from None
            if len(raw) != ref["bytes"] or sha256(raw).hexdigest() != ref["sha256"]:
                raise FleetError("fleet_blob_corrupt", 409)
            instant(value["expires_at"])
            return value
        if (
            value.get("contract") != CONSOLE
            or type(value.get("schema_version")) is not int
            or value["schema_version"] != 1
            or value.get("account_id") != binding["account_id"]
        ):
            raise FleetError("fleet_console_response_invalid", 503)
        if key is None:
            if value.get("origin_id") != gateway_origin(binding["account_id"]):
                raise FleetError("fleet_binding_changed", 409)
            return value
        if value.get("key") != key:
            raise FleetError("fleet_binding_changed", 409)
        submission = validate_submission(value.get("submission"))
        if (
            submission["request"]["operation_key"] != key
            or submission["request"]["account_id"] != binding["account_id"]
            or value.get("digest") != fingerprint(submission)
            or value.get("origin_id") != submission["request"]["origin_installation_id"]
        ):
            raise FleetError("fleet_binding_changed", 409)
        if value.get("delivery") is not None:
            delivery = validate_delivery(value["delivery"])
            if delivery["submission"] != submission:
                raise FleetError("fleet_binding_changed", 409)
        return value

    def _call(
        self,
        method,
        path,
        payload,
        *,
        generation,
        key=None,
        result=False,
        offline=None,
        resource_id=None,
        terminal=False,
    ):
        # Serialize the explicit selection transition with its original scoped
        # request. The client always stays bound to the captured authority.
        with self.lock:
            return self._bound_call(
                method,
                path,
                payload,
                generation=generation,
                key=key,
                result=result,
                offline=offline,
                resource_id=resource_id,
                terminal=terminal,
            )

    def _bound_call(
        self,
        method,
        path,
        payload,
        *,
        generation,
        key=None,
        result=False,
        offline=None,
        resource_id=None,
        terminal=False,
    ):
        payload = deepcopy(payload)
        binding = self._snapshot(generation)
        credential = self._credentials(binding)
        credential_hash = sha256(credential.encode()).hexdigest()
        if self._client_factory is None:
            from spl.daemon.remote_client import ServerClient

            client = ServerClient(binding["authority"], credential, request_timeout_seconds=5)
        else:
            client = self._client_factory(binding["authority"], credential)
        transport = FleetTransport(binding["authority"], credential, client=client)
        self._check(binding, credential_hash=credential_hash)
        try:
            who = client._json_request(
                "GET",
                "/whoami",
                allow_transport_retries=False,
                max_transport_attempts=1,
                max_response_bytes=32768,
                compact_json=True,
                absolute_deadline_seconds=5,
                max_request_bytes=32768,
            )
            self._check(binding, credential_hash=credential_hash)
            if (
                not isinstance(who, dict)
                or who.get("subject_type") != "user"
                or who.get("owner_id") != binding["account_id"]
            ):
                raise FleetError("fleet_origin_denied", 403)
            value = transport.call(method, path, payload, key=key, _offline=offline is not None)
        except Exception as exc:
            # Selection changes supersede old authority errors, including401.
            self._check(binding, credential_hash=credential_hash)
            raise self._remote_error(exc) from None
        self._check(binding, credential_hash=credential_hash)
        if terminal:
            from spl.fleet.terminal115 import validate_status

            checked = validate_status(value)
            if checked["operation_key"] != key:
                raise FleetError("fleet_binding_changed", 409)
            if payload is not None and any(
                checked[k] != payload[k] for k in ("run_id", "attempt_id", "digest", "target")
            ):
                raise FleetError("fleet_binding_changed", 409)
        else:
            checked = (
                self._validate_offline_reply(value, binding, offline, resource_id, payload)
                if offline is not None
                else self._validate_reply(value, binding, key=key, result=result)
            )
        return FleetConsoleReply(
            checked, {k: binding[k] for k in ("generation", "connection_id", "authority", "account_id")}
        )

    def view(self, *, generation):
        return self._call("GET", "/device-fleet/v1/console", None, generation=generation)

    def prepare(self, value, *, generation):
        value = selection(deepcopy(value))
        return self._call(
            "POST", "/device-fleet/v1/console/intents", value, generation=generation, key=value["operation_key"]
        )

    def read(self, key, *, generation):
        key = identifier(key)
        return self._call(
            "GET", "/device-fleet/v1/console/intents/" + quote(key, safe=""), None, generation=generation, key=key
        )

    def deliver(self, key, *, generation):
        key = identifier(key)
        return self._call(
            "POST",
            "/device-fleet/v1/console/intents/" + quote(key, safe="") + "/deliver",
            {},
            generation=generation,
            key=key,
        )

    def cancel(self, key, *, generation):
        key = identifier(key)
        return self._call(
            "POST",
            "/device-fleet/v1/console/intents/" + quote(key, safe="") + "/cancel",
            {},
            generation=generation,
            key=key,
        )

    def result(self, key, *, generation):
        key = identifier(key)
        return self._call(
            "POST",
            "/device-fleet/v1/console/intents/" + quote(key, safe="") + "/result",
            {},
            generation=generation,
            key=key,
            result=True,
        )

    def terminal_status(self, key, *, generation):
        key = identifier(key)
        return self._call(
            "GET",
            "/device-fleet/v1/tasks/" + quote(key, safe="") + "/terminal-recovery",
            None,
            generation=generation,
            key=key,
            terminal=True,
        )

    def terminal_authorize(self, key, value, *, generation):
        key = identifier(key)
        value = closed(deepcopy(value), {"command_id", "run_id", "attempt_id", "digest", "target"})
        for field in ("command_id", "run_id", "attempt_id"):
            identifier(value[field])
        sha(value["digest"])
        for part in closed(
            value["target"], {"machine_id", "installation_id", "connection_id", "connection_epoch"}
        ).values():
            identifier(part)
        return self._call(
            "POST",
            "/device-fleet/v1/tasks/" + quote(key, safe="") + "/terminal-recovery",
            value,
            generation=generation,
            key=key,
            terminal=True,
        )

    @staticmethod
    def _validate_offline_reply(value, binding, kind, resource_id, payload):
        from spl.fleet.offline114 import validate_snapshot, validate_grant, validate_user_reply

        if kind == "snapshot":
            checked = validate_snapshot(value)
            grants = checked["grants"]
            deliveries = [o["delivery"] for o in checked["occurrences"]]
        elif kind == "grant":
            checked = validate_grant(value)
            grants = [checked]
            deliveries = []
            if checked["id"] != resource_id:
                raise FleetError("fleet_offline_binding_changed", 409)
        else:
            checked = validate_user_reply(value, kind, resource_id, payload)
            grant = checked["result"].get("grant")
            grants = [grant] if grant else []
            deliveries = []
        if any(g["account_id"] != binding["account_id"] for g in grants) or any(
            d["submission"]["request"]["account_id"] != binding["account_id"] for d in deliveries
        ):
            raise FleetError("fleet_account_mismatch", 403)
        return checked

    def offline_view(self, *, generation):
        return self._call("GET", "/device-fleet/v1/offline", None, generation=generation, offline="snapshot")

    def offline_save_schedule(self, value, *, generation):
        from spl.fleet.offline114 import closed as offline_closed

        value = offline_closed(
            deepcopy(value),
            {
                "command_id",
                "schedule_id",
                "expected_revision",
                "expected_epoch",
                "plan_key",
                "calendar",
                "owner_kind",
                "paused",
            },
        )
        return self._call(
            "POST",
            "/device-fleet/v1/offline/schedules",
            value,
            generation=generation,
            offline="save_schedule",
            resource_id=identifier(value["schedule_id"]),
        )

    def offline_schedule_command(self, schedule_id, value, *, generation):
        from spl.fleet.offline114 import closed as offline_closed

        schedule_id = identifier(schedule_id)
        fields = {"command_id", "expected_revision", "expected_epoch", "action"}
        if not isinstance(value, dict):
            raise FleetError("fleet_invalid_schema")
        if value.get("action") == "handoff":
            fields.add("owner_kind")
        if value.get("action") == "run_now":
            fields.add("confirm")
        value = offline_closed(deepcopy(value), fields)
        return self._call(
            "POST",
            "/device-fleet/v1/offline/schedules/" + quote(schedule_id, safe="") + "/command",
            value,
            generation=generation,
            offline="schedule_command",
            resource_id=schedule_id,
        )

    def offline_issue_grant(self, value, *, generation):
        from spl.fleet.offline114 import closed as offline_closed

        value = offline_closed(
            deepcopy(value),
            {
                "command_id",
                "grant_id",
                "schedule_id",
                "expected_revision",
                "expected_epoch",
                "max_occurrences",
                "expires_at",
                "confirm",
            },
        )
        return self._call(
            "POST",
            "/device-fleet/v1/offline/grants",
            value,
            generation=generation,
            offline="issue_grant",
            resource_id=identifier(value["grant_id"]),
        )

    def offline_read_grant(self, grant_id, *, generation):
        grant_id = identifier(grant_id)
        return self._call(
            "GET",
            "/device-fleet/v1/offline/grants/" + quote(grant_id, safe=""),
            None,
            generation=generation,
            offline="grant",
            resource_id=grant_id,
        )

    def offline_revoke_grant(self, grant_id, value, *, generation):
        from spl.fleet.offline114 import closed as offline_closed

        value = offline_closed(deepcopy(value), {"command_id", "expected_revision"})
        grant_id = identifier(grant_id)
        return self._call(
            "POST",
            "/device-fleet/v1/offline/grants/" + quote(grant_id, safe="") + "/revoke",
            value,
            generation=generation,
            offline="revoke_grant",
            resource_id=grant_id,
        )
