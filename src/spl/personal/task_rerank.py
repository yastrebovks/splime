"""Bounded rerank requests and complete original-index probability results."""

import math
from .local_python.service import PythonFailure


def checked(value, profile, limits=None):
    limits = limits or {}
    query = value["query"]
    documents = value["documents"]
    spec = profile["tasks"]["text.rerank"]
    if (
        not isinstance(query, str)
        or not isinstance(documents, list)
        or not 1 <= len(documents) <= 256
        or any(not isinstance(doc, str) for doc in documents)
    ):
        raise PythonFailure("task_unsupported_input", 422, "Provide a text query and one to 256 text documents.")
    if not query.strip() or any(not doc.strip() for doc in documents):
        raise PythonFailure("task_unsupported_input", 422, "Enter a query and nonempty documents.")
    if len(documents) > min(spec["max_documents"], limits.get("max_documents", 256)):
        raise PythonFailure(
            "task_limit_exceeded", 429, "Reduce the number of documents to this profile and access allowance."
        )
    count = len(query) + sum(len(doc) for doc in documents)
    if (
        len(query) > spec["max_query_characters"]
        or any(len(doc) > spec["max_document_characters"] for doc in documents)
        or count > min(spec["max_characters"], limits.get("max_characters", 1_000_000))
    ):
        raise PythonFailure(
            "task_input_too_large", 413, "Shorten the query/documents to this rerank profile’s text allowance."
        )
    try:
        for text in [query, *documents]:
            text.encode("utf-8")
    except UnicodeError:
        raise PythonFailure("task_unsupported_input", 422, "Use valid Unicode text for reranking.") from None
    # The pinned native template substitution treats these literal markers as
    # control placeholders. Refuse them instead of changing the query silently.
    if any(marker in text for text in [query, *documents] for marker in ("{query}", "{document}")):
        raise PythonFailure(
            "task_unsupported_input",
            422,
            "Remove literal {query}/{document} template placeholders before reranking with this profile.",
        )
    return count


def result(value, total):
    rows = value.get("results") if isinstance(value, dict) else value
    if (
        not isinstance(rows, list)
        or len(rows) != total
        or any(not isinstance(r, dict) or type(r.get("index")) is not int for r in rows)
        or sorted(r["index"] for r in rows) != list(range(total))
    ):
        raise PythonFailure(
            "runtime_invalid_output", 422, "The reranker did not return every original document index exactly once."
        )
    values = []
    for row in rows:
        score = row.get("relevance_score", row.get("score"))
        if type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 1:
            raise PythonFailure(
                "runtime_invalid_output", 422, "The reranker returned an invalid relevance probability."
            )
        values.append({"index": row["index"], "score": score})
    return {"results": sorted(values, key=lambda row: (-row["score"], row["index"]))}


def token_budget(runtime, value, cancel, guard):
    spec = runtime.profile(value["profile_id"])["tasks"]["text.rerank"]
    template = spec["template"]
    from .token_limits import reason

    context = runtime.loaded["context_tokens"]
    total = 0
    for document in value["documents"]:
        if cancel.is_set():
            raise PythonFailure("task_cancelled", 409, "The rerank request was stopped before inference.")
        if guard:
            guard()
        prompt = template.format_map({"query": value["query"], "document": document})
        data = runtime._json("POST", "/tokenize", {"content": prompt, "add_special": False, "parse_special": True})
        tokens = data.get("tokens") if isinstance(data, dict) else None
        if not isinstance(tokens, list) or len(tokens) > 131072:
            raise PythonFailure("runtime_invalid_output", 422, "The rerank tokenizer returned an invalid token count.")
        if len(tokens) > context:
            detail = reason(
                "context_limit",
                next_input_tokens=len(tokens),
                context_tokens=context,
                requested_output_tokens=0,
                response_tokens=0,
                input_estimated=False,
            )
            error = PythonFailure("task_input_too_large", 413, detail["message"])
            error.limit_reason = detail
            raise error
        total += len(tokens) + 8
    if total > value.get("_max_total_tokens", 1_000_000_000):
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
