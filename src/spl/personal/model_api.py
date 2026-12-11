"""Scoped local model API credentials; all execution stays in LocalAI."""

from contextlib import nullcontext
from copy import deepcopy
import hashlib
import hmac
import json
import secrets
import time
from threading import Event, RLock, Thread
from .database import decode, encode
from .errors import PersonalError
from .local_python.service import PythonFailure, operation_id
from .validation import digest, new_id, validate


class ModelAPIError(PythonFailure):
    pass


def error(code, message, status=400):
    raise ModelAPIError(code, status, message)


class ModelAPI:
    def __init__(self, service):
        self.service, self.store = service, service.store
        self.lock = RLock()
        self.requests = {}
        self.stopping = Event()
        self.watcher = Thread(target=self._watch, daemon=True, name="model-api-cleanup")
        self.watcher.start()

    @staticmethod
    def view(saved):
        return {k: v for k, v in saved.items() if k not in {"token_hash", "secret_ref", "owner_id", "installation_id"}}

    def connection(self, entity, *, active=True, db=None):
        validate("personal_id", entity)
        with self.store.transaction() if db is None else nullcontext(db) as c:
            row = c.execute("SELECT body FROM model_api_connections WHERE id=?", (entity,)).fetchone()
        if row is None:
            error("invalid_api_key", "The model API token is invalid, expired or revoked.", 401)
        saved = decode(row[0])
        if (
            saved["owner_id"] != self.store.owner_id
            or saved["installation_id"] != self.store.installation_id
            or active
            and (saved["revoked"] or saved["expires_at"] <= time.time() or self.service.restore_pending15)
        ):
            error(
                "invalid_api_key",
                "The model API token is invalid, expired or revoked. Create a new connection in Integrations.",
                401,
            )
        return saved

    def list(self):
        with self.store.transaction() as c:
            rows = c.execute("SELECT body FROM model_api_connections ORDER BY rowid DESC").fetchall()
        return [self.view(decode(row[0])) for row in rows]

    def _prior(self, c, value):
        operation_id(value["operation_id"])
        row = c.execute("SELECT digest,entity FROM model_api_commands WHERE id=?", (value["operation_id"],)).fetchone()
        if row and row[0] != digest(value):
            error("idempotency_conflict", "This operation ID already has different inputs.", 409)
        return row[1] if row else None

    def _record(self, c, value, entity):
        c.execute("INSERT INTO model_api_commands VALUES(?,?,?)", (value["operation_id"], digest(value), entity))

    def create(self, value):
        self.service.local_python._mutation()
        if (
            type(value) is not dict
            or not {"operation_id", "name", "profiles", "operations", "expires_seconds"} <= set(value)
            or set(value) - {"operation_id", "name", "profiles", "operations", "expires_seconds", "tasks"}
        ):
            error("invalid_request", "Select a name, profiles, operations and expiry.")
        if (
            not isinstance(value["name"], str)
            or not 1 <= len(value["name"]) <= 100
            or type(value["profiles"]) is not list
            or not 0 <= len(value["profiles"]) <= 32
            or any(not isinstance(p, str) for p in value["profiles"])
            or len(set(value["profiles"])) != len(value["profiles"])
            or type(value["operations"]) is not list
            or any(not isinstance(op, str) or op not in {"chat", "embeddings"} for op in value["operations"])
            or len(set(value["operations"])) != len(value["operations"])
            or type(value["expires_seconds"]) is not int
            or not 1 <= value["expires_seconds"] <= 86400
        ):
            error(
                "invalid_request",
                "Choose 1–32 distinct profiles, chat/embeddings operations and an expiry of 1–86400 seconds.",
            )
        from .model_api_tasks import checked_scope

        tasks = checked_scope(self.service, value.get("tasks", {}))
        if not value["profiles"] and not tasks:
            error("invalid_request", "Choose explicit chat, embedding or task profiles.")
        with self.service.lock, self.store.transaction() as c:
            prior = self._prior(c, value)
            if prior:
                return self.view(self.connection(prior, active=False, db=c))
            selected = [self.service.local_ai.profile(profile) for profile in value["profiles"]]
            if any(p.get("deleted") for p in selected):
                error("model_deleted", "Choose a current model profile, not a deleted import.", 409)
            if any(p["kind"] not in {"chat", "embedding"} for p in selected):
                error("invalid_request", "Select task models under their explicit task operation.")
            kinds = {"chat" if p["kind"] == "chat" else "embeddings" for p in selected}
            if set(value["operations"]) != kinds:
                error(
                    "invalid_request", "Match Chat completions to chat profiles and Embeddings to embedding profiles."
                )
            if (
                c.execute(
                    "SELECT COUNT(*) FROM model_api_connections WHERE json_extract(body,'$.revoked')=0 AND json_extract(body,'$.expires_at')>?",
                    (time.time(),),
                ).fetchone()[0]
                >= 64
            ):
                error(
                    "connection_limit",
                    "The limit is 64 active model API connections. Revoke a connection or wait for its expiry.",
                    429,
                )
            entity, token = new_id(), secrets.token_urlsafe(32)
            now = time.time()
            ref = self.service.mcp.secrets.put("personal:" + self.store.installation_id + ":model-api:" + entity, token)
            saved = {
                **{k: deepcopy(v) for k, v in value.items() if k not in {"operation_id", "expires_seconds"}},
                "id": entity,
                "created_at": now,
                "expires_at": now + value["expires_seconds"],
                "revoked": False,
                "owner_id": self.store.owner_id,
                "installation_id": self.store.installation_id,
                "secret_ref": ref,
                "token_hash": hashlib.sha256(token.encode()).hexdigest(),
            }
            c.execute("INSERT INTO model_api_connections VALUES(?,?)", (entity, encode(saved)))
            self._record(c, value, entity)
            return self.view(saved)

    def authenticate(self, authorization):
        if not isinstance(authorization, str) or not authorization.startswith("Bearer ") or len(authorization) > 128:
            error("invalid_api_key", "Provide the bearer token from a model API connection in Integrations.", 401)
        candidate = hashlib.sha256(authorization[7:].encode()).hexdigest()
        with self.store.transaction() as c:
            rows = [
                decode(r[0])
                for r in c.execute(
                    "SELECT body FROM model_api_connections WHERE json_extract(body,'$.revoked')=0 AND json_extract(body,'$.expires_at')>?",
                    (time.time(),),
                )
            ]
        saved = next((r for r in rows if hmac.compare_digest(candidate, r["token_hash"])), None)
        if saved is None:
            error("invalid_api_key", "The model API token is invalid, expired or revoked.", 401)
        return self.connection(saved["id"])

    def revoke(self, entity, value):
        self.service.local_python._mutation()
        if type(value) is not dict or set(value) != {"operation_id"}:
            error("invalid_request", "Provide one operation ID.")
        command = {**value, "kind": "revoke", "connection_id": entity}
        with self.service.local_python.lock, self.service.lock, self.store.transaction() as c:
            if self._prior(c, command):
                return self.view(self.connection(entity, active=False, db=c))
            saved = self.connection(entity, active=False, db=c)
            saved["revoked"] = True
            c.execute("UPDATE model_api_connections SET body=? WHERE id=?", (encode(saved), entity))
            self._record(c, command, entity)
        with self.lock:
            requests = [r for r in self.requests.values() if r["connection"] == entity]
        for request in requests:
            self.cancel(request)
        return self.view(saved)

    def require(self, entity, profile, operation, *, ready=True):
        saved = self.connection(entity)
        if operation not in {"chat", "embeddings"}:
            if profile not in saved.get("tasks", {}).get(operation, []):
                error("scope_denied", "This connection does not allow this task/profile pair.", 403)
        elif profile not in saved["profiles"] or operation not in saved["operations"]:
            error("scope_denied", "This connection does not allow this model or operation.", 403)
        model = self.service.local_ai.profile(profile)
        kind = "chat" if operation == "chat" else "embedding"
        if operation in {"chat", "embeddings"} and model["kind"] != kind:
            error("model_kind_invalid", "Choose a " + kind + " profile for this operation.")
        if operation not in {"chat", "embeddings"} and operation not in model.get("tasks", {}):
            error("task_not_supported", "The model does not support this task.")
        if model.get("deleted"):
            error("model_deleted", "This imported model was deleted. Choose another model.", 409)
        if ready and self.service.local_ai.model(profile)["state"] != "ready":
            error(
                "model_not_ready",
                "Verify and set up this model in Personal first. The API never downloads models.",
                409,
            )
        return saved

    def models(self, entity):
        saved = self.connection(entity)
        ai = self.service.local_ai
        profiles = list(
            dict.fromkeys([*saved["profiles"], *(p for values in saved.get("tasks", {}).values() for p in values)])
        )
        return {
            "object": "list",
            "data": [
                {"id": p, "object": "model", "created": int(saved["created_at"]), "owned_by": "splime"}
                for p in profiles
                if ai.model(p)["state"] == "ready"
            ],
        }

    def config(self, entity, origin, mcp_connection=None):
        from urllib.parse import urlsplit

        u = urlsplit(origin)
        if (
            u.scheme != "http"
            or u.hostname != "127.0.0.1"
            or u.path
            or u.query
            or u.fragment
            or u.username is not None
            or u.password is not None
        ):
            error("invalid_origin", "Use the running Personal loopback origin.")
        saved = self.connection(entity)
        token = self.service.mcp.secrets.get(saved["secret_ref"])
        ai = self.service.local_ai
        context = self.service.host.policy()["limits"]["model_context_tokens"]
        models = []
        for profile in saved["profiles"]:
            p = ai.profile(profile)
            if (
                p["kind"] != "chat"
                or "chat" not in saved["operations"]
                or p.get("deleted")
                or ai.model(profile)["state"] != "ready"
            ):
                continue
            runtime = ai.runtimes.get(profile)
            actual = min(context, ((runtime.loaded if runtime else None) or {}).get("context_tokens", context))
            models.append(
                {
                    "id": profile,
                    "name": p["title"],
                    "reasoning": False,
                    "input": ["text"],
                    "contextWindow": actual,
                    "maxTokens": min(8192, max(1, actual // 2)),
                    "compat": {
                        "toolSchemaProfile": "llamacpp",
                        "supportsTools": True,
                        "supportsStore": False,
                        "supportsPromptCacheKey": False,
                        "supportsReasoningEffort": False,
                        "supportsUsageInStreaming": True,
                        "supportsDeveloperRole": True,
                        "requiresStringContent": True,
                        "strictMessageKeys": True,
                        "maxTokensField": "max_tokens",
                    },
                }
            )
        provider = {
            "baseUrl": origin + "/v1",
            "apiKey": token,
            "api": "openai-completions",
            "auth": "api-key",
            "timeoutSeconds": 2400,
            "models": models,
        }
        openclaw = {"models": {"providers": {"splime": provider}}} if models else {}
        if mcp_connection:
            config = self.service.registry_mcp.config(mcp_connection, origin)
            openclaw["mcp"] = {
                "servers": {
                    "splime": {"url": config["url"], "transport": "streamable-http", "headers": config["headers"]}
                }
            }
        return {
            "base_url": origin + "/v1",
            "api_key": token,
            "scope": self.view(saved),
            "python": "from openai import OpenAI, DefaultHttpxClient\nclient = OpenAI(base_url="
            + repr(origin + "/v1")
            + ", api_key="
            + repr(token)
            + ", max_retries=0, timeout=2400, http_client=DefaultHttpxClient(trust_env=False))\n",
            "openclaw": openclaw or None,
            "note": "Keep Personal running. This connection permits only its listed chat/embedding operations and exact task/profile pairs. Speech returns WAV; images return b64_json. Tools are returned as data; pair a separate scoped MCP connection to execute approved Functions and Agents. Both tokens keep their own expiry and revocation.",
        }

    def new_request(self, connection, profile, operation):
        connection_record = self.require(connection, profile, operation)
        with self.lock:
            if self.stopping.is_set():
                error("unavailable", "Personal is closing.", 503)
            if len(self.requests) >= 64 or sum(r["connection"] == connection for r in self.requests.values()) >= 8:
                error(
                    "request_limit",
                    "This model API connection is busy. Wait for accepted requests to confirm END.",
                    429,
                )
            saved = {
                "id": new_id(),
                "connection": connection,
                "profile": profile,
                "operation": operation,
                "generation_id": None,
                "task_id": None,
                "cancel": Event(),
                "accepted": False,
                "transport_closed": False,
                "expires_at": connection_record["expires_at"],
            }
            self.requests[saved["id"]] = saved
            return saved

    def live(self, request):
        if request["cancel"].is_set() or self.stopping.is_set() or self.service.restore_pending15:
            error("request_cancelled", "The model API request was cancelled.", 409)
        if request["expires_at"] <= time.time():
            error("invalid_api_key", "The model API token expired. Create a new connection in Integrations.", 401)

    def guard(self, request):
        self.live(request)
        self.require(request["connection"], request["profile"], request["operation"], ready=False)

    def snapshot(self, request):
        if request.get("task_id"):
            return self.service.task_models.status(request["task_id"])
        root = self.service.local_ai
        with root.lock:
            for runtime in root._members():
                value = runtime.generations.get(request["generation_id"])
                if value is not None:
                    return runtime.generation(request["generation_id"])
        error("request_missing", "The accepted native request is unavailable; END remains unconfirmed.", 503)

    def start(self, request, value):
        def accepted(g):
            with self.lock:
                request["generation_id"] = g["id"]
                request["accepted"] = True
            self.guard(request)

        try:
            self.guard(request)
            method = self.service.local_ai.chat if request["operation"] == "chat" else self.service.local_ai.embed_async
            payload = deepcopy(value)
            options = payload.pop("generation_options", None)
            return method(
                payload,
                on_accepted=accepted,
                guard=lambda: self.guard(request),
                api_connection=request["connection"],
                request_label="Model API connection " + self.connection(request["connection"])["name"],
                **({"options": options} if request["operation"] == "chat" else {}),
            )
        finally:
            if not request["accepted"]:
                with self.lock:
                    self.requests.pop(request["id"], None)

    def metadata(self, connection, entity):
        self.connection(connection)
        validate("personal_id", entity)
        try:
            saved = self.service.local_ai.generation(entity)
        except PythonFailure as exc:
            if exc.code != "missing_entity":
                raise
            error("generation_not_found", "Generation metadata was not found for this connection.", 404)
        # Old dispatched records retain a namespace digest. It establishes
        # caller ownership, never model identity or a current-catalog revision.
        namespace = hashlib.sha256(
            (str(self.store.installation_id) + "\0" + str(self.store.owner_id) + "\0model-api-" + connection).encode()
        ).hexdigest()
        if saved.get("model_api_connection_id") != connection and not (
            "model_api_connection_id" not in saved and saved.get("owner_session_digest") == namespace
        ):
            error("generation_not_found", "Generation metadata was not found for this connection.", 404)
        from .generation_identity import metadata

        return metadata(saved)

    def cancel(self, request):
        request["cancel"].set()
        request["transport_closed"] = True
        entity = request["generation_id"]
        if request.get("task_id"):
            self.service.task_models.cancel(request["task_id"])
        elif entity:
            self.service.local_ai.cancel(entity)
        elif not request["accepted"] and not request.get("starting"):
            with self.lock:
                self.requests.pop(request["id"], None)

    def _watch(self):
        while not self.stopping.wait(0.1):
            with self.lock:
                requests = list(self.requests.values())
            for request in requests:
                try:
                    self.live(request)
                except (PythonFailure, PersonalError, OSError, ValueError):
                    try:
                        self.cancel(request)
                    except (PythonFailure, PersonalError, OSError, ValueError):
                        request["cleanup_unconfirmed"] = True
                entity = request.get("task_id") or request["generation_id"]
                if entity:
                    try:
                        g = self.snapshot(request)
                    except (PythonFailure, PersonalError, OSError, ValueError):
                        continue
                    if g.get("end_confirmed", g.get("request_end_confirmed", False)) and request["transport_closed"]:
                        with self.lock:
                            self.requests.pop(request["id"], None)

    def close(self):
        self.stopping.set()
        with self.lock:
            requests = list(self.requests.values())
        for request in requests:
            self.cancel(request)
        self.watcher.join(2)
        if self.watcher.is_alive():
            raise RuntimeError("Model API cleanup watcher did not stop")
