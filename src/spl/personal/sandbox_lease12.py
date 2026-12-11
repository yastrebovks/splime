"""Narrow remote-container end annotation in the EXISTING Host allocation journal.
No allocator/telemetry/TTL inference and no client-facing proof acceptance API.
"""

import json
from .validation import digest, canonical
from .errors import PersonalError, ErrorCode


def reserve(host, attempt, task_id):
    infrastructure_require(host, attempt)
    p = attempt["runtime"]["profile"]
    l = p["limits"]
    scope = "qualification12:" + attempt["installation_id"]
    demand = dict(
        schema_version=1,
        resource_class="tool",
        resident_bytes=0,
        scratch_bytes=0,
        loading_bytes=0,
        tool_bytes=l["memory_bytes"],
        vram_bytes=0,
        cpu_millicores=l["cpu_millicores"],
        processes=l["pids"],
        disk_bytes=2 * l["tmp_bytes"] + 1048576,
        required_enforcement="admission_monitoring",
    )
    meta = dict(
        kind="qualification12", role="tool", task_id=task_id, infrastructure12=attempt["runtime"]["infrastructure"]
    )
    if attempt["runtime"].get("evidence_kind") in {"ACTUAL_FIXED_BACKEND_PROBES81", "ACTUAL_SOLUTION_RUNTIME85"}:
        meta.update(
            nested81=dict(enrolment_digest=attempt["runtime"]["enrolment_digest"]),
            allocation_key81="sandbox12:" + attempt["id"],
        )
    lease = host.request(scope, "sandbox12:" + attempt["id"], demand, consumer=meta, wait_seconds=1)
    host.link(lease["key"], attempt["id"])
    return lease


def complete(host, attempt, receipt):
    # Adapter identity/inspect must validate this receipt before this internal call.
    actual = attempt["runtime"].get("evidence_kind") in {"ACTUAL_FIXED_BACKEND_PROBES81", "ACTUAL_SOLUTION_RUNTIME85"}
    deferred = (
        actual
        and set(receipt) == {"removed", "container_id", "end", "deferred_to_parent"}
        and receipt["removed"] is False
        and receipt["deferred_to_parent"] == attempt["runtime"]["infrastructure"]
        and receipt["end"].get("guest_authority", {}).get("Engine_end", {}).get("pidfd_ended") is True
        and receipt["end"]["guest_authority"]["Engine_end"].get("descendants_ended") is True
    )
    if not deferred and (set(receipt) != {"removed", "container_id", "end"} or receipt["removed"] is not True):
        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
    proof = receipt["end"]
    binding = {k: attempt[k] for k in ("nonce", "request_digest", "profile_digest")}
    binding.update(
        attempt_id=attempt["id"],
        manifest_digest=attempt["solution_ref"]["digest"],
        suite_digest=attempt["suite_ref"]["digest"],
        generation=attempt["runtime"]["profile"]["generation"],
    )
    state = proof.get("state", {})
    if (
        proof.get("kind")
        not in (
            {"qualified_docker_pid_namespace_end", "owned_guest_cgroup_runtime_end81"}
            if actual
            else {"qualified_docker_pid_namespace_end"}
        )
        or proof.get("binding") != binding
        or proof.get("container_id") != receipt["container_id"]
        or state.get("Running") is not False
        or state.get("Pid") != 0
        or state.get("Dead") is not False
    ):
        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
    if (
        attempt["runtime"].get("evidence_kind") in {"ACTUAL_FIXED_BACKEND_PROBES81", "ACTUAL_SOLUTION_RUNTIME85"}
        and state.get("Status") != "created"
    ):
        g = proof.get("guest_authority") or {}
        if (
            g.get("kind") != "guest_cgroup_namespace_authority81"
            or g.get("binding") != binding
            or g.get("container_id") != receipt["container_id"]
            or g.get("populated") != 0
            or g.get("procs") != []
            or g.get("start_count") != 1
            or g.get("daemon_id") != attempt["runtime"]["profile"]["daemon_id"]
        ):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
    key = "sandbox12:" + attempt["id"]
    with host.transaction() as c:
        row = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
        if (
            not row
            or row["scope"] != "qualification12:" + attempt["installation_id"]
            or row["link"] != attempt["id"]
            or row["process"] is not None
            or row["prep"] is not None
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        if deferred:
            parent = c.execute(
                "SELECT * FROM allocations WHERE key=?", (attempt["runtime"]["infrastructure"]["keys"]["storage"],)
            ).fetchone()
            if (
                parent is None
                or parent["digest"] != attempt["runtime"]["infrastructure"]["allocations"]["storage"]
                or parent["state"] == "released"
                or parent["uncertainty"] is not None
            ):
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        body = dict(
            kind="sandbox12_qualified_runtime_end_and_cleanup",
            attempt_id=attempt["id"],
            attempt_digest=attempt["digest"],
            runtime=attempt["runtime"],
            receipt=receipt,
            evidence_kind=attempt["runtime"]["evidence_kind"],
        )
        old = c.execute("SELECT body FROM physical_reconciliations WHERE allocation=?", (key,)).fetchone()
        if old and json.loads(old[0]) != body:
            raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
        if not old:
            c.execute("INSERT INTO physical_reconciliations VALUES(?,?)", (key, json.dumps(body)))
        c.execute(
            "UPDATE allocations SET state='released',reason='sandbox12_end_and_cleanup',uncertainty=NULL WHERE key=?",
            (key,),
        )


def infrastructure_bind(host, runtime):
    """Internal CONTROLLED DI composition. Real production enrolment stays absent.

    Two existing Host reservations have different lifetimes. Neither is child
    container usage. No VM/process is created by this software operation.
    """
    from .sandbox_adapter12 import BackendError

    p = runtime.profile
    l = p["limits"]
    scope = "qualification12infra:" + runtime.installation_id
    keys = {kind: "sandbox12infra:" + p["generation"] + ":" + kind for kind in ("process", "storage")}
    binding = dict(
        authority_id=host.authority_id,
        scope=scope,
        keys=keys,
        generation=p["generation"],
        profile_digest=digest(p),
        evidence_kind="CONTROLLED_TEST_ONLY",
        allocations={},
    )
    runtime.infrastructure = binding  # even partial admission is recoverable, never erased
    for kind, key in keys.items():
        demand = dict(
            schema_version=1,
            resource_class="tool" if kind == "process" else "retained_storage",
            resident_bytes=0,
            scratch_bytes=0,
            loading_bytes=l["overhead_bytes"] if kind == "process" else 0,
            tool_bytes=0,
            vram_bytes=0,
            cpu_millicores=l["overhead_cpu_millicores"] if kind == "process" else 0,
            processes=l["overhead_processes"] if kind == "process" else 0,
            disk_bytes=l["overhead_disk_bytes"] if kind == "storage" else 0,
            required_enforcement="admission_monitoring",
        )
        row = host.request(
            scope,
            key,
            demand,
            consumer=dict(kind="qualification12_infrastructure_" + kind, role="tool"),
            wait_seconds=1,
        )
        host.link(key, p["generation"])
        binding["allocations"][kind] = row["digest"]
        if row["state"] not in {"reserved", "active"} or row["uncertainty"] is not None:
            raise BackendError("infrastructure_admission_" + row["reason"])
        with host.transaction() as c:
            # Ownership of retained infrastructure, NOT a claim of a local PID.
            c.execute(
                "UPDATE allocations SET state='reserved',no_start_proven=1,reason='controlled_infrastructure_held' WHERE key=?",
                (key,),
            )
    return binding


def infrastructure_require(host, attempt):
    from .sandbox_adapter12 import BackendError

    binding = attempt["runtime"].get("infrastructure")
    if (
        not binding
        or binding["authority_id"] != host.authority_id
        or binding["generation"]
        != (
            attempt["runtime"]["profile"].get("local_image", {}).get("preparation_generation")
            if attempt["runtime"].get("evidence_kind") in {"ACTUAL_FIXED_BACKEND_PROBES81", "ACTUAL_SOLUTION_RUNTIME85"}
            else attempt["runtime"]["profile"]["generation"]
        )
        or binding["profile_digest"] != attempt["profile_digest"]
    ):
        raise BackendError("infrastructure_parent_missing")
    with host.transaction() as c:
        for kind, key in binding["keys"].items():
            row = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if (
                not row
                or row["scope"] != binding["scope"]
                or row["link"] != binding["generation"]
                or row["state"] != "reserved"
                or row["uncertainty"] is not None
            ):
                raise BackendError("infrastructure_parent_unavailable")
    # Existing global/current policy is still applied by each child request/start.


def infrastructure_end(host, runtime, *, process_end=False, storage_removed=False, unknown=False):
    """Test-only server event, never supplied by LocalAPI/client proof JSON."""
    from .sandbox_adapter12 import BackendError

    if (
        any(type(v) is not bool for v in (process_end, storage_removed, unknown))
        or unknown
        and (process_end or storage_removed)
    ):
        raise BackendError("infrastructure_end_facts")
    binding = runtime.infrastructure
    if binding is None or binding["authority_id"] != host.authority_id:
        raise BackendError("infrastructure_parent_missing")
    if (
        binding["generation"] != runtime.profile["generation"]
        or binding["profile_digest"] != digest(runtime.profile)
        or binding["evidence_kind"] != "CONTROLLED_TEST_ONLY"
    ):
        raise BackendError("infrastructure_identity")
    with host.transaction() as c:
        from spl.daemon.host_dependencies12 import children

        if children(c, binding, runtime.installation_id) and (process_end or storage_removed):
            raise BackendError("infrastructure_children_live", unknown=True)
        for kind, key in binding["keys"].items():
            row = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if row is None:
                if kind == "storage" and not storage_removed:
                    continue  # partially admitted parent
                raise BackendError("infrastructure_identity")
            if (
                row["scope"] != binding["scope"]
                or row["link"] != binding["generation"]
                or row["digest"] != binding.get("allocations", {}).get(kind)
            ):
                raise BackendError("infrastructure_identity")
            if unknown:
                c.execute(
                    "UPDATE allocations SET uncertainty='infrastructure_end_unknown',reason='infrastructure_end_unknown' WHERE key=? AND state!='released'",
                    (key,),
                )
                continue
            if kind == "process" and not process_end or kind == "storage" and not storage_removed:
                continue
            if row["state"] == "released":
                continue
            if kind == "storage" and not process_end:
                proc = c.execute("SELECT state FROM allocations WHERE key=?", (binding["keys"]["process"],)).fetchone()
                if not proc or proc[0] != "released":
                    raise BackendError("infrastructure_process_end_required")
            proof = dict(
                kind="controlled_infrastructure_" + kind + "_end", binding=binding, evidence_kind="CONTROLLED_TEST_ONLY"
            )
            old = c.execute("SELECT body FROM physical_reconciliations WHERE allocation=?", (key,)).fetchone()
            if old and json.loads(old[0]) != proof:
                raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            if not old:
                c.execute("INSERT INTO physical_reconciliations VALUES(?,?)", (key, json.dumps(proof)))
            c.execute(
                "UPDATE allocations SET state='released',uncertainty=NULL,reason='infrastructure_owned_end' WHERE key=?",
                (key,),
            )


def created_stopped(host, attempt, view):
    """No payload GO: effective stopped readback closes create uncertainty only."""
    proof = view["end"]
    binding = dict(
        attempt_id=attempt["id"],
        nonce=attempt["nonce"],
        request_digest=attempt["request_digest"],
        manifest_digest=attempt["solution_ref"]["digest"],
        suite_digest=attempt["suite_ref"]["digest"],
        profile_digest=attempt["profile_digest"],
        generation=attempt["runtime"]["profile"]["generation"],
    )
    if (
        proof is None
        or proof.get("binding") != binding
        or proof.get("container_id") != view["container_id"]
        or proof.get("kind") != "qualified_docker_pid_namespace_end"
    ):
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    if (
        not proof
        or proof["state"].get("Status") != "created"
        or proof["state"].get("Running") is not False
        or proof["state"].get("Pid") != 0
    ):
        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
    with host.transaction() as c:
        row = c.execute("SELECT * FROM allocations WHERE key=?", ("sandbox12:" + attempt["id"],)).fetchone()
        if (
            not row
            or row["link"] != attempt["id"]
            or row["scope"] != "qualification12:" + attempt["installation_id"]
            or proof["binding"]["attempt_id"] != attempt["id"]
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        ordinal = c.execute(
            "SELECT coalesce(max(ordinal),0)+1 FROM preparation_events WHERE allocation=?", (row["key"],)
        ).fetchone()[0]
        c.execute(
            "INSERT INTO preparation_events VALUES(?,?,?)",
            (
                row["key"],
                ordinal,
                json.dumps(dict(kind="sandbox12_created_stopped", attempt_digest=attempt["digest"], proof=proof)),
            ),
        )
        c.execute(
            "UPDATE allocations SET state='reserved',uncertainty=NULL,no_start_proven=1,reason='sandbox12_created_stopped' WHERE key=?",
            (row["key"],),
        )
