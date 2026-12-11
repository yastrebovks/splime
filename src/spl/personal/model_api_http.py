"""A bounded text-only Chat Completions adapter over the existing model owner."""

import asyncio
import base64
import json
import math
import struct
import time
from copy import deepcopy
from threading import Event
from quart import Response, g, jsonify, request
from quart.asgi import ASGIHTTPConnection
from .errors import PersonalError
from .local_python.service import PythonFailure
from .model_api import ModelAPIError, error
from .model_catalog import ModelError
from .validation import loads
from .local_ai import checked_tools
from .inference_adapter import output_schema

TERMINAL = {"succeeded", "failed", "cancelled", "unknown", "interrupted"}


def chat_value(body, connection):
    keys = {
        "model",
        "messages",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "response_format",
        "stream",
        "stream_options",
        "max_tokens",
        "max_completion_tokens",
        "temperature",
        "top_p",
        "stop",
        "reasoning_effort",
    }
    if type(body) is not dict or not {"model", "messages"} <= set(body) or set(body) - keys:
        error(
            "unsupported_parameter",
            "Use the documented text-only Chat Completions parameters; unsupported parameters are not ignored.",
        )
    if not isinstance(body["model"], str):
        error("invalid_model", "Choose a model ID.")
    if type(body.get("stream", False)) is not bool:
        error("invalid_stream", "stream must be true or false.")
    messages = deepcopy(body["messages"])
    if not isinstance(messages, list) or not 1 <= len(messages) <= 128:
        error("invalid_messages", "Use1–128 text chat messages.")
    for m in messages:
        if (
            type(m) is not dict
            or set(m) - {"role", "content", "tool_calls", "tool_call_id", "reasoning_content"}
            or not isinstance(m.get("role"), str)
            or m["role"] not in {"system", "developer", "user", "assistant", "tool"}
        ):
            error("invalid_messages", "Use bounded standard text messages.")
        if m["role"] == "developer":
            m["role"] = "system"
        content = m.get("content")
        if isinstance(content, list):
            if not content or any(
                type(p) is not dict
                or set(p) != {"type", "text"}
                or p["type"] != "text"
                or not isinstance(p["text"], str)
                for p in content
            ):
                error(
                    "unsupported_modality",
                    "Only text message content is supported; images, audio, files and remote URLs are unavailable.",
                )
            content = "".join(p["text"] for p in content)
            m["content"] = content
        if not isinstance(content, str) and not (content is None and m["role"] == "assistant" and m.get("tool_calls")):
            error("invalid_messages", "Message content must be text, or null for an assistant tool call.")
        if "reasoning_content" in m and not isinstance(m["reasoning_content"], str):
            error("invalid_messages", "Reasoning history must be text.")
        if "tool_call_id" in m and not isinstance(m["tool_call_id"], str):
            error("invalid_messages", "Use a text tool call ID.")
        if "tool_calls" in m:
            if m["role"] != "assistant" or not isinstance(m["tool_calls"], list) or len(m["tool_calls"]) > 32:
                error("invalid_messages", "Use up to32 assistant function calls.")
            for call in m["tool_calls"]:
                if (
                    type(call) is not dict
                    or set(call) != {"id", "type", "function"}
                    or call["type"] != "function"
                    or not isinstance(call["id"], str)
                    or type(call["function"]) is not dict
                    or set(call["function"]) != {"name", "arguments"}
                    or not isinstance(call["function"]["name"], str)
                    or not isinstance(call["function"]["arguments"], str)
                ):
                    error("invalid_messages", "Use standard function-call history with JSON arguments as a string.")
    tools = deepcopy(body.get("tools", []))
    if not isinstance(tools, list):
        error("tools_invalid", "tools must be an array.")
    for tool in tools:
        if type(tool) is not dict or set(tool) != {"type", "function"} or type(tool.get("function")) is not dict:
            error("tools_invalid", "Only function tools are supported.")
        function = tool["function"]
        if "strict" in function:
            if type(function["strict"]) is not bool:
                error("tools_invalid", "Function strict must be a boolean.")
            function.pop("strict")
    try:
        checked_tools(tools)
    except PythonFailure as exc:
        error(exc.code, exc.public_message)
    choice = body.get("tool_choice", "auto" if tools else "none")
    if isinstance(choice, dict):
        if (
            set(choice) != {"type", "function"}
            or choice["type"] != "function"
            or type(choice["function"]) is not dict
            or set(choice["function"]) != {"name"}
        ):
            error("tool_choice_invalid", "Choose auto, none, required or one declared function.")
        name = choice["function"]["name"]
        selected = [t for t in tools if t["function"]["name"] == name]
        if len(selected) != 1:
            error("tool_choice_invalid", "The chosen function must be declared in tools.")
        tools = selected
        choice = "required"
    if not isinstance(choice, str) or choice not in {"auto", "none", "required"}:
        error("tool_choice_invalid", "Choose auto, none, required or one declared function.")
    if choice == "required" and not tools:
        error("tool_choice_invalid", "Declare a function before requiring a tool call.")
    if type(body.get("parallel_tool_calls", False)) is not bool:
        error("parallel_tool_calls_invalid", "parallel_tool_calls must be a boolean.")
    maximum = body.get("max_completion_tokens", body.get("max_tokens", 512))
    if "max_tokens" in body and "max_completion_tokens" in body:
        error("invalid_tokens", "Provide max_tokens or max_completion_tokens, not both.")
    if type(maximum) is not int or not 1 <= maximum <= 8192:
        error("invalid_tokens", "Choose1–8192 output tokens, including reasoning.")
    effort = body.get("reasoning_effort", "none")
    if not isinstance(effort, str) or effort not in {"none", "medium"}:
        error("unsupported_reasoning_effort", "This local API supports none and medium only.")
    options = {
        "tool_choice": choice,
        "parallel_tool_calls": body.get("parallel_tool_calls", False),
        "allow_length": True,
        "check_context": True,
    }
    for name, minimum, maximum_value in [("temperature", 0, 2), ("top_p", 0, 1)]:
        if name in body:
            v = body[name]
            if (
                type(v) not in (int, float)
                or not math.isfinite(v)
                or not minimum <= v <= maximum_value
                or name == "top_p"
                and v == 0
            ):
                error("invalid_sampling", name + " is outside its supported range.")
            options[name] = v
    if "stop" in body:
        stop = body["stop"]
        values = [stop] if isinstance(stop, str) else stop
        if (
            not isinstance(values, list)
            or not 1 <= len(values) <= 4
            or any(not isinstance(s, str) or not 1 <= len(s.encode()) <= 128 for s in values)
        ):
            error("invalid_stop", "Use up to4 nonempty stop strings, each at most128 bytes.")
        options["stop"] = stop
    value = {
        "profile_id": body["model"],
        "session_id": "model-api-" + connection,
        "messages": messages,
        "tools": tools,
        "max_tokens": maximum,
        "cache": True,
        "thinking": "on" if effort == "medium" else "off",
        "generation_options": options,
    }
    if "response_format" in body:
        rf = body["response_format"]
        if rf == {"type": "text"}:
            pass
        elif type(rf) is dict and set(rf) == {"type", "json_schema"} and rf["type"] == "json_schema":
            js = rf["json_schema"]
            if (
                type(js) is not dict
                or not {"name", "schema"} <= set(js)
                or set(js) - {"name", "schema", "strict", "description"}
                or not isinstance(js["name"], str)
                or not 1 <= len(js["name"]) <= 64
                or "strict" in js
                and type(js["strict"]) is not bool
                or "description" in js
                and not isinstance(js["description"], str)
            ):
                error(
                    "response_format_invalid",
                    "Provide json_schema with name, bounded schema and optional boolean strict.",
                )
            if tools:
                error("schema_with_tools", "Use structured output on a final response without tools.")
            try:
                value["schema"] = deepcopy(output_schema(js["schema"]))
            except ModelError:
                error(
                    "response_format_invalid",
                    "Use a bounded inline JSON object schema with additionalProperties false.",
                )
        else:
            error(
                "response_format_invalid",
                "Use text or a bounded strict JSON object schema. json_object mode is not supported.",
            )
    stream_options = body.get("stream_options", {})
    if (
        type(stream_options) is not dict
        or set(stream_options) - {"include_usage"}
        or type(stream_options.get("include_usage", False)) is not bool
        or stream_options
        and not body.get("stream")
    ):
        error("invalid_stream_options", "Use include_usage with stream=true.")
    return value, body.get("stream", False), stream_options.get("include_usage", False)


def embedding_value(body):
    if (
        type(body) is not dict
        or not {"model", "input"} <= set(body)
        or set(body) - {"model", "input", "encoding_format", "dimensions"}
    ):
        error("unsupported_parameter", "Provide model, text input, optional encoding_format and dimensions1024.")
    if not isinstance(body["model"], str):
        error("invalid_model", "Choose an embedding model ID.")
    texts = [body["input"]] if isinstance(body["input"], str) else body["input"]
    if (
        not isinstance(texts, list)
        or not 1 <= len(texts) <= 16
        or any(not isinstance(t, str) or not 0 < len(t.encode()) <= 8192 for t in texts)
    ):
        error("invalid_input", "Use1–16 texts of at most8KiB; token-ID inputs are not supported.")
    encoding = body.get("encoding_format", "float")
    if not isinstance(encoding, str) or encoding not in {"float", "base64"}:
        error("encoding_format_invalid", "Choose float or base64 encoding.")
    if "dimensions" in body and (type(body["dimensions"]) is not int or body["dimensions"] != 1024):
        error("dimensions_invalid", "This embedding profile provides1024 dimensions; vectors are not sliced.")
    return {"profile_id": body["model"], "texts": texts}, encoding


def usage(g):
    if not g.get("usage_confirmed"):
        error("usage_unproven", "The native runtime did not confirm token usage.", 502)
    return {
        "prompt_tokens": g["input_tokens"],
        "completion_tokens": g["output_tokens"],
        "total_tokens": g["input_tokens"] + g["output_tokens"],
    }


def completed(g):
    if g["state"] != "succeeded" or not g["request_end_confirmed"]:
        failure = ModelAPIError(
            g.get("error_code") or "inference_failed",
            413
            if g.get("error_code") == "model_response_budget"
            else 400
            if g.get("error_code") == "context_length_exceeded"
            else 409
            if g.get("error_code")
            in {
                "model_capacity",
                "model_not_ready",
                "model_deleted",
                "model_estimate_unavailable",
                "model_profile_changed",
            }
            else 408
            if g.get("error_code") == "model_queue_timeout"
            else 502,
            g.get("error") or "The model request did not finish with confirmed END.",
        )
        failure.response_details = {
            "generation_id": g["id"],
            "handle": "generation:" + g["id"],
            "request_end_confirmed": g.get("request_end_confirmed", False),
            "limit_reason": g.get("limit_reason"),
            "response_accounting": g.get("response_accounting"),
            "partial": g.get("partial_response") or {"text": g.get("text", ""), "reasoning": g.get("reasoning", "")},
            "usage": {
                "prompt_tokens": g.get("input_tokens", 0),
                "completion_tokens": g.get("output_tokens", 0),
                "confirmed": g.get("usage_confirmed", False),
                "observed": g.get("observed_usage"),
            },
        }
        raise failure
    usage(g)
    return g


def calls(g):
    return [
        {
            "id": c["id"],
            "type": "function",
            "function": {
                "name": c["name"],
                "arguments": json.dumps(c["arguments"], ensure_ascii=False, allow_nan=False),
            },
        }
        for c in g["tool_calls"]
    ]


def completion(g):
    completed(g)
    message = {"role": "assistant", "content": g["text"] or (None if g["tool_calls"] else "")}
    if g["reasoning"]:
        message["reasoning_content"] = g["reasoning"]
    if g["tool_calls"]:
        message["tool_calls"] = calls(g)
    return {
        "id": "chatcmpl-" + g["id"],
        "object": "chat.completion",
        "created": int(g["created_at"]),
        "model": g["profile_id"],
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": "tool_calls" if g["tool_calls"] else g["finish_reason"],
                "logprobs": None,
            }
        ],
        "usage": usage(g),
    }


def chunk(g, delta=None, finish=None, with_usage=False):
    result = {
        "id": "chatcmpl-" + g["id"],
        "object": "chat.completion.chunk",
        "created": int(g["created_at"]),
        "model": g["profile_id"],
        "choices": []
        if with_usage
        else [{"index": 0, "delta": delta or {}, "finish_reason": finish, "logprobs": None}],
    }
    if with_usage:
        result["usage"] = usage(g)
    return "data: " + json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n\n"


def register(app, service, auth, envelope):
    api = service.model_api
    prefix = "/personal/v1/model-api/connections"

    class ModelHTTP(ASGIHTTPConnection):
        async def __call__(self, receive, send):
            def cancel_control():
                control = self.scope.get("_spl_model_api_request")
                if control:
                    control["cancel"].set()
                    if control["request"] is not None:
                        api.cancel(control["request"])

            async def observed_receive():
                message = await receive()
                if message["type"] == "http.disconnect":
                    cancel_control()
                return message

            try:
                await super().__call__(observed_receive, send)
            finally:
                cancel_control()

    app.asgi_http_class = ModelHTTP

    async def new_request(connection, profile, operation):
        control = {"cancel": Event(), "request": None}
        request.scope["_spl_model_api_request"] = control

        def create():
            saved = api.new_request(connection, profile, operation)
            control["request"] = saved
            if control["cancel"].is_set():
                api.cancel(saved)
            return saved

        return await asyncio.to_thread(create)

    async def read_body():
        if request.args:
            error("unsupported_parameter", "Query parameters are not supported on this endpoint.")
        if request.mimetype != "application/json":
            error("invalid_request", "Send application/json.")
        raw = await request.get_data()
        body = loads(raw)
        if type(body) is not dict:
            error("invalid_request", "Send a JSON object.")
        return body

    def observe(r):
        api.live(r)
        return api.snapshot(r)

    async def wait_native(r):
        while True:
            g = await asyncio.to_thread(observe, r)
            if g["state"] in TERMINAL:
                return g
            await asyncio.sleep(0.05)

    @app.get(prefix)
    async def api_connections():
        return jsonify(envelope(await asyncio.to_thread(api.list)))

    @app.post(prefix)
    async def api_create():
        return jsonify(envelope(await asyncio.to_thread(api.create, await read_body())))

    @app.post(prefix + "/<entity>/revoke")
    async def api_revoke(entity):
        return jsonify(envelope(await asyncio.to_thread(api.revoke, entity, await read_body())))

    @app.get(prefix + "/<entity>/config")
    async def api_config(entity):
        if set(request.args) - {"mcp_connection"} or any(len(request.args.getlist(k)) != 1 for k in request.args):
            error("unsupported_parameter", "Select at most one existing MCP connection.")
        return jsonify(
            envelope(await asyncio.to_thread(api.config, entity, auth.origin, request.args.get("mcp_connection")))
        )

    @app.get("/v1/generations/<entity>/metadata")
    async def generation_metadata(entity):
        if request.args:
            error("unsupported_parameter", "Query parameters are not supported.")
        return jsonify(await asyncio.to_thread(api.metadata, g.model_api_connection["id"], entity))

    @app.get("/v1/models")
    async def models():
        if request.args:
            error("unsupported_parameter", "Query parameters are not supported.")
        return jsonify(await asyncio.to_thread(api.models, g.model_api_connection["id"]))

    @app.post("/v1/chat/completions")
    async def chat():
        connection = g.model_api_connection["id"]
        value, stream, include_usage = chat_value(await read_body(), connection)
        r = await new_request(connection, value["profile_id"], "chat")
        transferred = False
        try:
            native = await asyncio.to_thread(api.start, r, value)
            if not stream:
                final = await wait_native(r)
                api.live(r)
                return jsonify(completion(final))

            async def events():
                previous_text = previous_reasoning = ""
                last_keepalive = time.monotonic()
                try:
                    yield chunk(native, {"role": "assistant", "content": ""})
                    while True:
                        current = await asyncio.to_thread(observe, r)
                        for key, old in [("text", previous_text), ("reasoning", previous_reasoning)]:
                            text = current[key]
                            if not text.startswith(old):
                                error(
                                    "stream_state_invalid", "The native stream changed an already emitted prefix.", 502
                                )
                            if text != old:
                                yield chunk(
                                    current, {"content" if key == "text" else "reasoning_content": text[len(old) :]}
                                )
                        previous_text, previous_reasoning = current["text"], current["reasoning"]
                        if current["state"] in TERMINAL:
                            api.live(r)
                            completed(current)
                            if current["tool_calls"]:
                                yield chunk(
                                    current, {"tool_calls": [{"index": i, **c} for i, c in enumerate(calls(current))]}
                                )
                            yield chunk(
                                current, finish="tool_calls" if current["tool_calls"] else current["finish_reason"]
                            )
                            if include_usage:
                                yield chunk(current, with_usage=True)
                            yield "data: [DONE]\n\n"
                            return
                        if time.monotonic() - last_keepalive >= 10:
                            yield ": waiting for the local model\n\n"
                            last_keepalive = time.monotonic()
                        await asyncio.sleep(0.05)
                except (PythonFailure, ModelError, PersonalError, OSError, ValueError) as exc:
                    message = getattr(
                        exc,
                        "public_message",
                        "The local model stream did not complete. No successful END was reported.",
                    )
                    yield (
                        "data: "
                        + json.dumps(
                            {
                                "error": {
                                    "message": message,
                                    "type": "server_error",
                                    "code": getattr(exc, "code", "inference_failed"),
                                    "param": None,
                                    **getattr(exc, "response_details", {}),
                                }
                            }
                        )
                        + "\n\n"
                    )
                finally:
                    api.cancel(r)

            response = Response(events(), content_type="text/event-stream")
            response.timeout = 2400
            transferred = True
            return response
        finally:
            if not transferred:
                api.cancel(r)

    @app.post("/v1/embeddings")
    async def embeddings():
        value, encoding = embedding_value(await read_body())
        r = await new_request(g.model_api_connection["id"], value["profile_id"], "embeddings")
        try:
            await asyncio.to_thread(api.start, r, value)
            g0 = completed(await wait_native(r))
            rows = []
            for i, vector in enumerate(g0["vectors"]):
                encoded = (
                    base64.b64encode(struct.pack("<" + str(len(vector)) + "f", *vector)).decode()
                    if encoding == "base64"
                    else vector
                )
                rows.append({"object": "embedding", "index": i, "embedding": encoded})
            u = usage(g0)
            api.live(r)
            return jsonify(
                {
                    "id": "embd-" + g0["id"],
                    "object": "list",
                    "model": g0["profile_id"],
                    "data": rows,
                    "usage": {"prompt_tokens": u["prompt_tokens"], "total_tokens": u["total_tokens"]},
                }
            )
        finally:
            api.cancel(r)

    from .model_api_task_http import register as register_tasks

    register_tasks(app, api, new_request)
