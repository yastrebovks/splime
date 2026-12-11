"""Bounded parser-only source intake using Core's existing preparation/compiler.

Untrusted source is recorded even when invalid. No imports, evaluation, workdir,
installer or dependency resolution happens here. Executable validators are Core
objects prepared by the same boundary and only run in the guest.
"""

import sys
from .validation import canonical, digest, validate, utc_now
from .database import encode, decode
from .solutions12 import closed
from .errors import PersonalError, ErrorCode


class SolutionSources:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    def intake(self, value):
        closed(value, {"operation_id", "request", "provenance"})
        validate("personal_id", value["operation_id"])
        if len(canonical(value)) > 32768:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        body = dict(kind="solution_source85", **value)
        with self.store.transaction() as c:
            prior = self.service.solutions._prior(c, value["operation_id"], body)
            if prior is not None:
                return prior
        p = value["provenance"]
        if type(p) is not dict or p.get("kind") not in {"owner_source", "owner_correction", "guided_task"}:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if p["kind"] == "guided_task":
            closed(p, {"kind", "task_id", "result_sha256"})
            t = self.store.task(p["task_id"])
            r = self.service.engine.view(t["id"])["execution"]["result"] if self.service.engine else None
            if (
                t["state"] != "succeeded"
                or not t["original_request"].startswith("SPLIME_SOLUTION_AUTHOR85\n")
                or not r
                or r.get("artifact", {}).get("sha256") != p["result_sha256"]
            ):
                raise PersonalError(ErrorCode.PIN_MISSING)
            from .validation import loads

            saved = loads(self.store.read_artifact(r["artifact"]["id"]), max_bytes=65536)
            answer = saved.get("answer") if type(saved) is dict else None
            if type(answer) is not str:
                raise PersonalError(ErrorCode.PIN_MISSING)
            source = answer.strip()
            if source.startswith("```python\n") and source.endswith("```"):
                source = source[10:-3].strip()
            req = value["request"]
            if (
                type(req) is not dict
                or len(req.get("sources", [])) != 1
                or req["sources"][0].get("text", "").strip() != source
            ):
                raise PersonalError(ErrorCode.PIN_MISSING)
        elif p["kind"] == "owner_correction":
            closed(p, {"kind", "predecessor_operation_id"})
            self.get(p["predecessor_operation_id"])
        else:
            closed(p, {"kind"})
        from spl.core.source_preparation import prepare_source, prepared_manifest
        from spl.daemon.prepared_validation import serialize_validated_prepared_object

        try:
            result = prepare_source(value["request"])
            if result["status"] == "ready":
                prepared = result["prepared"]
                manifest = prepared_manifest(prepared)
                yaml, entrypoint, runtime = serialize_validated_prepared_object(manifest, prepared["canonical_ir"])
                if len(yaml.encode()) > 32768:
                    raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
                # managed_no_interpreter_probes is set by LocalRegistry; register never
                # executes source. Existing Core registry owns all Object version identity.
                env = "solution85-opaque-data-v1"
                self.service.registry.store.register_env(env, sys.executable)
                record = self.service.registry.store.register_object(
                    prepared["canonical_ir"]["name"],
                    entrypoint,
                    env,
                    yaml_text=yaml,
                    runtime_config=runtime,
                    description="Untrusted owner source; static preparation is not execution or approval",
                )
                from .source_signature import inspect_source

                inspection = inspect_source(
                    dict(text=value["request"]["sources"][0]["text"], entrypoint=value["request"]["entrypoints"][0])
                )
                signature = next((f for f in inspection["functions"] if f["name"] == inspection["selected"]), None)
                outcome = dict(
                    status="draft_untrusted",
                    core_ref=self.service.solutions._core(record["version_id"])["pin"],
                    source_sha256=record["yaml_sha256"],
                    prepared_digest=manifest["prepared_hash"],
                    diagnostics=result["diagnostics"],
                    signature=signature,
                )
            else:
                outcome = dict(
                    status="invalid_untrusted_draft",
                    core_ref=None,
                    source_sha256=None,
                    diagnostics=result["diagnostics"],
                )
        except PersonalError:
            raise
        except Exception as e:
            outcome = dict(
                status="invalid_untrusted_draft",
                core_ref=None,
                source_sha256=None,
                diagnostics=[dict(code="source_preparation_refused", detail=type(e).__name__)],
            )
        doc = dict(
            operation_id=value["operation_id"],
            owner_id=self.store.owner_id,
            project_id=self.store.project_id,
            source_request=value["request"],
            source_request_digest=digest(value["request"]),
            provenance=p,
            recorded_at=utc_now(),
            outcome=outcome,
        )
        doc["digest"] = digest(doc)
        with self.store.transaction() as c:
            prior = self.service.solutions._prior(c, value["operation_id"], body)
            if prior is not None:
                return prior
            c.execute(
                "INSERT INTO solution12_sources VALUES(?,?,?,?)",
                (value["operation_id"], self.store.owner_id, self.store.project_id, encode(doc)),
            )
            return self.service.solution_lifecycle._command(c, body, doc)

    def get(self, operation):
        validate("personal_id", operation)
        with self.store.transaction() as c:
            row = c.execute(
                "SELECT body FROM solution12_sources WHERE operation_id=? AND owner_id=? AND project_id=?",
                (operation, self.store.owner_id, self.store.project_id),
            ).fetchone()
            if row is None:
                raise PersonalError(ErrorCode.MISSING_ENTITY)
            return decode(row[0])
