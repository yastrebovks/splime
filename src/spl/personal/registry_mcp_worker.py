"""Registry MCP adapter to existing SDK dispatch, not another worker executor."""

from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import time
from threading import RLock

from jsonschema import Draft202012Validator

from .database import encode, decode
from .errors import ErrorCode, PersonalError
from .local_auth import LocalFailure
from .local_python.service import operation_id
from .registry_functions import read_definition
from .registry_mcp_protocol import REGISTRY_NAMES
from .validation import digest, new_id


class CoreBackend:
    registry = True
    cancel_available = True
    answer_available = False

    def __init__(self, home, functions, target=None, *, pins=None, scope_id=None):
        from spl import SPLClient
        from spl.daemon_client import ClientError

        self.client = SPLClient(daemon_home=Path(home))
        self.target, self.lock = target, RLock()
        self.records = {}
        for name in functions:
            if name in REGISTRY_NAMES - {"splime_answer"}:
                raise ValueError("A registry Function name conflicts with an MCP control name.")
            try:
                record = self.client._daemon.get_object(
                    name, include_yaml=True, **({"version": pins[name]["version"]} if pins else {})
                )
                if pins and record["version_id"] != pins[name]["version_id"]:
                    raise ValueError("The pinned registry version is unavailable.")
            except ClientError as exc:
                raise LocalFailure("mcp_registry_unavailable", 409) from exc
            if record["kind"] != "function":
                raise ValueError("Select a Function, not a Pipeline.")
            self.records[name] = record
        self.scope = digest(
            {
                "functions": {n: r["version_id"] for n, r in self.records.items()},
                "target": target,
                "connection": scope_id,
            }
        )
        path = Path(home) / "registry-mcp-operations.sqlite3"
        from spl.daemon.host_resources import safe_file

        fd = safe_file(path)
        os.close(fd)
        self.db = sqlite3.connect(path, timeout=5, check_same_thread=False)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS operations(scope TEXT, id TEXT, digest TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(scope,id))"
        )
        self.db.commit()

    def _tools(self):
        from spl.daemon_client import ClientError

        visible = None
        if self.target:
            try:
                visible = self.client._daemon.server_objects(compact=True)
            except ClientError as exc:
                raise LocalFailure("mcp_worker_scope_unavailable", 409) from exc
        result = []
        for name, record in self.records.items():
            if visible is not None and not any(
                r.get("id", r.get("object_id")) == record.get("remote_object_id") for r in visible
            ):
                continue
            try:
                saved = read_definition(record)
                schema = saved["input_schema"]
            except (ValueError, KeyError, SyntaxError):
                # Existing SDK-created Functions are explicit owner selections.
                # Their Core metadata is the authority, never a model's schema.
                types = {
                    "int": "integer",
                    "float": "number",
                    "str": "string",
                    "bool": "boolean",
                    "list": "array",
                    "dict": "object",
                }
                properties = {
                    x["name"]: ({"type": types[x["type"]]} if x.get("type") in types else {}) for x in record["inputs"]
                }
                schema = {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": properties,
                    "required": [x["name"] for x in record["inputs"] if x.get("required", x.get("default") is None)],
                }
            result.append(
                {
                    "name": name,
                    "description": "Owner-selected registry Function, pinned to " + record["version_id"] + ".",
                    "inputSchema": schema,
                }
            )
        return result

    def _save(self, key, request_digest, value):
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO operations VALUES(?,?,?,?) ON CONFLICT(scope,id) DO UPDATE SET body=excluded.body",
                (self.scope, key, request_digest, encode(value)),
            )
        return value

    def _claim(self, key, request_digest, value):
        # A durable unique insert is the cross-process fence. A Python lock is
        # insufficient when two old configs launch separate MCP processes.
        with self.lock, self.db:
            claimed = (
                self.db.execute(
                    "INSERT OR IGNORE INTO operations VALUES(?,?,?,?)", (self.scope, key, request_digest, encode(value))
                ).rowcount
                == 1
            )
        return claimed

    def _lookup(self, key):
        operation_id(key)
        with self.lock:
            return self.db.execute(
                "SELECT digest,body FROM operations WHERE scope=? AND id=?", (self.scope, key)
            ).fetchone()

    def _task(self, handle):
        from spl._client import RemoteRun, RemoteResult
        from spl.daemon_client import ClientError

        with self.lock:
            rows = self.db.execute("SELECT id,digest,body FROM operations WHERE scope=?", (self.scope,)).fetchall()
        selected = next((r for r in rows if decode(r[2])["id"] == handle), None)
        if selected is None:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        value = decode(selected[2])
        if not value.get("sdk_run_id"):
            return value
        try:
            run = RemoteRun(self.client, {"id": value["sdk_run_id"]}, server_side=bool(self.target))
            state = run.refresh()
            value["state"] = state["status"]
            value["error"] = state.get("error")
            if state["status"] == "succeeded":
                value["result"] = RemoteResult(run=state, payload=run.result(), mode=run.mode).output
        except ClientError as exc:
            raise LocalFailure("mcp_worker_scope_unavailable", 409) from exc
        return self._save(selected[0], selected[1], value)

    def stored_history(self):
        with self.lock:
            rows = self.db.execute(
                "SELECT body FROM operations WHERE scope=? ORDER BY rowid DESC LIMIT 200", (self.scope,)
            ).fetchall()
        return [decode(row[0]) for row in rows]

    def history(self):
        return [self._task(t["id"]) for t in self.stored_history()]

    def sdk_history(self):
        if not self.target:
            return []
        ids = {record.get("remote_object_id") for record in self.records.values()}
        return [
            r
            for r in self.client._daemon.list_remote_runs()
            if r.get("object_id") in ids and r.get("target_machine_id") == self.target
        ]

    def call(self, method, params, *, agent_context=None):
        from spl.daemon_client import ClientError

        if method == "handshake":
            return {"ready": True}
        if method == "catalog":
            return {"tools": self._tools()}
        if method == "start":
            if set(params) != {"operation_id", "name", "arguments"}:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            key = params["operation_id"]
            operation_id(key)
            request_digest = digest(params)
            with self.lock:
                prior = self._lookup(key)
                if prior:
                    if prior[0] != request_digest:
                        raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                    return self._task(decode(prior[1])["id"])
                name = params["name"]
                record = self.records.get(name)
                if record is None or type(params["arguments"]) is not dict:
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                selected = next((t for t in self._tools() if t["name"] == name), None)
                if selected is None:
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                schema = selected["inputSchema"]
                if not Draft202012Validator(schema).is_valid(params["arguments"]):
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
                value = {
                    "id": new_id(),
                    **(agent_context or {}),
                    "state": "unknown",
                    "result": None,
                    "error": None,
                    "target": self.target or "local",
                    "engine": "worker",
                    "name": name,
                    "function": record["entrypoint"],
                    "arguments": params["arguments"],
                    "created_at": time.time(),
                    "source": "MCP",
                    "duration_seconds": None,
                    "function_ref": {
                        "object_id": record["id"],
                        "version_id": record["version_id"],
                        "content_hash": record["content_hash"],
                    },
                    "notice": "Submission is durably recorded before dispatch. An uncertain response is never replayed.",
                }
                if not self._claim(key, request_digest, value):
                    prior = self._lookup(key)
                    if prior[0] != request_digest:
                        raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                    return self._task(decode(prior[1])["id"])
                selected_version = record.get("remote_version_id") if self.target else record["version_id"]
                if not selected_version:
                    raise LocalFailure("mcp_version_not_published", 409)
                try:
                    run = self.client.submit(
                        name,
                        kwargs=params["arguments"],
                        version_id=selected_version,
                        target_machine=self.target,
                        timeout_seconds=60,
                        keep=True,
                    )
                except ClientError as exc:
                    raise LocalFailure("mcp_worker_submission_unknown", 409) from exc
                value.update(sdk_run_id=run.id, state=run.status)
                return self._save(key, request_digest, value)
        if method == "operation":
            if set(params) != {"operation_id"}:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            row = self._lookup(params["operation_id"])
            return self._task(decode(row[1])["id"]) if row else {"state": "unknown", "accepted": False}
        if method in {"status", "result", "cancel"}:
            if set(params) != {"handle"}:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            task = self._task(params["handle"])
            if method == "cancel" and task["state"] not in {"succeeded", "failed", "cancelled", "stale"}:
                if not task.get("sdk_run_id"):
                    return {
                        **task,
                        "notice": "Submission identity is unconfirmed. No cancellation END is claimed and the effect will not be replayed.",
                    }
                from spl._client import RemoteRun

                self.client.cancel(RemoteRun(self.client, {"id": task["sdk_run_id"]}, server_side=bool(self.target)))
                return self._task(params["handle"])
            return task
        if method == "close":
            return {"disconnected": True, "tasks_cancelled": False}
        raise PersonalError(ErrorCode.SCOPE_DENIED)

    def close(self):
        self.db.close()
