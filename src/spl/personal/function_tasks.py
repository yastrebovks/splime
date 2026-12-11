"""One owner history query over native Tasks and scoped SDK worker Runs."""

from datetime import datetime

from .database import decode, encode
from .validation import new_id
from .local_auth import LocalFailure
from .errors import PersonalError


def worker_backends(service, *, failures=None, only=None):
    from spl.daemon_client import ClientError

    manager = service.registry_mcp
    for saved in manager.list():
        if "worker" not in saved:
            continue
        if only is not None and saved["id"] != only:
            continue
        try:
            manager.connection(saved["id"], active=False)
            with manager.lock:
                if saved["id"] not in manager.backends:
                    from .registry_mcp_worker import CoreBackend

                    config = saved["worker"]
                    manager.backends[saved["id"]] = CoreBackend(
                        config["daemon_home"],
                        config["functions"],
                        config["target"],
                        pins=saved["worker_pins"],
                        scope_id=saved["id"],
                    )
                backend = manager.backends[saved["id"]]
        except (ClientError, LocalFailure, PersonalError):
            if failures is None:
                raise
            failures.append(
                {
                    "connection": saved["name"],
                    "reason": "Worker history is unavailable. Check the server connection and current access.",
                }
            )
            continue
        yield saved, backend


def view(task):
    return {
        **task,
        "engine": "worker",
        "name": task.get("name") or "Worker Run",
        "function": task.get("function"),
        "source": task.get("source", "MCP"),
        "duration_seconds": task.get("duration_seconds"),
        "error": (
            {"type": "Worker error", "message": task["error"]}
            if isinstance(task.get("error"), str)
            else task.get("error")
        ),
        "notice": "Worker fields that were not retained are shown as Not recorded.",
    }


def sdk_view(state, entity):
    from spl._client import RemoteResult

    def timestamp(value):
        return datetime.fromisoformat(value).timestamp() if value else None

    start, end = timestamp(state.get("started_at")), timestamp(state.get("finished_at"))
    result = None
    if state["status"] == "succeeded" and state.get("result_present", state.get("result") is not None):
        result = RemoteResult(run=state, payload=state.get("result") or {}, mode="server").output
    return view(
        {
            "id": entity,
            "sdk_run_id": state["id"],
            "engine": "worker",
            "name": state.get("object_name") or "Worker Run",
            "function": state.get("entrypoint"),
            "state": state["status"],
            "target": state.get("target_machine_id"),
            "source": "SDK / MCP",
            "created_at": timestamp(state.get("created_at")),
            "arguments": state.get("kwargs"),
            "duration_seconds": end - start if start is not None and end is not None else None,
            "result": result,
            "result_available": state.get("result_present", state.get("result") is not None),
            "error": state.get("error"),
            "function_ref": {"version_id": state.get("object_version_id"), "object_id": state.get("object_id")},
        }
    )


def remember_sdk_task(c, saved, origin, state, known):
    row = c.execute(
        "SELECT id FROM function_worker_tasks WHERE origin=? AND sdk_run_id=?", (origin, state["id"])
    ).fetchone()
    entity = row[0] if row else (known.get(state["id"]) or new_id())
    c.execute(
        "INSERT OR IGNORE INTO function_worker_tasks VALUES(?,?,?,?)",
        (entity, origin, state["id"], encode({"connection_id": saved["id"]})),
    )
    return sdk_view(state, entity)


def list_tasks(service, *, summary=False):
    from spl.daemon_client import ClientError
    from .history_summaries import rows

    native = rows(service, "python_tasks", 200) if summary else service.local_python.list("tasks")
    tasks = [{**t, "engine": "native", "runtime": t.get("engine")} for t in native]
    agents = getattr(service, "agents", None)
    if agents:
        if summary:
            with agents.lock:
                tasks.extend(
                    agents.view({**t, "answer": ""}, summary=True)
                    for t in rows(
                        service,
                        "agent_runs",
                        200,
                        "WHERE json_extract(body,'$.parent_run_id') IS NULL AND coalesce(json_extract(body,'$.caller.kind'),'')!='studio_preset'",
                    )
                )
        else:
            tasks.extend(t for t in agents.history() if t["parent_run_id"] is None)
    task_models = getattr(service, "task_models", None)
    if task_models:
        tasks.extend(
            rows(
                service,
                "task_model_runs",
                100,
                "WHERE coalesce(json_extract(body,'$.input_preparation'),0)=0 AND coalesce(json_extract(body,'$.source'),'') NOT LIKE 'Studio preset %'",
            )
            if summary
            else task_models.list()
        )
    studio = getattr(service, "studio", None)
    if studio:
        tasks = [
            t
            for t in tasks
            if not str(t.get("source", "")).startswith("Studio preset ")
            and t.get("caller", {}).get("kind") != "studio_preset"
        ]
        with service.store.transaction() as c:
            from .history_summaries import SQL_BODY

            tasks.extend(
                decode(r[0])
                for r in c.execute(
                    "SELECT "
                    + (SQL_BODY if summary else "body")
                    + " FROM experience WHERE id LIKE 'studio-run/%' ORDER BY rowid DESC LIMIT 100"
                )
            )
    unavailable = []
    try:
        for saved, backend in worker_backends(service, failures=unavailable):
            try:
                scoped = backend.stored_history() if backend.target else backend.history()
                channel = backend.client._daemon.server_connection(probe=False).get("connection") or {}
                origin = channel.get("server_url") or saved["worker"]["daemon_home"]
                known = {t.get("sdk_run_id"): t["id"] for t in scoped}
                states = backend.sdk_history()
                with service.store.transaction() as c:
                    projected = [remember_sdk_task(c, saved, origin, state, known) for state in states]
                for item in projected:
                    original = next((t for t in scoped if t.get("sdk_run_id") == item["sdk_run_id"]), {})
                    item.update(
                        {
                            k: original[k]
                            for k in ("agent_run_id", "root_run_id", "parent_run_id", "caller")
                            if k in original
                        }
                    )
                projected_ids = {t["sdk_run_id"] for t in projected}
                tasks.extend(projected)
                tasks.extend(
                    view(t)
                    for t in scoped
                    if t.get("sdk_run_id") not in projected_ids and (not backend.target or not t.get("sdk_run_id"))
                )
            except (ClientError, LocalFailure, PersonalError) as exc:
                unavailable.append(
                    {
                        "connection": saved["name"],
                        "reason": "Worker history is unavailable. Check the server connection and current access.",
                        "code": getattr(exc, "code", "worker_history_unavailable"),
                    }
                )
    except (ClientError, LocalFailure, PersonalError):
        unavailable.append({"reason": "A configured worker registry is unavailable. Its tasks have not been removed."})
    return {
        "tasks": sorted({t["id"]: t for t in tasks}.values(), key=lambda t: t.get("created_at") or 0, reverse=True),
        "unavailable_engines": unavailable,
    }


def task(service, entity, *, cancel=False):
    if cancel:
        service.local_python._mutation()
    with service.store.transaction() as c:
        native = c.execute("SELECT id FROM python_tasks WHERE id=?", (entity,)).fetchone()
        model_task = c.execute("SELECT id FROM task_model_runs WHERE id=?", (entity,)).fetchone()
        mapped = c.execute("SELECT sdk_run_id,body FROM function_worker_tasks WHERE id=?", (entity,)).fetchone()
    if getattr(service, "studio", None) and service.studio.read("studio-run/" + entity):
        return service.studio.cancel(entity) if cancel else service.studio.run(entity)
    if model_task:
        return service.task_models.cancel(entity) if cancel else service.task_models.status(entity)
    if native:
        result = service.local_python.cancel(entity) if cancel else service.local_python.task(entity)
        return {**result, "engine": "native", "runtime": result.get("engine")}
    if mapped:
        from spl._client import RemoteRun

        connection_id = decode(mapped["body"])["connection_id"]
        for saved, backend in worker_backends(service, only=connection_id):
            if saved["id"] == connection_id:
                run = RemoteRun(backend.client, {"id": mapped["sdk_run_id"]}, server_side=True)
                state = backend.client.cancel(run) if cancel else run.refresh()
                return sdk_view(state, entity)
        raise LocalFailure("worker_history_unavailable", 409)
    for _, backend in worker_backends(service):
        with backend.lock:
            rows = backend.db.execute("SELECT body FROM operations WHERE scope=?", (backend.scope,)).fetchall()
        if any(decode(row[0])["id"] == entity for row in rows):
            return view(backend.call("cancel" if cancel else "status", {"handle": entity}))
    raise LocalFailure("missing_entity", 404)
