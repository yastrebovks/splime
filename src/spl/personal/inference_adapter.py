"""Pinned native llama.cpp protocol. Only owned loopback servers, no URL input."""

from __future__ import annotations

import http.client
import json
import time
import socket
import sys
from threading import Event, Thread, Timer
from typing import Any, Callable

from jsonschema import Draft202012Validator, SchemaError
from referencing import Registry

from .model_catalog import ModelError
from .errors import PersonalError
from .validation import canonical, loads, digest
from .context_policy import redact

FAMILY = "llama.cpp"
BUILD = "b12063"
COMMIT = "2cbca389f515df455412dafa07e2b1359cc72a6d"
PROTOCOL = "native-v4-context09-deadline-erase"  # Modern stop_type plus legacy compatibility, strict end validation.
CAPABILITIES = {
    "tokenize": True,
    "structured_output": True,
    "streaming": True,
    "cancellation": "owned_tree_stop",
    "native_tools": False,
    "thinking": False,
    "chat_template": True,
    "prefix_cache": "bounded_same_runtime_sequence",
    "max_output_tokens": 512,
    "parallel_requests": 1,
}


def output_schema(schema: Any, *, max_bytes=8192, max_depth=8) -> dict[str, Any]:
    """A bounded data-only schema; no network refs, regex or executable validators."""
    if not isinstance(schema, dict) or len(canonical(schema)) > max_bytes:
        raise ModelError("output_schema_unsupported")
    allowed = {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "enum",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "description",
    }

    def walk(node: Any, depth: int = 0) -> None:
        if not isinstance(node, dict) or depth > max_depth or set(node) - allowed:
            raise ModelError("output_schema_unsupported")
        if node.get("type") == "object":
            props = node.get("properties", {})
            if not isinstance(props, dict) or node.get("additionalProperties") is not False:
                raise ModelError("output_schema_unsupported")
            for child in props.values():
                walk(child, depth + 1)
        elif node.get("type") == "array":
            if type(node.get("maxItems")) is not int or not 0 <= node["maxItems"] <= 9007199254740991:
                raise ModelError("output_schema_unsupported")
            walk(node.get("items"), depth + 1)
        elif node.get("type") not in {"string", "integer", "number", "boolean", "null"}:
            raise ModelError("output_schema_unsupported")

    walk(schema)
    if schema.get("type") != "object":
        raise ModelError("output_schema_unsupported")
    try:
        Draft202012Validator.check_schema(schema)
    except (SchemaError, TypeError, ValueError, RecursionError):
        raise ModelError("output_schema_unsupported") from None
    return schema


def validated_output(raw: str, schema: dict[str, Any], *, max_bytes=65536) -> dict[str, Any]:
    try:
        value = loads(raw.encode(), max_bytes=max_bytes)
        if not isinstance(value, dict) or not Draft202012Validator(schema, registry=Registry()).is_valid(value):
            raise ValueError
        return value
    except (PersonalError, TypeError, ValueError, RecursionError):
        raise ModelError("structured_output_invalid") from None


class BoundedConnection(http.client.HTTPConnection):
    def __init__(self, port: int, timeout: float, seconds: float):
        super().__init__("127.0.0.1", port, timeout=timeout)
        self.deadline = time.monotonic() + seconds
        self.last_socket: socket.socket | None = None
        self.interrupted: str | None = None

    def interrupt(self, code: str) -> None:
        self.interrupted = code
        sock = self.last_socket
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.close()

    def connect(self) -> None:
        if self.interrupted or time.monotonic() >= self.deadline:
            raise ModelError(self.interrupted or "inference_timeout")
        super().connect()
        self.last_socket = self.sock
        if self.interrupted or time.monotonic() >= self.deadline:
            self.interrupt(self.interrupted or "inference_timeout")
            raise ModelError(self.interrupted)


def deadline_timer(conn: BoundedConnection, seconds: float) -> Timer:
    # Compatibility for narrow existing users; the adapter uses InterruptWait.
    timer = Timer(seconds, lambda: conn.interrupt("inference_timeout"))
    timer.daemon = True
    timer.start()
    return timer


class InterruptWait:
    """Interrupt one socket; never resend a request or retry a buffered read."""

    def __init__(self, conn: BoundedConnection, cancelled: Callable[[], bool]):
        self.conn, self.cancelled = conn, cancelled
        self.done = Event()
        self.failure: BaseException | None = None
        self.thread = Thread(target=self.watch, name="runtime-deadline", daemon=True)

    def watch(self) -> None:
        while not self.done.is_set():
            try:
                if self.cancelled():
                    self.conn.interrupt("inference_cancelled")
                    return
            except BaseException as exc:
                self.failure = exc
                self.conn.interrupt(str(getattr(exc, "code", "inference_cancelled")))
                return
            if time.monotonic() >= self.conn.deadline:
                self.conn.interrupt("inference_timeout")
                return
            self.done.wait(min(0.025, max(0, self.conn.deadline - time.monotonic())))

    def check(self) -> None:
        if self.failure is not None:
            raise self.failure
        if self.conn.interrupted or time.monotonic() >= self.conn.deadline:
            raise ModelError(self.conn.interrupted or "inference_timeout")
        if self.cancelled():
            raise ModelError("inference_cancelled")

    def close(self) -> None:
        self.done.set()
        self.thread.join(0.5)
        if self.thread.is_alive():
            raise ModelError("runtime_wait_end_unknown")


def close_transport(conn: BoundedConnection, monitor: InterruptWait, response: Any) -> None:
    """Every independent close runs. A close failure never erases the primary."""
    primary = sys.exception()
    errors = []
    for phase, close in [
        ("wait_end", monitor.close),
        ("response_close", response.close if response is not None else lambda: None),
        ("connection_close", conn.close),
    ]:
        try:
            close()
        except BaseException as exc:
            errors.append(
                dict(
                    phase=phase,
                    type=type(exc).__name__,
                    code=str(getattr(exc, "code", "runtime_transport_cleanup_unknown")),
                    errno=getattr(exc, "errno", None),
                )
            )
    if errors:
        failure = primary or ModelError("runtime_transport_cleanup_unknown")
        failure.transport_cleanup = errors
        failure.physical_io_end_unknown = True
        raise failure


class LlamaAdapter:
    def __init__(self, port: int):
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ModelError("runtime_endpoint_invalid")
        self.port = port
        self.last_stop: dict[str, Any] | None = None
        self.last_raw = ""
        self.last_stats: dict[str, Any] = {}
        self.cache_namespace: str | None = None
        self.step_deadline: float | None = None
        self.step_cancelled: Callable[[], bool] = lambda: False
        self.last_diagnostic: dict[str, Any] = dict(
            sequence_index=None, phase="idle", status=None, cause=None, elapsed_ms=0, request_count=0
        )
        self.last_input_tokens: int | None = None
        self.last_cache_erase: dict[str, Any] | None = None

    def begin_step(
        self,
        index: int | None = None,
        *,
        seconds: float = 30,
        cancelled: Callable[[], bool] = lambda: False,
        deadline: float | None = None,
    ) -> None:
        if type(seconds) not in (int, float) or not 0 < seconds <= 120:
            raise ModelError("inference_timeout")
        now = time.monotonic()
        if deadline is not None and (type(deadline) not in (int, float) or not now < deadline <= now + 120):
            raise ModelError("inference_timeout")
        self.step_deadline = min(now + seconds, deadline) if deadline is not None else now + seconds
        self.step_started = time.monotonic()
        self.step_cancelled = cancelled
        self.last_stop = None
        self.last_raw = ""
        self.last_stats = {}
        self.last_input_tokens = None
        self.last_cache_erase = None
        self.last_diagnostic = dict(
            sequence_index=index, phase="step_start", status=None, cause=None, elapsed_ms=0, request_count=0
        )

    def _transport(self, phase: str, seconds: float, cancelled: Callable[[], bool] | None = None):
        started = time.monotonic()
        deadline = min(started + seconds, getattr(self, "step_deadline", None) or started + seconds)
        remaining = deadline - started
        if remaining <= 0:
            raise ModelError("inference_timeout")
        self.last_diagnostic.update(phase=phase, status=None, cause=None, elapsed_ms=0)
        conn = BoundedConnection(self.port, timeout=remaining, seconds=remaining)
        monitor = InterruptWait(conn, cancelled or getattr(self, "step_cancelled", lambda: False))
        monitor.check()
        monitor.thread.start()
        return conn, monitor, started

    def _failure(self, exc: BaseException, monitor: InterruptWait, started: float) -> None:
        try:
            monitor.check()
        except BaseException as interrupt:
            exc = interrupt
        code = str(getattr(exc, "code", "runtime_connection_lost"))
        if isinstance(exc, (socket.timeout, TimeoutError)):
            code = "inference_timeout"
        elif not isinstance(exc, ModelError) and monitor.failure is None:
            code = "runtime_connection_lost"
        self.last_diagnostic.update(
            cause=code,
            exception=type(exc).__name__[:80],
            elapsed_ms=int((time.monotonic() - started) * 1000),
            phase_elapsed_ms=int((time.monotonic() - started) * 1000),
            step_elapsed_ms=int((time.monotonic() - getattr(self, "step_started", started)) * 1000),
        )
        if isinstance(exc, ModelError) or monitor.failure is exc:
            raise exc
        raise ModelError(code) from None

    def json(
        self, path: str, value: Any = None, *, seconds: float = 2, cancelled: Callable[[], bool] | None = None
    ) -> Any:
        if path not in ("/health", "/tokenize", "/apply-template", "/slots/0?action=erase", "/slots"):
            raise ModelError("runtime_endpoint_invalid")
        phase = {
            "/health": "health",
            "/tokenize": "tokenize",
            "/apply-template": "template",
            "/slots/0?action=erase": "cache_erase",
            "/slots": "request_end",
        }[path]
        # Within a step all endpoints share its finite deadline; slow healthy
        # tokenization is not restricted by the standalone health budget.
        available = (
            max(0.001, self.step_deadline - time.monotonic()) if getattr(self, "step_deadline", None) else seconds
        )
        conn, monitor, started = self._transport(phase, available, cancelled)
        res = None
        try:
            monitor.check()
            self.last_diagnostic["request_count"] += 1
            conn.request(
                "GET" if value is None else "POST",
                path,
                None if value is None else canonical(value),
                {"Content-Type": "application/json", "Connection": "close"},
            )
            res = conn.getresponse()
            self.last_diagnostic["status"] = res.status
            raw = res.read(65537)
            monitor.check()
            if res.status != 200:
                self.last_diagnostic.update(
                    response_bytes=len(raw),
                    response_digest=digest(raw.hex()),
                    response_excerpt=redact(raw[:1024].decode("utf8", errors="replace")),
                )
                raise ModelError("runtime_http_refused")
            if len(raw) > 65536:
                raise ModelError("runtime_protocol_error")
            try:
                result = loads(raw, max_bytes=65536)
            except Exception:
                raise ModelError("runtime_protocol_error") from None
            self.last_diagnostic["elapsed_ms"] = self.last_diagnostic["phase_elapsed_ms"] = int(
                (time.monotonic() - started) * 1000
            )
            self.last_diagnostic["step_elapsed_ms"] = int(
                (time.monotonic() - getattr(self, "step_started", started)) * 1000
            )
            return result
        except BaseException as exc:
            self._failure(exc, monitor, started)
        finally:
            close_transport(conn, monitor, res)

    def apply_template(self, messages: list[dict[str, str]]) -> str:
        if (
            not isinstance(messages, list)
            or not 1 <= len(messages) <= 8
            or any(
                not isinstance(m, dict)
                or set(m) != {"role", "content"}
                or m["role"] not in {"system", "user", "assistant"}
                or not isinstance(m["content"], str)
                for m in messages
            )
        ):
            raise ModelError("runtime_chat_messages_invalid")
        if len(canonical(messages)) > 16384:
            raise ModelError("context_envelope_too_large")
        value = self.json("/apply-template", {"messages": messages})
        prompt = value.get("prompt") if isinstance(value, dict) else None
        if not isinstance(prompt, str) or not prompt or len(prompt.encode()) > 32768:
            raise ModelError("runtime_chat_template_unavailable")
        return prompt

    def clear_cache(self) -> dict[str, Any]:
        result = self.json("/slots/0?action=erase", {})
        if (
            not isinstance(result, dict)
            or result.get("id_slot") != 0
            or type(result.get("id_slot")) is not int
            or type(result.get("n_erased")) is not int
            or result["n_erased"] < 0
        ):
            raise ModelError("runtime_cache_protocol_error")
        self.cache_namespace = None
        self.last_cache_erase = dict(**result, positive=True, phase="cache_erase")
        return result

    def tokenize(self, prompt: str) -> list[int]:
        value = self.json("/tokenize", {"content": prompt, "add_special": True})
        tokens = value.get("tokens") if isinstance(value, dict) else None
        if not isinstance(tokens, list) or len(tokens) > 32768 or any(type(t) is not int for t in tokens):
            raise ModelError("runtime_protocol_error")
        self.last_input_tokens = len(tokens)
        return tokens

    def generate(
        self,
        prompt: str,
        schema: dict[str, Any],
        max_tokens: int,
        temperature: float,
        emit: Callable[[str], None],
        cancelled: Callable[[], bool],
        seconds: float = 30,
        *,
        cache_namespace: str | None = None,
    ) -> dict[str, Any]:
        if self.step_deadline is None:
            self.begin_step(seconds=seconds, cancelled=cancelled)
        output_schema(schema)
        if cache_namespace is not None and (not isinstance(cache_namespace, str) or len(cache_namespace) != 64):
            raise ModelError("runtime_cache_namespace_invalid")
        # Off after On also erases before completion; Off never promises reuse.
        if self.cache_namespace != cache_namespace:
            self.clear_cache()
        if cancelled():
            raise ModelError("inference_cancelled")
        conn, monitor, started = self._transport("generate", seconds, cancelled)
        res = None
        raw_text = ""
        total = 0
        final = False
        try:
            monitor.check()
            self.last_diagnostic["request_count"] += 1
            conn.request(
                "POST",
                "/completion",
                canonical(
                    {
                        "prompt": prompt,
                        "json_schema": schema,
                        "n_predict": max_tokens,
                        "temperature": temperature,
                        "stream": True,
                        "cache_prompt": cache_namespace is not None,
                        "id_slot": 0,
                    }
                ),
                {"Content-Type": "application/json", "Connection": "close"},
            )
            res = conn.getresponse()
            self.last_diagnostic["status"] = res.status
            if res.status != 200:
                raw = res.read(1024)
                self.last_diagnostic.update(
                    response_excerpt=redact(raw.decode("utf8", errors="replace")), response_bytes=len(raw)
                )
                raise ModelError("runtime_http_refused")
            if res.getheader("Content-Type", "").split(";")[0] != "text/event-stream":
                raise ModelError("runtime_protocol_error")
            while not final:
                monitor.check()
                line = res.readline(16385)
                monitor.check()
                total += len(line)
                if total > 65536 or len(line) > 16384 or not line:
                    raise ModelError("runtime_stream_incomplete")
                if line in (b"\n", b"\r\n") or line.startswith(b":"):
                    continue
                if not line.startswith(b"data: "):
                    raise ModelError("runtime_protocol_error")
                try:
                    part = loads(line[6:].strip(), max_bytes=16384)
                except Exception:
                    raise ModelError("runtime_protocol_error") from None
                if (
                    not isinstance(part, dict)
                    or not isinstance(part.get("content"), str)
                    or type(part.get("stop")) is not bool
                ):
                    raise ModelError("runtime_protocol_error")
                raw_text += part["content"]
                self.last_raw = raw_text
                self.last_diagnostic["elapsed_ms"] = self.last_diagnostic["phase_elapsed_ms"] = int(
                    (time.monotonic() - started) * 1000
                )
                self.last_diagnostic["step_elapsed_ms"] = int(
                    (time.monotonic() - getattr(self, "step_started", started)) * 1000
                )
                if len(raw_text.encode()) > 32768:
                    raise ModelError("runtime_output_limit")
                if part["content"]:
                    emit(part["content"])
                if part["stop"]:
                    self.last_stop = {
                        k: (
                            part.get(k)[:128]
                            if isinstance(part.get(k), str)
                            else part.get(k)
                            if part.get(k) is None or type(part.get(k)) in (bool, int, float)
                            else "non_scalar"
                        )
                        for k in ("stop_type", "stopped_limit", "stopped_eos")
                    }
                    self.last_stop["content_bytes"] = len(raw_text.encode())
                    self.last_raw = raw_text
                    self.last_stats = {
                        k: part.get(k)
                        for k in ("tokens_cached", "tokens_evaluated", "tokens_predicted", "timings", "truncated")
                    }
                    if part.get("truncated") is True:
                        raise ModelError("runtime_context_limit")
                    if "stop_type" in part:
                        if not isinstance(part["stop_type"], str) or part["stop_type"] not in {"eos", "limit", "word"}:
                            raise ModelError("runtime_protocol_error")
                        if any(k in part for k in ("stopped_limit", "stopped_eos")) and (
                            part.get("stopped_limit") is not (part["stop_type"] == "limit")
                            or part.get("stopped_eos") is not (part["stop_type"] == "eos")
                        ):
                            raise ModelError("runtime_protocol_error")
                        if part["stop_type"] != "eos":
                            raise ModelError("runtime_output_truncated")
                    elif part.get("stopped_limit") is not False or part.get("stopped_eos") is not True:
                        raise ModelError("runtime_output_truncated")
                    final = True
            value = validated_output(raw_text, schema)
            self.cache_namespace = cache_namespace
            return value
        except BaseException as exc:
            self._failure(exc, monitor, started)
        finally:
            self.step_deadline = None
            self.step_cancelled = lambda: False
            close_transport(conn, monitor, res)
