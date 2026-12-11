"""Read-only local run outcomes, independently of optional sharing transitions."""

import time
from .local_python.service import PythonFailure


def local_runs(t, period="30d"):
    if period not in {"7d", "30d", "90d"}:
        raise PythonFailure("invalid_schema", 422, "Choose a supported statistics period.")
    until = time.time()
    since = until - int(period[:-1]) * 86400
    # Root predicates match lifecycle capture. Categories are separate so child
    # calls/delegates are never added to their parent as additional completed work.
    sources = [
        (
            "function",
            "python_tasks",
            "json_extract(body,'$.agent_run_id') IS NULL AND coalesce(json_extract(body,'$.source'),'') NOT LIKE 'Studio preset %'",
            "exit_confirmed",
        ),
        (
            "agent",
            "agent_runs",
            "json_extract(body,'$.parent_run_id') IS NULL AND coalesce(json_extract(body,'$.caller.kind'),'')!='studio_preset'",
            "end_confirmed",
        ),
        ("scenario", "experience", "id LIKE 'studio-run/%'", "end_confirmed"),
        (
            "native",
            "task_model_runs",
            "coalesce(json_extract(body,'$.input_scope[0]'),'owner') NOT IN ('agent','preset','chat','function')",
            "end_confirmed",
        ),
    ]
    rows = []
    with t.store.transaction() as c:
        for kind, table, where, end_key in sources:
            counts = {"completed": 0, "failed": 0, "cancelled": 0, "unconfirmed": 0}
            for row in c.execute(
                f"SELECT json_extract(body,'$.state') AS state,coalesce(json_extract(body,'$.{end_key}'),0) AS confirmed,count(*) AS n FROM {table} WHERE {where} AND json_extract(body,'$.created_at')>=? AND json_extract(body,'$.created_at')<? GROUP BY state,confirmed",
                (since, until),
            ):
                state = row["state"]
                key = (
                    "completed"
                    if state
                    in {"completed", "succeeded", "answer_completed_action_failed", "answer_completed_action_denied"}
                    else "cancelled"
                    if state in {"cancelled"}
                    else "failed"
                    if state in {"failed", "interrupted", "expired"}
                    else None
                )
                if key:
                    counts[key if row["confirmed"] else "unconfirmed"] += row["n"]
            rows.append({"kind": kind, **counts})
    return {
        "period": period,
        "since": since,
        "until": until,
        "basis": "runs_started_in_period_current_confirmed_outcome",
        "categories": rows,
        "source": "local_operational_history",
        "sharing_required": False,
    }
