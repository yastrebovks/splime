"""Bounded native history; searches metadata, never input or result content."""

import base64
import json
import math
from .database import decode
from .local_python.service import PythonFailure
from .validation import digest


def page(service, query):
    if not isinstance(query, dict) or set(query) - {"q", "kind", "status", "sort", "cursor", "limit", "view"}:
        raise PythonFailure("invalid_schema", 422, "Choose history filters and one page.")
    if query.get("view") not in (None, "summary"):
        raise PythonFailure("invalid_schema", 422, "Choose a supported history view.")
    text = query.get("q", "")
    kind = query.get("kind", "all")
    status = query.get("status", "all")
    sort = query.get("sort", "newest")
    try:
        limit = int(query.get("limit", 50))
    except (ValueError, TypeError):
        raise PythonFailure("invalid_schema", 422, "Choose a page size from 1 to 100.") from None
    if (
        not isinstance(text, str)
        or len(text) > 256
        or kind not in {"all", "function", "agent", "studio", "preset"}
        or not isinstance(status, str)
        or len(status) > 40
        or sort not in {"newest", "oldest"}
        or not 1 <= limit <= 100
    ):
        raise PythonFailure("invalid_schema", 422, "Choose bounded history filters.")
    identity = digest({"q": text, "kind": kind, "status": status, "sort": sort})
    after = None
    if query.get("cursor"):
        try:
            raw = query["cursor"]
            if not isinstance(raw, str) or len(raw) > 512:
                raise ValueError("cursor")
            after = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
            if (
                not isinstance(after, list)
                or len(after) != 4
                or type(after[0]) not in (int, float)
                or not math.isfinite(after[0])
                or not isinstance(after[1], str)
                or not 1 <= len(after[1]) <= 100
                or after[2] not in {"function", "agent", "studio", "preset"}
                or after[3] != identity
            ):
                raise ValueError("cursor")
        except (ValueError, TypeError, UnicodeError):
            raise PythonFailure(
                "invalid_schema", 422, "This history page no longer matches the filters. Start from the first page."
            ) from None
    metadata = "coalesce(json_extract(body,'$.name'),'')||' '||kind||' '||coalesce(json_extract(body,'$.task'),'')||' '||coalesce(json_extract(body,'$.profile_id'),'')||' '||coalesce(json_extract(body,'$.profile_title'),'')||' '||coalesce(json_extract(body,'$.model_profile'),'')||' '||coalesce(json_extract(body,'$.snapshot.models'),'')||' '||coalesce(json_extract(body,'$.function'),'')||' '||coalesce(json_extract(body,'$.function_ref.version_id'),'')||' '||coalesce(json_extract(body,'$.agent_id'),'')||' '||id"
    where = []
    args = []
    if text:
        where.append("metadata_fold(" + metadata + ") LIKE ? ESCAPE '\\'")
        args.append("%" + text.casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    if kind == "studio":
        where.append("kind IN ('studio','preset')")
    elif kind != "all":
        where.append("kind=?")
        args.append(kind)
    groups = {
        "active": [
            "queued",
            "starting",
            "running",
            "preparing_environment",
            "installing_dependencies",
            "waiting_resources",
            "waiting_for_answer",
            "waiting_docker",
            "stopping",
            "cancel_requested",
            "cancelling",
        ],
        "attention": [
            "queue_timeout",
            "answer_timeout",
            "waiting_for_answer",
            "failed",
            "timed_out",
            "interrupted",
            "unknown",
            "revoked",
            "budget_steps",
            "budget_tokens",
            "budget_time",
            "budget_tool_calls",
            "budget_depth",
            "budget_fanout",
            "denied",
            "cancel_unknown",
            "stale",
            "waiting_docker",
        ],
    }
    if status in groups:
        where.append("json_extract(body,'$.state') IN (" + ",".join("?" for _ in groups[status]) + ")")
        args.extend(groups[status])
    elif status != "all":
        where.append("json_extract(body,'$.state')=?")
        args.append(status)
    order = "DESC" if sort == "newest" else "ASC"
    comparison = "<" if sort == "newest" else ">"
    if after:
        where.append("(created,id,kind) " + comparison + " (?,?,?)")
        args.extend(after[:3])
    from .history_summaries import SQL_BODY

    projected = SQL_BODY if query.get("view") == "summary" else "body"
    sql = (
        "SELECT id,created,kind,"
        + projected
        + " FROM (SELECT id,coalesce(json_extract(body,'$.created_at'),0) created,'function' kind,body FROM python_tasks WHERE coalesce(json_extract(body,'$.source'),'') NOT LIKE 'Studio preset %' UNION ALL SELECT id,coalesce(json_extract(body,'$.created_at'),0),'agent',body FROM agent_runs WHERE json_extract(body,'$.parent_run_id') IS NULL AND coalesce(json_extract(body,'$.caller.kind'),'')!='studio_preset' UNION ALL SELECT id,coalesce(json_extract(body,'$.created_at'),0),'studio',body FROM task_model_runs WHERE coalesce(json_extract(body,'$.input_preparation'),0)=0 AND coalesce(json_extract(body,'$.source'),'') NOT LIKE 'Studio preset %' UNION ALL SELECT json_extract(body,'$.id'),coalesce(json_extract(body,'$.created_at'),0),'preset',body FROM experience WHERE id LIKE 'studio-run/%')"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created " + order + ",id " + order + ",kind " + order + " LIMIT ?"
    args.append(limit + 1)
    with service.store.transaction() as conn:
        conn.create_function("metadata_fold", 1, lambda value: value.casefold(), deterministic=True)
        rows = conn.execute(sql, args).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    items = []
    for row in rows:
        value = decode(row[3])
        value["kind"] = row[2]
        if row[2] == "agent" and value.get("state") == "waiting_for_answer":
            value["wait_kind"] = "answer" if service.agents._pending_question(value) else "approval"
        if row[2] == "function":
            value.update(runtime=value.get("engine"), engine="native")
        items.append(value)
    cursor = (
        base64.urlsafe_b64encode(
            json.dumps([rows[-1][1], rows[-1][0], rows[-1][2], identity], separators=(",", ":")).encode()
        )
        .decode()
        .rstrip("=")
        if more
        else None
    )
    return {
        "tasks": items,
        "next_cursor": cursor,
        "scope": "Native Functions, Agents and Studio; search covers names, types, models and IDs only.",
        "unavailable_engines": [],
    }
