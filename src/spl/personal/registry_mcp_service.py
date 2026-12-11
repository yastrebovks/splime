"""Connection-scoped registry tools; Personal remains the sole task authority."""

from __future__ import annotations

import hashlib
from contextlib import nullcontext
import hmac
import secrets
from threading import RLock
import time

from .database import decode, encode
from .errors import ErrorCode, PersonalError
from .local_auth import LocalFailure
from .local_python.service import operation_id
from .registry_mcp_protocol import REGISTRY_NAMES
from .validation import digest, new_id, validate


def tools(python, refs=None, connection=None):
    import re

    with python.store.transaction() if connection is None else nullcontext(connection) as c:
        if refs is None:
            candidates = python.functions.list(c)
        else:
            # An explicitly pinned export is independent of the default library
            # page. Newer versions must not silently age its authority out.
            candidates = []
            for ref in refs:
                if type(ref) is not dict or not isinstance(ref.get("version_id"), str):
                    continue
                row = c.execute("SELECT id FROM function_versions WHERE version_id=?", (ref["version_id"],)).fetchone()
                if row:
                    saved = python.functions.get(row[0], c)
                    if saved["function_ref"] == ref:
                        candidates.append(saved)
        approved = [
            s
            for s in candidates
            if s["state"] == "approved" and (s["provenance"] == "owner" or s.get("trust_mode") == "docker_sandbox")
        ]
        # Owner's default is latest approved; explicit connection refs stay pinned.
        if refs is None:
            chosen = {}
            for saved in approved:
                chosen.setdefault(saved["function_id"], saved)
            approved = list(chosen.values())
        names = {r[0]: r[1] for r in c.execute("SELECT * FROM function_tool_names")}
        result = []
        for saved in approved:
            family = saved["function_id"]
            name = names.get(family)
            if name in REGISTRY_NAMES:
                name = name[:30] + "_" + family.replace("-", "")
                c.execute("UPDATE function_tool_names SET name=? WHERE function_id=?", (name, family))
                names[family] = name
            if name is None:
                name = re.sub("[^A-Za-z0-9_-]", "_", saved["entrypoint"])[:64] or "function"
                if name in names.values() or name in REGISTRY_NAMES:
                    name = name[:30] + "_" + family.replace("-", "")
                c.execute("INSERT INTO function_tool_names VALUES(?,?)", (family, name))
                names[family] = name
            # Two explicitly pinned versions of the same Function need distinct
            # names; do not let their list order select an execution authority.
            if sum(s["function_id"] == family for s in approved) > 1:
                name = name[:30] + "_" + saved["id"].replace("-", "")
            result.append(
                {
                    "name": name,
                    "solution_id": saved["id"],
                    "function_ref": saved["function_ref"],
                    "description": saved["name"][:200]
                    + (
                        " · Outside sandbox; explicit host consent for this version."
                        if saved.get("code_placement")
                        else " · Docker sandbox."
                        if saved.get("trust_mode") == "docker_sandbox"
                        else ". Runs with owner permissions; not a sandbox."
                    ),
                    "inputSchema": saved["input_schema"],
                }
            )
        return result


def export_tools(service, refs=None, connection=None):
    result = tools(service.local_python, refs, connection)
    agents = service.agents.list(all_versions=refs is not None, connection=connection)
    for a in agents:
        if a["state"] != "approved" or refs is not None and a["agent_ref"] not in refs:
            continue
        # Reuse the canonical persistent namespace; no schema fork or second registry.
        import re

        key = "agent:" + a["agent_id"]
        with service.store.transaction() if connection is None else nullcontext(connection) as c:
            row = c.execute("SELECT name FROM function_tool_names WHERE function_id=?", (key,)).fetchone()
            if row:
                name = row[0]
            else:
                slug = re.sub("[^a-z0-9]+", "_", a["name"].lower()).strip("_")[:44] or "agent"
                name = "agent_" + slug
                if (
                    c.execute("SELECT 1 FROM function_tool_names WHERE name=?", (name,)).fetchone()
                    or name in REGISTRY_NAMES
                ):
                    name += "_" + a["agent_id"].replace("-", "")[-8:]
                c.execute("INSERT INTO function_tool_names VALUES(?,?)", (key, name))
        if refs and sum(x.get("object_id") == a["agent_ref"]["object_id"] for x in refs) > 1:
            name = name[:30] + "_" + a["id"].replace("-", "")
        result.append(
            {
                "name": name,
                "agent_id": a["id"],
                "function_ref": a["agent_ref"],
                "description": a["name"][:100]
                + " · Version "
                + str(a["version"])
                + " · "
                + a["agent_ref"]["version_id"]
                + ". Approved Agent; "
                + execution_modes(service, a, connection=connection)
                + ". Finite shared budgets; each tool keeps its reviewed permissions.",
                "inputSchema": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["prompt"],
                    "properties": {
                        "prompt": {"type": "string", "minLength": 1, "maxLength": 8192},
                        "media": {
                            "type": "array",
                            "maxItems": 16,
                            "items": {"type": "string", "pattern": r"^media:[a-f0-9]{64}\.[a-f0-9-]{36}$"},
                        },
                    },
                },
            }
        )
    return result


class NativeBackend:
    registry = True

    def __init__(self, service, connection=None, *, functions_only=False):
        self.service, self.python, self.connection = service, service.local_python, connection
        self.functions_only = functions_only

    @property
    def answer_available(self):
        return not self.functions_only

    @property
    def media_available(self):
        return self.connection is not None

    def media_content(self, value):
        from .task_mcp_media import result

        return result(self, value)

    def selected(self):
        if self.connection is None:
            return tools(self.python) if self.functions_only else export_tools(self.service)
        body = self.service.registry_mcp.connection(self.connection)
        return (
            tools(self.python, body["exports"]) if self.functions_only else export_tools(self.service, body["exports"])
        )

    def _task(self, handle):
        with self.python.store.transaction() as c:
            agent = c.execute("SELECT id FROM agent_runs WHERE id=?", (handle,)).fetchone()
        if agent:
            if self.functions_only:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            task = self.service.agents.status(handle, summary=True)
            if self.connection is not None:
                root = task
                for _ in range(5):
                    if root.get("mcp_connection_id") != self.connection:
                        raise PersonalError(ErrorCode.SCOPE_DENIED)
                    if root["parent_run_id"] is None:
                        break
                    parent = self.service.agents.status(root["parent_run_id"], summary=True)
                    if root["id"] not in parent["children"] or root["root_run_id"] != parent["root_run_id"]:
                        raise PersonalError(ErrorCode.SCOPE_DENIED)
                    root = parent
                else:
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                if root["id"] != task["root_run_id"] or root["agent_ref"] not in [
                    t["function_ref"] for t in self.selected()
                ]:
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
            return task
        task = self.python.task(handle)
        if self.connection is not None:
            if task.get("mcp_connection_id") != self.connection or task.get("function_ref") not in [
                t["function_ref"] for t in self.selected()
            ]:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
        return task

    def call(self, method, params):
        if self.connection is not None:
            self.service.registry_mcp.connection(self.connection)
        if method == "handshake":
            return {"ready": True}
        if method == "media_put":
            from .task_mcp_media import put

            return put(self, params)
        if method == "catalog":
            return {
                "tools": [
                    {k: v for k, v in t.items() if k not in {"solution_id", "agent_id", "function_ref"}}
                    for t in self.selected()
                ]
            }
        if method == "start":
            if set(params) != {"operation_id", "name", "arguments"}:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            # Scope is part of the idempotency namespace; the durable task id is
            # not a bearer capability and is checked on every read/cancel.
            from uuid import UUID, uuid5

            operation_id(params["operation_id"])
            operation = (
                params["operation_id"]
                if self.connection is None
                else str(uuid5(UUID(self.connection), params["operation_id"]))
            )
            with self.service.lock:
                tag = digest({"name": params["name"], "arguments": params["arguments"]})
                with self.python.store.transaction() as c:
                    prior = c.execute("SELECT entity FROM function_operations WHERE id=?", (operation,)).fetchone()
                    if prior is None:
                        prior = c.execute("SELECT entity FROM agent_operations WHERE id=?", (operation,)).fetchone()
                if prior:
                    task = self._task(prior[0])
                    if task.get("mcp_request_digest") != tag:
                        raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                    return task
                selected = next((t for t in self.selected() if t["name"] == params["name"]), None)
                if selected is None:
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                if "agent_id" in selected:
                    if not {"prompt"} <= set(params["arguments"]) or set(params["arguments"]) - {"prompt", "media"}:
                        raise PersonalError(ErrorCode.INVALID_SCHEMA)
                    task = self.service.agents.start(
                        {"operation_id": operation, "agent_id": selected["agent_id"], **params["arguments"]},
                        scope=self.connection,
                        caller={
                            "kind": "mcp",
                            "connection_id": self.connection,
                            "owner_id": self.python.store.owner_id,
                        },
                        request_tag=tag,
                    )
                    return self.service.agents.status(task["id"], summary=True)
                task = self.python.run(
                    {
                        "operation_id": operation,
                        "solution_id": selected["solution_id"],
                        "arguments": params["arguments"],
                        "timeout_seconds": 60,
                    },
                    source="MCP",
                    scope=self.connection,
                    request_tag=tag,
                )
                return task
        if method in {"status", "result", "cancel"}:
            if set(params) != {"handle"}:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            task = self._task(params["handle"])
            if method == "cancel" and task.get("kind") == "agent":
                self.service.agents.cancel(task["id"])
                return self.service.agents.status(task["id"], summary=True)
            return self.python.cancel(task["id"]) if method == "cancel" else task
        if method == "operation":
            if set(params) != {"operation_id"}:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            operation_id(params["operation_id"])
            from uuid import UUID, uuid5

            operation = (
                params["operation_id"]
                if self.connection is None
                else str(uuid5(UUID(self.connection), params["operation_id"]))
            )
            with self.python.store.transaction() as c:
                row = c.execute("SELECT entity FROM function_operations WHERE id=?", (operation,)).fetchone()
                if row is None and not self.functions_only:
                    row = c.execute("SELECT entity FROM agent_operations WHERE id=?", (operation,)).fetchone()
            return self._task(row[0]) if row else {"state": "unknown", "accepted": False}
        if method == "answer":
            if not self.answer_available:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            if set(params) != {"operation_id", "handle", "question_id", "pending_digest", "text"}:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            from uuid import UUID, uuid5

            operation_id(params["operation_id"])
            operation = (
                params["operation_id"]
                if self.connection is None
                else str(uuid5(UUID(self.connection), params["operation_id"]))
            )
            with self.service.lock:
                task = self._task(params["handle"])
                if task.get("kind") != "agent":
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                with self.python.store.transaction() as c:
                    if c.execute("SELECT id FROM function_operations WHERE id=?", (operation,)).fetchone():
                        raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                return self.service.agents.answer_mcp(
                    task["id"],
                    self.connection,
                    {k: (operation if k == "operation_id" else v) for k, v in params.items() if k != "handle"},
                )
        if method == "close":
            return {"disconnected": True, "tasks_cancelled": False}
        raise PersonalError(ErrorCode.SCOPE_DENIED)


def execution_modes(service, agent, seen=None, *, connection=None):
    seen = set() if seen is None else seen
    if agent["id"] in seen:
        return "delegation already described"
    seen.add(agent["id"])
    modes = set()
    for tool in agent["definition"].get("tools", []):
        if tool["engine"] != "native":
            modes.add("remote worker tool")
            continue
        f = service.agents._function(tool["function_ref"], connection=connection)
        modes.add(
            "explicit host code consent"
            if f.get("code_placement")
            else "Native Docker sandbox"
            if f.get("trust_mode") == "docker_sandbox"
            else "owner Function (host permissions, not isolated)"
        )
    for child in agent["definition"].get("delegates", []):
        modes.add(
            "delegate: "
            + execution_modes(
                service,
                service.agents._agent_ref(child["agent_ref"], connection=connection),
                seen,
                connection=connection,
            )
        )
    return ", ".join(sorted(modes)) or "no Function execution permission"


class RegistryMCP:
    def __init__(self, service):
        self.service, self.store = service, service.store
        self.sessions = {}
        self.backends = {}
        self.lock = RLock()

    def _prior(self, c, value):
        operation_id(value["operation_id"])
        row = c.execute(
            "SELECT digest,entity FROM function_mcp_commands WHERE id=?", (value["operation_id"],)
        ).fetchone()
        if row and row[0] != digest(value):
            raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
        return row[1] if row else None

    def _record(self, c, value, entity):
        c.execute("INSERT INTO function_mcp_commands VALUES(?,?,?)", (value["operation_id"], digest(value), entity))

    def connection(self, entity, *, active=True, db=None):
        validate("personal_id", entity)
        with self.store.transaction() if db is None else nullcontext(db) as c:
            row = c.execute("SELECT body FROM function_mcp_connections WHERE id=?", (entity,)).fetchone()
        if row is None:
            raise LocalFailure("mcp_auth_required", 401)
        value = decode(row[0])
        if value["owner_id"] != self.store.owner_id or value["installation_id"] != self.store.installation_id:
            raise LocalFailure("mcp_auth_required", 401)
        if active and (value["revoked"] or value["expires_at"] <= time.time() or self.service.restore_pending15):
            raise LocalFailure("mcp_auth_required", 401)
        return value

    @staticmethod
    def view(value):
        return {k: v for k, v in value.items() if k not in {"secret_ref", "token_hash"}}

    def list(self):
        with self.store.transaction() as c:
            rows = c.execute("SELECT body FROM function_mcp_connections ORDER BY rowid DESC").fetchall()
        return [self.view(decode(row[0])) for row in rows]

    def create(self, value):
        self.service.local_python._mutation()
        if set(value) not in (
            {"operation_id", "name", "exports", "expires_seconds"},
            {"operation_id", "name", "exports", "expires_seconds", "worker"},
        ):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if (
            not isinstance(value["name"], str)
            or not 1 <= len(value["name"]) <= 100
            or type(value["expires_seconds"]) is not int
            or not 1 <= value["expires_seconds"] <= 86400
            or not isinstance(value["exports"], list)
            or not (0 if "worker" in value else 1) <= len(value["exports"]) <= 16
        ):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        with self.service.lock, self.store.transaction() as c:
            prior = self._prior(c, value)
            if prior:
                return self.view(self.connection(prior, active=False, db=c))
            worker = value.get("worker")
            worker_pins = None
            if worker is not None:
                if (
                    type(worker) is not dict
                    or set(worker) != {"daemon_home", "functions", "target"}
                    or value["exports"]
                    or not isinstance(worker["daemon_home"], str)
                    or not isinstance(worker["target"], str)
                    or not worker["target"]
                    or not isinstance(worker["functions"], list)
                    or not 1 <= len(worker["functions"]) <= 16
                    or any(not isinstance(n, str) for n in worker["functions"])
                ):
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
                from .registry_mcp_worker import CoreBackend

                probe = CoreBackend(worker["daemon_home"], worker["functions"], worker["target"])
                try:
                    worker_pins = {
                        name: {"version_id": r["version_id"], "version": r["version"]}
                        for name, r in probe.records.items()
                    }
                finally:
                    probe.close()
            allowed = [t["function_ref"] for t in export_tools(self.service, value["exports"], c)]
            if len(allowed) != len(value["exports"]) or any(ref not in allowed for ref in value["exports"]):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            if c.execute("SELECT COUNT(*) FROM function_mcp_connections").fetchone()[0] >= 64:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            entity, token = new_id(), secrets.token_urlsafe(32)
            ref = self.service.mcp.secrets.put(
                "personal:" + self.store.installation_id + ":registry-mcp:" + entity, token
            )
            saved = {
                "id": entity,
                "name": value["name"],
                "exports": value["exports"],
                "owner_id": self.store.owner_id,
                "installation_id": self.store.installation_id,
                "expires_at": time.time() + value["expires_seconds"],
                "revoked": False,
                "secret_ref": ref,
                "token_hash": hashlib.sha256(token.encode()).hexdigest(),
                **({"worker": worker, "worker_pins": worker_pins} if worker is not None else {}),
            }
            c.execute("INSERT INTO function_mcp_connections VALUES(?,?)", (entity, encode(saved)))
            self._record(c, value, entity)
            return self.view(saved)

    def config(self, entity, origin):
        saved = self.connection(entity)
        token = self.service.mcp.secrets.get(saved["secret_ref"])
        return {
            "url": origin + "/mcp",
            "headers": {"Authorization": "Bearer " + token},
            "transport": "streamable-http",
            "scope": self.view(saved),
        }

    def revoke(self, entity, value):
        self.service.local_python._mutation()
        if set(value) != {"operation_id"}:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        request = {**value, "connection_id": entity, "kind": "revoke"}
        with self.service.lock, self.store.transaction() as c:
            if self._prior(c, request):
                return self.view(self.connection(entity, active=False, db=c))
            saved = self.connection(entity, active=False, db=c)
            saved["revoked"] = True
            c.execute("UPDATE function_mcp_connections SET body=? WHERE id=?", (encode(saved), entity))
            self._record(c, request, entity)
            return self.view(saved)

    def authenticate(self, authorization):
        if not isinstance(authorization, str) or not authorization.startswith("Bearer ") or len(authorization) > 128:
            raise LocalFailure("mcp_auth_required", 401)
        candidate = hashlib.sha256(authorization[7:].encode()).hexdigest()
        with self.store.transaction() as c:
            rows = [decode(r[0]) for r in c.execute("SELECT body FROM function_mcp_connections")]
        found = next((r for r in rows if hmac.compare_digest(candidate, r["token_hash"])), None)
        if found is None:
            raise LocalFailure("mcp_auth_required", 401)
        return self.connection(found["id"])

    def backend(self, entity):
        saved = self.connection(entity)
        if "worker" not in saved:
            return NativeBackend(self.service, entity)
        with self.lock:
            if entity not in self.backends:
                from .registry_mcp_worker import CoreBackend

                config = saved["worker"]
                self.backends[entity] = CoreBackend(
                    config["daemon_home"],
                    config["functions"],
                    config["target"],
                    pins=saved["worker_pins"],
                    scope_id=entity,
                )
        manager = self
        backend = self.backends[entity]

        class ScopedBackend:
            registry = True
            cancel_available = backend.cancel_available
            answer_available = False

            def call(self, method, params):
                manager.connection(entity)
                if method == "start":
                    manager.service.local_python._mutation()
                return backend.call(method, params)

        return ScopedBackend()

    def start_agent_function(self, tool, params, context):
        self.connection(tool["connection_id"])
        self.backend(tool["connection_id"])
        return self.backends[tool["connection_id"]].call("start", params, agent_context=context)

    def close(self):
        for backend in self.backends.values():
            backend.close()
        self.backends.clear()
        self.sessions.clear()

    def protocol(self, connection, session_id, message, sdk_version):
        from .registry_mcp_protocol import Protocol

        if type(message) is not dict:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        with self.lock:
            now = time.monotonic()
            self.sessions = {k: v for k, v in self.sessions.items() if v["until"] > now}
            if message.get("method") == "initialize":
                # A scoped client must not monopolize the global capacity.
                if (
                    session_id
                    or len(self.sessions) >= 64
                    or sum(v["connection"] == connection for v in self.sessions.values()) >= 8
                ):
                    raise LocalFailure("mcp_session_conflict", 409)
                entry = {
                    "connection": connection,
                    "until": now + 900,
                    "protocol": Protocol(self.backend(connection), sdk_version),
                    "lock": RLock(),
                }
                response = entry["protocol"].handle(message)
                if not entry["protocol"].initialized:
                    return None, response
                session_id = secrets.token_urlsafe(32)
                self.sessions[session_id] = entry
                return session_id, response
            else:
                entry = self.sessions.get(session_id)
                if entry is None or entry["connection"] != connection:
                    raise LocalFailure("mcp_session_missing", 404)
        with entry["lock"]:
            response = entry["protocol"].handle(message)
        return session_id, response
