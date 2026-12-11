"""Token capacity and saved accounting; existing terminal states remain stable."""

MESSAGES = {
    "agent_budget": "The Agent total token budget cannot cover the next model response. Review Total tokens in a new Agent version. Saved results and trace are kept; completed Functions are not replayed.",
    "function_budget": "The Function total model token budget cannot cover this response. Review model access in a new Function version. Saved results are kept; this Function is not automatically repeated.",
    "context_limit": "The next input and response allowance fill the model context. Increase the model context, reduce the response allowance, or use less input. Saved results and trace are kept.",
    "response_limit": "The model reached the maximum length of one response. Review Max output tokens. Any incomplete tool proposal was not executed. Saved text, results and trace are kept.",
}


def reason(kind, **facts):
    message = MESSAGES[kind]
    if kind == "agent_budget" and facts.get("budget_scope") == "chat_turn":
        message = "The Agent per-turn total token budget cannot cover the next response. Review this conversation’s per-turn Total tokens within the approved ceiling. Saved results and trace are kept; completed Functions are not replayed."
    return {"kind": kind, "message": message, **facts}


def budget_reason(run):
    definition = run["pinned"]["definition"]
    return reason(
        "agent_budget",
        **accounting(run),
        budget_scope="chat_turn"
        if run.get("chat_context") and run["budgets"]["tokens"] < definition["budgets"]["tokens"]
        else "agent",
        approved_total_limit=definition["budgets"]["tokens"],
        conversation_id=run.get("chat_context", {}).get("conversation_id"),
    )


def capacity(
    input_tokens, context_tokens, requested_output, agent_remaining=None, function_remaining=None, *, estimated=False
):
    """Return a safe response allowance and its binding limit, before dispatch."""
    facts = dict(
        next_input_tokens=input_tokens,
        context_tokens=context_tokens,
        requested_output_tokens=requested_output,
        context_response_room=max(0, context_tokens - input_tokens),
        input_estimated=estimated,
        input_includes="instructions, tool descriptions and repeated history",
    )
    rooms = [("context_limit", context_tokens - input_tokens), ("response_limit", requested_output)]
    if function_remaining is not None:
        rooms.append(("function_budget", function_remaining - input_tokens))
        facts["function_remaining_tokens"] = function_remaining
    if agent_remaining is not None:
        rooms.append(("agent_budget", agent_remaining - input_tokens))
        facts["agent_remaining_tokens"] = agent_remaining
    kind, maximum = min(rooms, key=lambda item: item[1])
    return max(0, maximum), reason(kind, **facts, response_tokens=max(0, maximum))


def accounting(run):
    """usage.tokens remains committed capacity, including unconfirmed work."""
    holds = run.get("token_holds", {}).values()
    result = dict(input_tokens=0, output_tokens=0, confirmed_tokens=0, active_reserved_tokens=0, unconfirmed_tokens=0)
    for hold in holds:
        if not hold.get("end_confirmed"):
            result["active_reserved_tokens"] += hold["reserved_tokens"]
        elif not hold.get("usage_confirmed"):
            result["unconfirmed_tokens"] += hold["reserved_tokens"]
        else:
            for key in ("input_tokens", "output_tokens", "confirmed_tokens"):
                result[key] += hold.get(key, 0)
    for key in ("input_tokens", "output_tokens", "confirmed_tokens", "unconfirmed_tokens"):
        result[key] += run.get("settled_child_tokens", {}).get(key, 0)
    committed = run["usage"]["tokens"]
    accounted = result["confirmed_tokens"] + result["active_reserved_tokens"] + result["unconfirmed_tokens"]
    result["unclassified_tokens"] = max(0, committed - accounted)
    result.update(
        committed_tokens=committed,
        total_limit=run["budgets"]["tokens"],
        delegate_reserved_tokens=run.get("allocation", {}).get("tokens", 0),
    )
    result["remaining_tokens"] = max(0, result["total_limit"] - committed - result["delegate_reserved_tokens"])
    return result


def settle_child(parent, child):
    totals = parent.setdefault("settled_child_tokens", {})
    snapshot = accounting(child)
    for key in ("input_tokens", "output_tokens", "confirmed_tokens"):
        totals[key] = totals.get(key, 0) + snapshot[key]
    totals["unconfirmed_tokens"] = (
        totals.get("unconfirmed_tokens", 0)
        + snapshot["unconfirmed_tokens"]
        + snapshot["unclassified_tokens"]
        + snapshot["active_reserved_tokens"]
    )


def function_accounting(task, limit=None):
    calls = task.get("model_calls", [])
    pseudo = {
        "usage": {"tokens": task.get("model_usage", {}).get("tokens", 0)},
        "budgets": {"tokens": limit or task.get("model_token_limit", 0)},
        "token_holds": {
            str(i): dict(
                reserved_tokens=c.get("billed_tokens", c.get("reserved_tokens", 0))
                if c.get("request_end_confirmed") and c.get("settled")
                else c.get("reserved_tokens", 0),
                end_confirmed=c.get("request_end_confirmed", False),
                usage_confirmed=c.get("usage_confirmed", False),
                input_tokens=c.get("input_tokens", 0),
                output_tokens=c.get("output_tokens", 0),
                confirmed_tokens=c.get("billed_tokens", 0),
            )
            for i, c in enumerate(calls)
        },
    }
    return accounting(pseudo)
