"""Embedding task input and pre-dispatch context/budget checks."""

from .local_python.service import PythonFailure


def checked(texts, limits=None):
    if (
        not isinstance(texts, list)
        or not 1 <= len(texts) <= 16
        or any(not isinstance(text, str) or not text or len(text) > 32768 for text in texts)
    ):
        raise PythonFailure(
            "task_unsupported_input", 422, "Provide one to sixteen nonempty texts within the embedding input schema."
        )
    try:
        bound = sum(len(text.encode("utf-8")) + 8 for text in texts)
    except UnicodeError:
        raise PythonFailure("task_unsupported_input", 422, "Use valid Unicode text for embeddings.") from None
    maximum = (limits or {}).get("max_characters")
    if maximum is not None and sum(map(len, texts)) > maximum:
        raise PythonFailure("task_limit_exceeded", 429, "The texts exceed this task character allowance.")
    return bound


def token_budget(runtime, value, cancel, guard):
    from .token_limits import reason

    context = runtime.loaded["context_tokens"]
    total = 0
    for text in value["texts"]:
        if cancel.is_set():
            raise PythonFailure("task_cancelled", 409, "The embedding request was stopped before inference.")
        if guard:
            guard()
        data = runtime._json("POST", "/tokenize", {"content": text, "add_special": True, "parse_special": False})
        tokens = data.get("tokens") if isinstance(data, dict) else None
        if not isinstance(tokens, list):
            raise PythonFailure(
                "runtime_invalid_output", 422, "The embedding tokenizer did not return a token sequence."
            )
        # Reserved special-token workspace is an estimate; confirmed runtime
        # usage replaces the reservation only after the generation's END.
        bound = len(tokens) + 8
        total += bound
        if bound > context:
            detail = reason(
                "context_limit",
                next_input_tokens=bound,
                context_tokens=context,
                requested_output_tokens=0,
                response_tokens=0,
                input_estimated=True,
            )
            error = PythonFailure("task_input_too_large", 413, detail["message"])
            error.limit_reason = detail
            raise error
    if value.get("_max_total_tokens") is not None and total > value["_max_total_tokens"]:
        detail = reason(
            "function_budget",
            next_input_tokens=total,
            context_tokens=context,
            requested_output_tokens=0,
            response_tokens=0,
            input_estimated=True,
            function_remaining_tokens=value["_max_total_tokens"],
        )
        error = PythonFailure("task_limit_exceeded", 429, detail["message"])
        error.limit_reason = detail
        raise error
