"""Closed offline Solution input volumes, built from existing opaque Core data.

No executable deserialization, imports or installers on Host. The trusted
preparation recipe must hash and materialize this exact data in the owned guest.
"""

import hashlib
import json
import re
from .validation import canonical, digest
from .solutions12 import closed
from .sandbox_adapter12 import BackendError


def validators(service, manifest):
    result = []
    for ref in manifest["validator_refs"]:
        record = service.store.metadata("validator", ref["id"], ref["revision"])
        if record["digest"] != ref["digest"]:
            raise BackendError("solution_validator_changed")
        for criterion in record["criteria"]:
            if criterion.startswith("core85:"):
                pin = json.loads(criterion[7:])
                closed(pin, {"version_id", "content_hash", "environment_digest"})
                if service.solutions._core(pin["version_id"])["pin"] != pin:
                    raise BackendError("solution_validator_core_changed")
                result.append(dict(metadata_ref=ref, core_ref=pin))
    if len(result) > 2:
        raise BackendError("solution_validator_count")
    return result


def bundle(service, ref):
    with service.store.transaction() as c:
        doc = service.solutions._owned(c, ref["id"], ref["revision"])
    if doc["digest"] != ref["digest"]:
        raise BackendError("solution_manifest_changed")
    m = doc["manifest"]
    service.solutions._validate_manifest(m)
    if len(m["core_refs"]) != 1:
        raise BackendError("solution_single_object_or_pipeline_required")
    # Models/prompts/artifacts are exact metadata but never ambient runtime inputs.
    # Explicit independent authoring is a different ordinary Task, not guest model.
    if m["model_constraints"] or m["prompt_constraints"] or m["artifact_refs"] or m["evidence_refs"]:
        raise BackendError("solution_execution_constraint_unavailable")
    entries = []
    files = {}
    vals = validators(service, m)
    for pin in [*m["core_refs"], *[v["core_ref"] for v in vals]]:
        core = service.solutions._core(pin["version_id"])
        if core["pin"] != pin:
            raise BackendError("solution_core_changed")
        source = service.registry.store.opaque_source(pin["version_id"])
        if source["content_hash"] != pin["content_hash"]:
            raise BackendError("solution_source_changed")
        name = pin["version_id"] + ".yaml"
        files[name] = source["source"].encode()
        entries.append(
            dict(
                core_ref=pin,
                entrypoint=source["entrypoint"],
                source_sha256=source["source_sha256"],
                kind=source["kind"],
            )
        )
    main = entries[0]
    value = dict(
        schema_version=3,
        manifest_digest=doc["digest"],
        solution_ref=ref,
        entrypoint=main["entrypoint"],
        core_ref=main["core_ref"],
        source_sha256=main["source_sha256"],
        validators=[dict(v, entry=next(x for x in entries if x["core_ref"] == v["core_ref"])) for v in vals],
        dependencies=m["dependencies"],
        environment=doc["core_metadata"][0]["environment"],
        input_schema=m["input_schema"],
        output_schema=m["output_schema"],
    )
    files["bundle.json"] = canonical(value)
    registration = dict(
        solution_ref=ref,
        installation_id=service.store.installation_id,
        owner_id=service.store.owner_id,
        manifest_digest=doc["digest"],
        core_ref=main["core_ref"],
        source_sha256=main["source_sha256"],
        dependency_digests=[d["digest"] for d in m["dependencies"]],
        input_volume="splime-q12-" + doc["digest"],
        files={n: dict(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest()) for n, raw in files.items()},
        bundle_digest=digest(value),
    )
    registration["digest"] = digest(registration)
    return registration, files


def package(services_and_refs, *, prepared_dependencies=()):
    """Offline recipe inputs; explicit owner metadata first, preparation second."""
    rows = []
    files = {}
    for service, ref in services_and_refs:
        row, blobs = bundle(service, ref)
        with service.store.transaction() as c:
            manifest = service.solutions._owned(c, ref["id"], ref["revision"])["manifest"]
        if any(d not in prepared_dependencies for d in manifest["dependencies"]):
            raise BackendError("solution_dependency_unprepared")
        row["input_names"] = {n: "s85-" + row["digest"][:16] + "-" + n for n in blobs}
        rows.append(row)
        for name, raw in blobs.items():
            files[row["input_names"][name]] = raw
    if not rows or len(rows) > 16 or len({r["manifest_digest"] for r in rows}) != len(rows) or len(files) > 64:
        raise BackendError("solution_registration_bound")
    value = dict(schema_version=1, kind="TRUSTED_OFFLINE_SOLUTION_INPUTS85", registrations=rows)
    files["solutions85.json"] = canonical(value)
    return value, files
