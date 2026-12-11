"""Saved owner workload profiles; validation resources are separate from authority.

Profiles bound parsing/transport work. They never increase an approved Agent or
Function budget; those remain immutable reviewed definitions.
"""

from copy import deepcopy
from .database import decode, encode
from .validation import SAFE_INTEGER, INPUT_BYTES

DEFAULTS = {
    "source_bytes": 16384,
    "instructions_bytes": 8192,
    "schema_bytes": 65536,
    "request_bytes": 1048576,
    "response_bytes": 1048576,
    "response_event_bytes": 1048576,
    "output_tokens": 8192,
    "metadata_bytes": 16 << 20,
    "inspection_seconds": 5,
    "steps": 64,
    "tokens": 262144,
    "seconds": 3600,
    "tool_calls": 64,
    "function_calls": 64,
    "depth": 4,
    "fanout": 8,
    "repair_attempts": 3,
    "trace_bytes": 1048576,
    "conversation_bytes": 5000000,
    "tool_result_bytes": 8192,
    "graph_nodes": 32,
    "schema_depth": 8,
    "template_bytes": 65536,
    "inspection_memory_bytes": 64 << 20,
}


def current(service=None):
    if service is None or not getattr(service, "store", None):
        return deepcopy(DEFAULTS)
    # Called inside controller transactions as well as parser entry points.
    # Use the store reader lock without opening a second writer transaction.
    if not hasattr(service, "_workload_limits"):
        with service.store._lock:
            row = service.store._conn.execute("SELECT body FROM experience WHERE id='workload-profiles'").fetchone()
            saved = decode(row[0]) if row else None
            service._workload_limits = {**DEFAULTS, **(saved["profiles"][saved["active"]] if saved else {})}
    return deepcopy(service._workload_limits)


def profiles(service, value=None):
    from .local_python.service import PythonFailure

    with service.store.transaction() as c:
        row = c.execute("SELECT body FROM experience WHERE id='workload-profiles'").fetchone()
        saved = decode(row[0]) if row else {"active": "Standard", "profiles": {"Standard": deepcopy(DEFAULTS)}}
        saved["profiles"] = {name: {**DEFAULTS, **limits} for name, limits in saved["profiles"].items()}
        if value is not None:
            if (
                not isinstance(value, dict)
                or set(value) != {"name", "limits"}
                or not isinstance(value["name"], str)
                or not 1 <= len(value["name"]) <= 80
                or not isinstance(value["limits"], dict)
                or not set(DEFAULTS) - {"response_bytes", "response_event_bytes"}
                <= set(value["limits"])
                <= set(DEFAULTS)
            ):
                raise PythonFailure("invalid_profile", 422, "Name this workload profile and supply all finite limits.")
            v = {**saved["profiles"].get(value["name"], DEFAULTS), **value["limits"]}
            for k, n in v.items():
                if type(n) is not int or not 1 <= n <= SAFE_INTEGER:
                    raise PythonFailure("invalid_profile", 422, k + ": use a positive finite integer.")
            if (
                v["request_bytes"] > INPUT_BYTES
                or max(v[k] for k in ("source_bytes", "instructions_bytes", "schema_bytes", "template_bytes"))
                > v["request_bytes"] // 2
            ):
                raise PythonFailure(
                    "invalid_profile",
                    422,
                    "Parsing fields must fit half the request envelope; transport supports at most 64 MiB per JSON request. Media uses the streaming upload transport.",
                )
            # Recursive delegation is implemented and qualified through four
            # levels. Other work budgets use iterative controllers.
            if v["schema_depth"] > 32:
                raise PythonFailure(
                    "runtime_capability",
                    422,
                    "The JSON transport supports at most 32 nested JSON container levels, including the request envelope.",
                )
            if v["depth"] > 4:
                raise PythonFailure(
                    "runtime_capability",
                    422,
                    "The native delegation controller supports at most four recursive levels.",
                )
            saved["profiles"][value["name"]] = deepcopy(v)
            saved["active"] = value["name"]
            c.execute(
                "INSERT INTO experience VALUES('workload-profiles',?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                (encode(saved),),
            )
    service._workload_limits = deepcopy(saved["profiles"][saved["active"]])
    return saved
