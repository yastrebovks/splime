"""Guided source authoring is an ordinary pinned answer Task, never code GO."""

from .solutions12 import closed
from .validation import new_id, digest, validate, text_bytes
from .database import encode, decode
from .errors import PersonalError, ErrorCode

PREFIX = "SPLIME_SOLUTION_AUTHOR85\n"


def preview(service, value):
    closed(value, {"operation_id", "description", "model_ref"})
    validate("personal_id", value["operation_id"])
    text_bytes(value["description"], 512, nonempty=True)
    if service.engine is None:
        raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
    command = dict(kind="guided_solution85", **value)
    with service.lock:
        with service.store.transaction() as c:
            prior = service.solutions._prior(c, value["operation_id"], command)
            if prior is not None:
                return prior
        text = (
            PREFIX
            + "Write only one small Python function named solve(n: int) returning a JSON object with key value. No network, files, dependencies, tests or approval. Output at most 64 tokens. Description: "
            + value["description"]
        )
        # This small authoring request has no selected corpus or helper-model goal.
        # Freeze those choices in its ordinary context rather than inheriting an
        # unrelated active policy's optional helpers/sources and extra POSTs.
        from .context_policy import METHODS

        options = dict(model_ref=value["model_ref"], sources=[], methods={k: "off" for k in METHODS})
        args = dict(
            id=value["operation_id"],
            expected_revision=0,
            text=text,
            route="answer",
            input_refs=[],
            lineage=None,
            context_options=options,
        )
        # Exact per-operation Draft ID and atomic Task preview publication support
        # lost ACK recovery without rebuilding a model/prompt pin from new defaults.
        try:
            existing = service.store.draft(value["operation_id"], 1)
        except PersonalError as e:
            if e.code != ErrorCode.MISSING_ENTITY:
                raise
            existing = None
        if existing:
            plan = service.engine._preview(existing["id"], 1)
            # A pre-upgrade saved Draft keeps its original immutable preview. Never
            # rebuild that same operation from the new authoring defaults.
            if existing["payload"]["text"] != text or plan["context_options"] not in (
                options,
                dict(model_ref=value["model_ref"]),
            ):
                raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            answer = service.engine.draft_view(existing)
        else:
            answer = service.engine.save(args)
        with service.store.transaction() as c:
            prior = service.solutions._prior(c, value["operation_id"], command)
            if prior is not None:
                return prior
            return service.solution_lifecycle._command(c, command, answer)
