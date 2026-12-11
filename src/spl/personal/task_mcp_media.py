"""Connection-bound MCP media; no paths or alternative execution authority."""

import base64
import hashlib
import hmac
import time
from copy import deepcopy
from urllib.parse import urlencode
from .local_python.service import PythonFailure
from .validation import canonical, new_id
from .media import CHUNK_BYTES

MAX_MEDIA = 10 << 20


def put(backend, params):
    if backend.connection is None:
        raise PythonFailure("media_scope_denied", 403, "Use an explicit scoped MCP connection for media uploads.")
    if (
        type(params) is not dict
        or set(params) != {"operation_id", "filename", "base64"}
        or not isinstance(params["base64"], str)
        or not 1 <= len(params["base64"]) <= MAX_MEDIA
    ):
        raise PythonFailure(
            "task_input_too_large",
            413,
            "Provide filename, operation_id and base64 text up to 10 MiB. Filesystem paths and remote URLs are unavailable.",
        )
    try:
        raw = base64.b64decode(params["base64"], validate=True)
    except (ValueError, TypeError):
        raise PythonFailure("task_unsupported_input", 422, "Use canonical base64 media data.") from None
    service = backend.service
    connection = backend.connection
    scope = ("mcp", connection)
    service.registry_mcp.connection(connection)
    service.local_python._mutation()
    row = service.media.start(
        {"operation_id": params["operation_id"], "filename": params["filename"], "bytes": len(raw)}, scope
    )
    if row["state"] == "ready":
        row = service.media.finish(row["id"], hashlib.sha256(raw).hexdigest(), scope)
        return {k: row[k] for k in ("media_ref", "bytes", "media_type", "filename")}
    for offset in range(0, len(raw), CHUNK_BYTES):
        service.registry_mcp.connection(connection)
        part = raw[offset : offset + CHUNK_BYTES]
        service.media.chunk(row["id"], part, offset, hashlib.sha256(part).hexdigest(), scope)
    row = service.media.finish(row["id"], hashlib.sha256(raw).hexdigest(), scope)
    service.registry_mcp.connection(connection)
    return {k: row[k] for k in ("media_ref", "bytes", "media_type", "filename")}


def signature(manager, connection, ref, until):
    saved = manager.connection(connection)
    key = manager.service.mcp.secrets.get(saved["secret_ref"])
    if type(until) is not int or until > saved["expires_at"] or not time.time() < until <= time.time() + 301:
        raise PythonFailure(
            "media_link_expired",
            401,
            "This media link expired. Read the result through its active MCP connection again.",
        )
    return hmac.new(
        key.encode(), canonical({"connection": connection, "ref": ref, "until": until}), hashlib.sha256
    ).hexdigest()


def authorize(manager, ref, params):
    if set(params) != {"connection", "until", "token"} or any(len(params.getlist(k)) != 1 for k in params):
        raise PythonFailure("media_scope_denied", 403, "Use the scoped expiring media link.")
    try:
        until = int(params["until"])
    except ValueError:
        raise PythonFailure("media_scope_denied", 403, "Use the scoped expiring media link.") from None
    expected = signature(manager, params["connection"], ref, until)
    if not hmac.compare_digest(expected, params["token"]):
        raise PythonFailure("media_scope_denied", 403, "This media link is outside the connection scope.")
    scope = ("mcp", params["connection"])
    manager.service.media.resolve(ref, scope)
    return scope


def result(backend, value):
    if (
        backend.connection is None
        or value.get("state") != "succeeded"
        or not value.get("exit_confirmed", value.get("end_confirmed", False))
    ):
        return value, []
    # The handle is checked against the exact connection and pinned export.
    checked = backend._task(value["id"])
    service = backend.service
    manager = service.registry_mcp
    connection = backend.connection
    source = ("agent" if checked.get("kind") == "agent" else "function", value["id"])
    target = ("mcp", connection)
    grants = {}
    contents = []
    descriptors = []

    def walk(node):
        if isinstance(node, str) and node.startswith("media:"):
            if node in grants:
                return grants[node]
            obj = service.media.grant(node, source, target)
            ref = obj["media_ref"]
            grants[node] = ref
            item = {k: obj.get(k) for k in ("media_ref", "media_type", "bytes", "duration_s", "width", "height")}
            if obj["media_type"].startswith("image/") and obj["bytes"] <= MAX_MEDIA:
                with service.media.opened(ref, target) as (stream, _):
                    raw = stream.read(MAX_MEDIA + 1)
                if len(raw) > MAX_MEDIA:
                    raise PythonFailure("task_input_too_large", 413, "The image exceeds the MCP image limit.")
                contents.append(
                    {"type": "image", "mimeType": obj["media_type"], "data": base64.b64encode(raw).decode()}
                )
            else:
                origin = getattr(manager, "origin", None)
                if not origin:
                    raise PythonFailure(
                        "media_link_unavailable", 409, "Keep the loopback Personal controller running to read media."
                    )
                saved = manager.connection(connection)
                until = min(int(saved["expires_at"]), int(time.time()) + 300)
                item["url"] = (
                    origin
                    + "/mcp-media/"
                    + ref
                    + "?"
                    + urlencode(
                        {"connection": connection, "until": until, "token": signature(manager, connection, ref, until)}
                    )
                )
                item["expires_at"] = until
            descriptors.append(item)
            return ref
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    detached = deepcopy(value)
    detached["result"] = walk(detached.get("result"))
    if descriptors:
        detached["media"] = descriptors
    manager.connection(connection)
    return detached, contents


def register(app, manager, origin):
    import asyncio
    import re
    from quart import Response, g, request

    manager.origin = origin

    @app.get("/mcp-media/<ref>")
    async def get_media(ref):
        scope = g.mcp_media_scope
        media = manager.service.media
        obj = media.resolve(ref, scope)
        size = obj["bytes"]
        start = 0
        end = size - 1
        status = 200
        if request.headers.get("Range"):
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", request.headers["Range"])
            if not match or not any(match.groups()):
                return Response(status=416, headers={"Content-Range": "bytes */" + str(size)})
            left, right = match.groups()
            if left:
                start = int(left)
                end = min(size - 1, int(right)) if right else size - 1
            else:
                start = max(0, size - int(right))
            if start >= size or end < start:
                return Response(status=416, headers={"Content-Range": "bytes */" + str(size)})
            status = 206
        connection = scope[1]
        until = int(request.args["until"])

        async def chunks():
            with media.opened(ref, scope) as (stream, _):
                stream.seek(start)
                remaining = end - start + 1
                while remaining:
                    manager.connection(connection)
                    if time.time() >= until:
                        raise PythonFailure("media_link_expired", 401, "The scoped media link expired during transfer.")
                    raw = await asyncio.to_thread(stream.read, min(256 << 10, remaining))
                    if not raw:
                        return
                    remaining -= len(raw)
                    yield raw

        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(end - start + 1),
            "Content-Disposition": 'attachment; filename="media"',
        }
        if status == 206:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        return Response(chunks(), status=status, content_type=obj["media_type"], headers=headers)
