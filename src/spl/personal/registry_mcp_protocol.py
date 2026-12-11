"""Shared MCP protocol for registry Functions and scoped legacy adapters."""

from __future__ import annotations
import base64
import hashlib
import hmac
import secrets
import time
from typing import Any
from uuid import uuid4
from .errors import ErrorCode, PersonalError
from .local_auth import LocalFailure
from .solutions12 import closed
from .validation import canonical, digest, loads

PROTOCOL = "2025-11-25"
UUID = {"type": "string", "pattern": "^[a-f0-9]{8}-[a-f0-9]{4}-7[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$"}
HANDLE = {"type": "string", "minLength": 32, "maxLength": 64}
REF = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id", "revision", "digest"],
    "properties": {
        "id": UUID,
        "revision": {"type": "integer", "minimum": 1},
        "digest": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
    },
}


def object_schema(properties: dict[str, Any]) -> dict[str, Any]:
    return dict(type="object", additionalProperties=False, properties=properties, required=list(properties))


def literal_schema(value: Any) -> Any:
    """Inline the only allowed local artifact ref; no remote schema retrieval."""
    if isinstance(value, dict):
        if value == {"$ref": "#/$defs/artifact_pin"}:
            return object_schema(dict(id=UUID, sha256=dict(type="string", pattern="^[a-f0-9]{64}$")))
        return {k: literal_schema(v) for k, v in value.items()}
    if isinstance(value, list):
        return [literal_schema(v) for v in value]
    return value


STATIC = [
    ("splime_describe", "Describe the selected solution version", {"solution_ref": REF}),
    ("splime_operation", "Check an earlier operation after a lost response", {"operation_key": UUID}),
    ("splime_status", "Read task status and total budget usage", {"handle": HANDLE}),
    ("splime_result", "Read the verified saved task result", {"handle": HANDLE}),
    ("splime_artifact", "Read an authorized artifact from this task", {"handle": HANDLE, "artifact_id": UUID}),
    (
        "splime_cancel",
        "Stop a task; completed external actions cannot be undone",
        {"handle": HANDLE, "expected_revision": {"type": "integer", "minimum": 1}},
    ),
]


class Protocol:
    def __init__(self, remote: Any, sdk_version: str):
        self.remote, self.sdk_version = remote, sdk_version
        self.initialized = False
        self.ready = False
        self.cursor_key = secrets.token_bytes(32)

    @staticmethod
    def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
        return dict(jsonrpc="2.0", id=request_id, error=dict(code=code, message=message))

    @staticmethod
    def _tool_name(item: dict[str, Any]) -> str:
        ref = item["solution_ref"]
        return "solution_" + ref["id"].replace("-", "") + "_r" + str(ref["revision"])

    def _tools(self):
        if not getattr(self.remote, "registry", False):
            return self._legacy_tools()
        tools = self.remote.call("catalog", {})["tools"]
        controls = registry_controls(
            getattr(self.remote, "cancel_available", True), getattr(self.remote, "answer_available", False)
        )
        if getattr(self.remote, "media_available", False):
            controls.append(
                {
                    "name": "splime_media_put",
                    "description": "Upload base64 media text up to 10 MiB into this connection scope. Reuse operation_id after a lost response. No file paths or URLs.",
                    "inputSchema": object_schema(
                        {
                            "operation_id": {"type": "string", "format": "uuid"},
                            "filename": {"type": "string", "maxLength": 255},
                            "base64": {"type": "string", "minLength": 1, "maxLength": 10 << 20},
                        }
                    ),
                }
            )
        return tools + controls, {t["name"]: t for t in tools}

    def _legacy_tools(self) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        catalog = self.remote.call("catalog", {})
        tools = [
            dict(
                name=name,
                title=title,
                description=title,
                inputSchema=object_schema(properties),
                annotations=dict(
                    readOnlyHint=name != "splime_cancel", destructiveHint=name == "splime_cancel", openWorldHint=False
                ),
            )
            for name, title, properties in STATIC
        ]
        exports = {}
        if len(catalog["exports"]) > 16:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        for item in catalog["exports"]:
            name = self._tool_name(item)
            schema = object_schema(
                dict(
                    operation_key=UUID,
                    arguments=dict(
                        allOf=[literal_schema(item["input_schema"]), literal_schema(item["argument_constraints"])]
                    ),
                )
            )
            tool = dict(
                name=name,
                title=item["title"],
                description="Create a task for this approved solution version in the selected scope. Reuse the same operation_key after a lost response. Returns a handle; waiting and cancellation use separate tools.",
                inputSchema=schema,
                annotations=dict(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
                execution=dict(taskSupport="forbidden"),
            )
            if len(canonical(tool)) > 32768:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            tools.append(tool)
            exports[name] = item
        return tools, exports

    def _cursor(self, offset: int, fingerprint: str) -> str:
        raw = canonical(dict(offset=offset, fingerprint=fingerprint))
        return (
            base64.urlsafe_b64encode(raw).decode().rstrip("=")
            + "."
            + hmac.new(self.cursor_key, raw, hashlib.sha256).hexdigest()
        )

    def _offset(self, cursor: str, fingerprint: str) -> int:
        if not isinstance(cursor, str) or len(cursor) > 512:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        try:
            value, signature = cursor.split(".")
            raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
            if not hmac.compare_digest(signature, hmac.new(self.cursor_key, raw, hashlib.sha256).hexdigest()):
                raise ValueError
            data = loads(raw, max_bytes=512)
            if (
                set(data) != {"offset", "fingerprint"}
                or data["fingerprint"] != fingerprint
                or type(data["offset"]) is not int
                or not 0 <= data["offset"] <= (1000 if getattr(self.remote, "registry", False) else 32)
            ):
                raise ValueError
            return data["offset"]
        except (ValueError, KeyError, PersonalError):
            raise PersonalError(ErrorCode.INVALID_SCHEMA) from None

    def handle(self, message: Any) -> dict[str, Any] | None:
        if (
            type(message) is not dict
            or message.get("jsonrpc") != "2.0"
            or not isinstance(message.get("method"), str)
            or set(message) - {"jsonrpc", "id", "method", "params"}
        ):
            return self._error(None, -32600, "Invalid Request")
        notification = "id" not in message
        request_id = message.get("id")
        if not notification and (
            type(request_id) not in {str, int}
            or isinstance(request_id, str)
            and len(request_id) > 128
            or isinstance(request_id, int)
            and abs(request_id) > 9007199254740991
        ):
            return self._error(None, -32600, "Invalid Request")
        method, params = message["method"], message.get("params", {})
        if type(params) is not dict:
            return None if notification else self._error(request_id, -32602, "Invalid params")
        if notification:
            if method == "notifications/initialized" and self.initialized:
                self.ready = True
            # Request cancellation/lost transport is NOT a Task cancel.
            return None
        try:
            if method == "ping":
                closed(params, set())
                result = {}
            elif method == "initialize":
                if self.initialized:
                    return self._error(request_id, -32600, "Already initialized")
                if (
                    set(params) - {"protocolVersion", "capabilities", "clientInfo", "_meta"}
                    or not {"protocolVersion", "capabilities", "clientInfo"} <= set(params)
                    or not isinstance(params["protocolVersion"], str)
                    or type(params["capabilities"]) is not dict
                ):
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
                client = params["clientInfo"]
                if (
                    type(client) is not dict
                    or set(client) - {"name", "version", "title", "websiteUrl", "icons"}
                    or not isinstance(client.get("name"), str)
                    or not 1 <= len(client["name"]) <= 128
                    or not isinstance(client.get("version"), str)
                    or not 1 <= len(client["version"]) <= 128
                ):
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
                self.remote.call("handshake", dict(client=client))
                self.initialized = True
                # This server explicitly offers its pinned compatible profile;
                # a client that cannot support it must disconnect per lifecycle.
                result = dict(
                    protocolVersion=PROTOCOL,
                    capabilities=dict(tools=dict(listChanged=False)),
                    serverInfo=dict(name="splime-approved-solutions", version=self.sdk_version),
                    instructions=(
                        "Only owner-selected registry Functions are callable. For effects use splime_start with a durable operation_id. Use status/result/cancel on its saved handle. A lost response must not be blindly repeated. Disconnect does not cancel a task."
                        if getattr(self.remote, "registry", False)
                        else "Only the selected approved Solutions are callable. Keep a durable operation_key independent of request IDs. start returns a handle; use status/result/artifact/cancel. Disconnect does not cancel a Task."
                    ),
                )
            elif not self.ready:
                return self._error(request_id, -32002, "Server not initialized")
            elif method == "tools/list":
                if set(params) - {"cursor", "_meta"}:
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
                tools, _ = self._tools()
                fingerprint = digest(tools)
                offset = self._offset(params["cursor"], fingerprint) if "cursor" in params else 0
                if offset > len(tools):
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
                page_size = 50 if getattr(self.remote, "registry", False) else 4
                page, next_offset, size = [], offset, 0
                for tool in tools[offset : offset + page_size]:
                    encoded_size = len(canonical(tool))
                    if encoded_size > 32768:
                        raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
                    if page and size + encoded_size > 131072:
                        break
                    page.append(tool)
                    size += encoded_size
                    next_offset += 1
                result = dict(tools=page)
                if next_offset < len(tools):
                    result["nextCursor"] = self._cursor(next_offset, fingerprint)
            elif method == "tools/call":
                if (
                    set(params) - {"name", "arguments", "_meta"}
                    or not isinstance(params.get("name"), str)
                    or type(params.get("arguments", {})) is not dict
                ):
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
                name, arguments = params["name"], params.get("arguments", {})
                try:
                    value = self._call(name, arguments)
                    media = []
                    if getattr(self.remote, "media_available", False) and name not in {
                        "splime_status",
                        "splime_media_put",
                    }:
                        value, media = self.remote.media_content(value)
                    result = dict(
                        content=[dict(type="text", text=canonical(value).decode()), *media],
                        structuredContent=value,
                        isError=bool(
                            getattr(self.remote, "registry", False)
                            and not registry_control(self.remote, name)
                            and value.get("state")
                            in {"failed", "cancelled", "timed_out", "interrupted", "unknown", "cancel_unknown", "stale"}
                        ),
                    )
                except (PersonalError, LocalFailure, OSError, ValueError, TimeoutError) as exc:
                    from .mcp_bridge14 import error_code

                    value = dict(error=dict(code=error_code(exc)))
                    result = dict(
                        content=[dict(type="text", text=canonical(value).decode())],
                        structuredContent=value,
                        isError=True,
                    )
            else:
                return self._error(request_id, -32601, "Method not found")
            return dict(jsonrpc="2.0", id=request_id, result=result)
        except (PersonalError, LocalFailure):
            return self._error(request_id, -32602, "Invalid params or unavailable scope")

    def _call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if getattr(self.remote, "registry", False):
            return registry_call(self.remote, name, arguments)
        if name == "splime_describe":
            closed(arguments, {"solution_ref"})
            _, exports = self._tools()
            for item in exports.values():
                if item["solution_ref"] == arguments["solution_ref"]:
                    return item
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        for known, _, properties in STATIC:
            if name == known:
                closed(arguments, set(properties))
                method = known.removeprefix("splime_")
                return self.remote.call(method, arguments)
        _, exports = self._tools()
        if name not in exports:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        closed(arguments, {"operation_key", "arguments"})
        return self.remote.call("invoke", dict(solution_ref=exports[name]["solution_ref"], **arguments))


REGISTRY_NAMES = frozenset(
    {
        "splime_start",
        "splime_status",
        "splime_result",
        "splime_cancel",
        "splime_operation",
        "splime_answer",
        "splime_media_put",
    }
)


def registry_control(remote, name):
    return (
        name in REGISTRY_NAMES
        and (name != "splime_answer" or getattr(remote, "answer_available", False))
        and (name != "splime_media_put" or getattr(remote, "media_available", False))
    )


def registry_controls(cancel_available=True, answer_available=False):
    uuid = {"type": "string", "format": "uuid"}
    fields = {
        "splime_start": {"operation_id": uuid, "name": {"type": "string"}, "arguments": {"type": "object"}},
        "splime_status": {"handle": {"type": "string"}},
        "splime_result": {"handle": {"type": "string"}},
        "splime_cancel": {"handle": {"type": "string"}},
        "splime_operation": {"operation_id": uuid},
    }
    if answer_available:
        fields["splime_answer"] = {
            "operation_id": uuid,
            "handle": {"type": "string"},
            "question_id": uuid,
            "pending_digest": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
            "text": {"type": "string", "minLength": 1, "maxLength": 8192},
        }
    return [
        {
            "name": name,
            "description": {
                "splime_start": "Start one approved Function. Reuse operation_id after a lost response; never blindly repeat effects.",
                "splime_status": "Read this scope's saved task status.",
                "splime_result": "Read this scope's saved task result; does not start work.",
                "splime_cancel": "Request cancellation; cancelled requires confirmed process END."
                if cancel_available
                else "Cancellation unavailable for active SDK worker runs; the current SDK has no stop API. This tool refuses rather than claiming the process ended.",
                "splime_operation": "Look up an earlier accepted operation without executing it.",
                "splime_answer": "Answer this connection's exact saved Agent question. Does not approve a Function call. Reuse operation_id after a lost response.",
            }[name],
            "inputSchema": object_schema(props),
        }
        for name, props in fields.items()
    ]


def registry_call(remote, name, arguments):
    if registry_control(remote, name):
        fields = {
            "splime_media_put": {"operation_id", "filename", "base64"},
            "splime_start": {"operation_id", "name", "arguments"},
            "splime_operation": {"operation_id"},
            "splime_answer": {"operation_id", "handle", "question_id", "pending_digest", "text"},
        }.get(name, {"handle"})
        closed(arguments, fields)
        return remote.call(name.removeprefix("splime_"), arguments)
    if name not in {t["name"] for t in remote.call("catalog", {})["tools"]}:
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    task = remote.call("start", {"operation_id": str(uuid4()), "name": name, "arguments": arguments})
    deadline = time.monotonic() + 60
    while task["state"] not in {
        "succeeded",
        "failed",
        "cancelled",
        "timed_out",
        "interrupted",
        "unknown",
        "cancel_unknown",
        "stale",
        "waiting_for_answer",
        "denied",
        "revoked",
        "budget_steps",
        "budget_tokens",
        "budget_time",
        "budget_tool_calls",
        "budget_depth",
        "budget_fanout",
    }:
        if time.monotonic() >= deadline:
            return {**task, "notice": "Still running. Use the saved handle; do not repeat this call."}
        time.sleep(0.05)
        task = remote.call("status", {"handle": task["id"]})
    return task
