"""OpenAI-compatible model adapter for the existing, budgeted Agent controller.

Only an explicitly permitted conversation may instantiate it. Tools are validated
against the pinned schemas; transport END is distinct from provider compute END.
"""

from copy import deepcopy
import http.client
import json
import socket
import time
from threading import Event, RLock, Thread
from .local_ai import validate_call
from .local_python.service import PythonFailure
from .validation import new_id, loads
from .model_catalog import ModelError
from .errors import PersonalError
from .chat_settings import sampling


class RemoteAgentModel:
    def __init__(self, chats, context):
        self.chats, self.context = chats, deepcopy(context)
        self.request_lock = RLock()
        self.lock = RLock()
        self.generations = {}
        self.jobs = {}
        self.loaded = {"context_tokens": context["settings"]["context_tokens"]}

    def load(self, *args, **kwargs):
        return None

    def chat(self, value, **kwargs):
        key = new_id()
        cancel = Event()
        record = {"cancel": cancel, "connection": None}
        with self.lock:
            self.generations[key] = {
                "id": key,
                "state": "queued",
                "text": "",
                "reasoning": "",
                "tool_calls": [],
                "request_end_confirmed": False,
                "input_tokens": 0,
                "output_tokens": 0,
                "usage_confirmed": False,
                "native_dispatch_started": False,
                "backend": "Remote",
                "profile_id": self.context["model"],
                "error": None,
            }
        if kwargs.get("on_accepted"):
            kwargs["on_accepted"](self.generation(key))
        record["thread"] = Thread(
            target=self._run, args=(key, deepcopy(value), record), daemon=True, name="agent-remote-stream"
        )
        self.jobs[key] = record
        try:
            record["thread"].start()
        except RuntimeError as exc:
            self._set(
                key,
                state="failed",
                request_end_confirmed=True,
                error_code="request_thread_unavailable",
                error="The remote model request could not start.",
            )
            raise PythonFailure("request_thread_unavailable", 503, "The remote model request could not start.") from exc
        return self.generation(key)

    def generation(self, key):
        with self.lock:
            return deepcopy(self.generations[key])

    def cancel(self, key):
        job = self.jobs[key]
        job["cancel"].set()
        conn = job["connection"]
        if conn and conn.sock:
            try:
                conn.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _set(self, key, **fields):
        with self.lock:
            self.generations[key].update(fields)

    def _run(self, key, value, job):
        conn = None
        response = None
        text = reasoning = ""
        calls = {}
        finish = None
        complete = False
        error = None
        code = None
        try:
            provider = self.chats._provider(self.context["provider_id"])
            conn, path = self.chats._connection(provider, seconds=5)
            job["connection"] = conn
            if job["cancel"].is_set():
                return
            body = {
                "model": self.context["model"],
                "messages": value["messages"],
                "max_tokens": value["max_tokens"],
                "stream": True,
                "stream_options": {"include_usage": True},
                **sampling(self.context["settings"], remote=True),
            }
            if value["tools"]:
                body.update(tools=value["tools"], tool_choice="auto", parallel_tool_calls=False)
            self._set(key, native_dispatch_started=True)
            conn.request(
                "POST",
                path + "/chat/completions",
                json.dumps(body),
                {
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + self.chats.service.mcp.secrets.get(provider["secret_ref"]),
                },
            )
            response = conn.getresponse()
            if response.status != 200 or not response.getheader("Content-Type", "").startswith("text/event-stream"):
                raise ModelError("remote_chat_refused")
            deadline = time.monotonic() + min(180, self.context["budgets"]["seconds"])
            total = 0
            while not job["cancel"].is_set():
                if time.monotonic() > deadline:
                    raise TimeoutError()
                line = response.readline(65537)
                total += len(line)
                if not line or len(line) > 65536 or total > 2_000_000:
                    raise ModelError("remote_end_unproven")
                if not line.startswith(b"data:"):
                    continue
                raw = line[5:].strip()
                if raw == b"[DONE]":
                    complete = finish in {"stop", "tool_calls", "length"}
                    break
                part = loads(raw, max_bytes=65536)
                if (
                    not isinstance(part, dict)
                    or not isinstance(part.get("choices", []), list)
                    or len(part.get("choices", [])) > 1
                ):
                    raise ModelError("remote_protocol_invalid")
                usage = part.get("usage")
                if isinstance(usage, dict) and all(
                    type(usage.get(k)) is int and usage[k] >= 0 for k in ("prompt_tokens", "completion_tokens")
                ):
                    self._set(
                        key,
                        input_tokens=usage["prompt_tokens"],
                        output_tokens=usage["completion_tokens"],
                        usage_confirmed=True,
                    )
                for choice in part.get("choices", []):
                    if not isinstance(choice, dict):
                        raise ModelError("remote_protocol_invalid")
                    delta = choice.get("delta") or {}
                    if not isinstance(delta, dict) or any(
                        delta.get(k) is not None and not isinstance(delta[k], str)
                        for k in ("content", "reasoning_content", "reasoning")
                    ):
                        raise ModelError("remote_protocol_invalid")
                    text += delta.get("content") or ""
                    reasoning += delta.get("reasoning_content") or delta.get("reasoning") or ""
                    chunks = delta.get("tool_calls") or []
                    if not isinstance(chunks, list) or len(chunks) > 16:
                        raise ModelError("native_tool_calls_invalid")
                    for chunk in chunks:
                        if (
                            not isinstance(chunk, dict)
                            or type(chunk.get("index")) is not int
                            or not 0 <= chunk["index"] < 16
                        ):
                            raise ModelError("native_tool_calls_invalid")
                        call = calls.setdefault(chunk["index"], {"id": "", "name": "", "arguments": ""})
                        fn = chunk.get("function") or {}
                        if not isinstance(fn, dict):
                            raise ModelError("native_tool_calls_invalid")
                        for target, item in [
                            ("id", chunk.get("id")),
                            ("name", fn.get("name")),
                            ("arguments", fn.get("arguments")),
                        ]:
                            if item is not None:
                                if not isinstance(item, str):
                                    raise ModelError("native_tool_calls_invalid")
                                call[target] += item
                        if len(call["id"]) > 256 or len(call["name"]) > 128 or len(call["arguments"].encode()) > 65536:
                            raise ModelError("native_tool_calls_invalid")
                    finish = choice.get("finish_reason") or finish
                self._set(key, text=text, reasoning=reasoning, state="generating")
            if finish == "length" and calls:
                raise ModelError("model_output_limit")
            parsed = []
            if complete:
                for call in calls.values():
                    call["arguments"] = loads(call["arguments"].encode(), max_bytes=65536)
                    parsed.append(validate_call(value["tools"], call))
                if finish == "tool_calls" and not parsed:
                    raise ModelError("native_tool_calls_missing")
            self._set(key, tool_calls=parsed)
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            http.client.HTTPException,
            PythonFailure,
            ModelError,
            PersonalError,
        ) as exc:
            complete = False
            code = getattr(exc, "code", "remote_response_interrupted")
            error = (
                getattr(exc, "public_message", None)
                or "Remote Agent response stopped: " + code + ". No unvalidated Function was dispatched."
            )
        finally:
            if response:
                response.close()
            if conn:
                conn.close()
            job["connection"] = None
            cancelled = job["cancel"].is_set()
            self._set(
                key,
                text=text,
                reasoning=reasoning,
                state="cancelled" if cancelled else "succeeded" if complete else "failed",
                request_end_confirmed=True,
                error=None
                if cancelled
                else error
                if error
                else None
                if complete
                else "The provider ended without a complete response.",
                error_code=code,
                finish_reason=finish,
            )
