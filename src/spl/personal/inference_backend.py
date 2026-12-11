"""Internal provider contract v1; selection confers no Task or launch authority.

InferenceService remains the managed owner (prepare/load/readiness, original-key
cancel/reconcile, drain/unload). A transport only translates generation protocol.
There is one shipped provider, no registration API, URL or dependency loader.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Callable, Protocol
from .model_catalog import ModelError
from .validation import digest

CONTRACT = "inference-provider-v1"
CAPABILITY_VERSION = 1
# Execution-affecting leaves, included in the existing qualification fingerprint.
IMPLEMENTATION_FILES = (
    "inference.py",
    "inference_adapter.py",
    "inference_ownership11.py",
    "context_arm.py",
    "model_assessment.py",
    "inference_backend.py",
    "launch_options.py",
)
REQUIRED = ("tokenize", "structured_output", "streaming", "cancellation")


class GenerationTransport(Protocol):
    port: int
    last_raw: str
    last_stats: dict[str, Any]
    last_stop: dict[str, Any] | None

    def begin_step(
        self,
        index: int | None = None,
        *,
        seconds: float = 30,
        cancelled: Callable[[], bool] = lambda: False,
        deadline: float | None = None,
    ) -> None: ...
    def json(
        self, path: str, value: Any = None, *, seconds: float = 2, cancelled: Callable[[], bool] | None = None
    ) -> Any: ...
    def apply_template(self, messages: list[dict[str, str]]) -> str: ...
    def tokenize(self, prompt: str) -> list[int]: ...
    def clear_cache(self) -> dict[str, Any]: ...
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
    ) -> dict[str, Any]: ...


class ManagedInference(Protocol):
    """Implemented by the existing supervisor, never by a transport.

    Its existing operation/events retain Task/action via canonical BOUND records,
    operation/lease/generation, exact model/config pins, partial/error/unknown and
    conservative usage. HTTP EOF/health is not physical END or qualified ready.
    Cancellation remains serial owned-tree stop, not shared request isolation.
    """

    def plan(self, profile_id: str, revision: int, settings: dict[str, Any], return_context: Any) -> dict[str, Any]: ...
    def prepare(self, op: str, plan_id: str, hashed: str, *, close_unaccepted: bool = False) -> dict[str, Any]: ...
    def load(
        self, op: str, profile_id: str, revision: int, settings: dict[str, Any], *, recheck: bool = False
    ) -> dict[str, Any]: ...
    def operation(self, op: str) -> dict[str, Any]: ...
    def infer(
        self,
        op: str,
        generation: int,
        prompt: str,
        schema: Any,
        max_tokens: int,
        *,
        thinking: bool = False,
        native_tools: bool = False,
        context09: dict[str, Any] | None = None,
        requests09: list[dict[str, Any]] | None = None,
        context_arm: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...
    def cancel(self, op: str) -> dict[str, Any]: ...
    def reconcile(self) -> dict[str, Any]: ...
    def unload(self, op: str, expected_generation: int) -> dict[str, Any]: ...
    def close(self) -> None: ...


def capabilities(entry: dict[str, Any]) -> dict[str, Any]:
    # Import lazily: catalog/assessment may inspect a profile before inference.
    from .inference_adapter import FAMILY, BUILD, COMMIT, PROTOCOL

    t = entry.get("technical") or {}
    runtime = t.get("runtime") or {}
    settings = t.get("settings") or {}
    ident = t.get("identity") or {}
    known = (runtime.get("family"), runtime.get("build"), runtime.get("source_revision")) == (FAMILY, BUILD, COMMIT)
    pinned = all(
        isinstance(ident.get(k), str) and len(ident[k]) == 64
        for k in ("artifact_sha256", "runtime_digest", "tokenizer_digest", "template_digest")
    )
    configured = (
        type(settings.get("context_tokens")) is int
        and settings["context_tokens"] > 0
        and type(settings.get("parallel_requests")) is int
        and settings["parallel_requests"] == 1
    )
    declared_platform = runtime.get("platform")
    located = isinstance(declared_platform, dict) and all(
        isinstance(declared_platform.get(k), str) and declared_platform[k] for k in ("os", "arch", "accelerator")
    )
    state = (
        "supported" if known and pinned and configured and located and entry.get("modality") == "text" else "unknown"
    )
    if runtime.get("family") == FAMILY and not known:
        state = "unsupported"
    if known and (
        (
            "parallel_requests" in settings
            and (type(settings["parallel_requests"]) is not int or settings["parallel_requests"] != 1)
        )
        or (
            "context_tokens" in settings
            and (type(settings["context_tokens"]) is not int or settings["context_tokens"] <= 0)
        )
    ):
        state = "unsupported"
    values = {
        k: state
        for k in (
            "text-generation",
            "tokenize",
            "structured_output",
            "streaming",
            "chat_template",
            "prefix_cache",
            "cancellation",
            "usage",
        )
    }
    values.update(
        {
            k: "unsupported"
            for k in ("native_tools", "thinking", "shared_concurrency", "request_isolated_cancel", "remote_endpoint")
        }
    )
    values["hard_resource_enforcement"] = "unknown"
    scope = deepcopy(
        dict(
            profile_id=entry.get("id"),
            revision=entry.get("revision"),
            technical_digest=digest(t),
            model_identity=ident,
            settings=settings,
            platform=runtime.get("platform"),
            runtime=runtime,
        )
    )
    return dict(
        contract=CONTRACT,
        capability_version=CAPABILITY_VERSION,
        provider=FAMILY,
        implementation=dict(family=FAMILY, build=BUILD, source_revision=COMMIT, protocol=PROTOCOL),
        scope=scope,
        scope_digest=digest(scope),
        values=values,
        limits=dict(
            context_tokens=settings.get("context_tokens"), max_output_tokens=512, parallel_requests_per_worker=1
        ),
        semantics=dict(
            cancellation="serial_owned_tree_stop",
            cache="namespace_mode_not_hit_evidence",
            usage="observed_or_unknown; settlement_owned_by_existing_ledger",
            lifecycle="existing_InferenceService_supervisor",
            enforcement="admission_monitoring",
        ),
        authorizes_execution=False,
        qualification="EXACT_TUPLE_REQUIRED",
    )


def require_capabilities(snapshot: dict[str, Any], required: tuple[str, ...]) -> None:
    for name in required:
        state = snapshot["values"].get(name, "unknown")
        if state != "supported":
            raise ModelError(
                "runtime_capability_unsupported" if state == "unsupported" else "runtime_capability_unknown"
            )


class LlamaCppProvider:
    """Pure profile preparation + binding to the unchanged owned transport."""

    def inspect(self, entry: dict[str, Any]) -> dict[str, Any]:
        return capabilities(entry)

    def prepare(self, entry: dict[str, Any], required: tuple[str, ...] = REQUIRED) -> dict[str, Any]:
        snapshot = self.inspect(entry)
        require_capabilities(snapshot, required)
        return snapshot

    def transport(self, port: int) -> GenerationTransport:
        # Only the existing supervisor supplies this owned loopback port after
        # start_fence/witness binding. No URL, spawn, admission or ledger here.
        from .inference_adapter import LlamaAdapter

        return LlamaAdapter(port)


LLAMA_CPP = LlamaCppProvider()


def provider_for(entry: dict[str, Any]) -> LlamaCppProvider:
    from .inference_adapter import FAMILY, BUILD, COMMIT

    runtime = (entry.get("technical") or {}).get("runtime") or {}
    if (runtime.get("family"), runtime.get("build"), runtime.get("source_revision")) != (FAMILY, BUILD, COMMIT):
        raise ModelError("runtime_build_unsupported")
    return LLAMA_CPP
