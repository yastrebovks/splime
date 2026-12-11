"""Private versioned data-only Solution drafts over existing Core and metadata.

No candidate source, interpreter probing, file paths, imports, test or execution.
Metadata annotations and idempotency receipts commit with the base Solution row.
"""

from __future__ import annotations
from typing import Any
import re
from .database import decode, encode
from .errors import ErrorCode, PersonalError
from .validation import canonical, digest, integer, text_bytes, validate
from .inference_adapter import output_schema

CAPABILITIES = {k: False for k in ("run", "test", "approve", "promote", "generate", "sandbox", "mcp_export")}
MANIFEST_KEYS = {
    "title",
    "applicability",
    "core_refs",
    "input_schema",
    "output_schema",
    "dependencies",
    "resource_policy",
    "effect_policy",
    "model_constraints",
    "prompt_constraints",
    "validator_refs",
    "artifact_refs",
    "evidence_refs",
}


def closed(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)


def bounded(values, maximum=16):
    if not isinstance(values, list) or len(values) > maximum:
        raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
    return values


def hashed(value):
    if not isinstance(value, str) or re.fullmatch("[a-f0-9]{64}", value) is None:
        raise PersonalError(ErrorCode.INVALID_SCHEMA)


class SolutionDrafts:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    def _core(self, version):
        validate("core_object_version_id", version)
        rows = self.service.registry.store.data_references(version)
        if not rows:
            raise PersonalError(ErrorCode.PIN_MISSING)
        r = rows[0]
        if r["kind"] not in ("function", "pipeline"):
            raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
        environment = r["environment"]
        result = dict(
            version_id=r["version_id"], content_hash=r["content_hash"], kind=r["kind"], environment=environment
        )
        result["pin"] = dict(
            version_id=result["version_id"], content_hash=result["content_hash"], environment_digest=digest(environment)
        )
        if len(canonical(result)) > 4096:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        return result

    def options(self):
        refs = []
        for plan in self.service.registry.store.data_references():
            try:
                refs.append(self._core(plan["version_id"]))
            except PersonalError:
                continue
        return dict(
            core_refs=refs,
            capabilities=dict(CAPABILITIES, generate=bool(self.service.engine)),
            scope="private_exact_solution85",
            reason="test_and_run_require_exact_live_trusted_environment; approval_requires_completed_owner_tests",
        )

    def _prior(self, c, operation, request):
        row = c.execute("SELECT * FROM solution12_commands WHERE id=?", (operation,)).fetchone()
        if row is None:
            return None
        if row["owner_id"] != self.store.owner_id or row["project_id"] != self.store.project_id:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        if row["digest"] != digest(request):
            raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
        return decode(row["result"])

    def _owned(self, c, entity, revision=None):
        validate("personal_id", entity)
        if revision is not None:
            integer(revision, minimum=1)
        row = c.execute(
            "SELECT body FROM solution12_manifests WHERE id=? AND owner_id=? AND project_id=?"
            + (" AND revision=?" if revision is not None else " ORDER BY revision DESC LIMIT 1"),
            (entity, self.store.owner_id, self.store.project_id, *([revision] if revision is not None else [])),
        ).fetchone()
        if row is None:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        return decode(row[0])

    def _view(self, c, doc):
        lifecycle = getattr(self.service, "solution_lifecycle", None)
        state = lifecycle.head(c, doc) if lifecycle else dict(state="draft", ordinal=0, approval=None, evidence=None)
        ready = (
            lifecycle.readiness(doc, connection=c)
            if lifecycle
            else dict(available=False, reason="owned_solution_environment_unprepared", profile_digest=None)
        )
        archived = bool(c.execute("SELECT 1 FROM solution12_archives WHERE id=?", (doc["solution"]["id"],)).fetchone())
        function_name = None
        try:
            function_name = self.service.registry.store.opaque_source(doc["manifest"]["core_refs"][0]["version_id"])[
                "entrypoint"
            ]
        except (ValueError, KeyError, IndexError):
            pass
        caps = dict(CAPABILITIES)
        caps.update(
            test=ready["available"] and not archived,
            approve=state["state"] == "tested" and not archived,
            run=ready["available"] and state["state"] == "approved" and not archived,
            sandbox=ready["available"],
            generate=bool(getattr(self.service, "engine", None)),
        )
        return dict(
            function_name=function_name,
            manifest=doc,
            state=state["state"],
            lifecycle=state,
            environment=ready,
            visibility="private",
            archived=archived,
            capabilities=caps,
            qualification="exact_owner_lifecycle85"
            if lifecycle
            else "structure_and_exact_metadata_refs_only_not_runnable_tested_or_approved",
            reason=ready["reason"],
        )

    def get(self, entity, revision=None):
        with self.store.transaction() as c:
            return self._view(c, self._owned(c, entity, revision))

    def list(self):
        with self.store.transaction() as c:
            ids = [
                r[0]
                for r in c.execute(
                    "SELECT id FROM solution12_manifests WHERE owner_id=? AND project_id=? AND id NOT IN(SELECT id FROM solution12_archives) GROUP BY id ORDER BY max(rowid) DESC LIMIT 100",
                    (self.store.owner_id, self.store.project_id),
                )
            ]
            return [self._view(c, self._owned(c, i)) for i in ids]

    def _validate_manifest(self, m, connection=None):
        closed(m, MANIFEST_KEYS)
        if len(canonical(m)) > 49152:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        text_bytes(m["title"], 200, nonempty=True)
        text_bytes(m["applicability"], 2048, nonempty=True)
        refs = bounded(m["core_refs"], 8)
        if not refs:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        cores = []
        for ref in refs:
            closed(ref, {"version_id", "content_hash", "environment_digest"})
            validate("core_object_version_id", ref["version_id"])
            hashed(ref["content_hash"])
            hashed(ref["environment_digest"])
            core = self._core(ref["version_id"])
            if core["content_hash"] != ref["content_hash"] or digest(core["environment"]) != ref["environment_digest"]:
                raise PersonalError(ErrorCode.PIN_MISSING)
            cores.append(core)
        if len({r["version_id"] for r in refs}) != len(refs):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        self.store._argument_schema(m["input_schema"])
        output_schema(m["output_schema"])
        closed(m["resource_policy"], {"max_tokens", "max_active_ms", "max_actions"})
        for key, limit in [("max_tokens", 8192), ("max_active_ms", 600000), ("max_actions", 12)]:
            integer(m["resource_policy"][key])
            if m["resource_policy"][key] > limit:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
        if m["effect_policy"] not in ("none", "read_selected_write_task"):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        for d in bounded(m["dependencies"]):
            closed(d, {"name", "version", "digest"})
            hashed(d["digest"])
            for key in ("name", "version"):
                if (
                    not isinstance(d[key], str)
                    or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+\-]{0,99}", d[key]) is None
                    or ".." in d[key]
                ):
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
        for kind, field, fields in [
            ("model", "model_constraints", {"id", "revision", "artifact_sha256", "runtime_digest"}),
            ("policy", "prompt_constraints", {"id", "revision", "digest"}),
            ("validator", "validator_refs", {"id", "revision", "digest"}),
        ]:
            for ref in bounded(m[field], 8):
                closed(ref, fields)
                validate("personal_id", ref["id"])
                integer(ref["revision"], minimum=1)
                record = (
                    self.store._metadata(connection, kind, ref["id"], ref["revision"])
                    if connection is not None
                    else self.store.metadata(kind, ref["id"], ref["revision"])
                )
                if any(record.get(k) != v for k, v in ref.items()):
                    raise PersonalError(ErrorCode.PIN_MISSING)
        for field in ("artifact_refs", "evidence_refs"):
            for ref in bounded(m[field], 8):
                validate("artifact_ref", ref)
                if (
                    self.store._artifact(connection, ref["id"])
                    if connection is not None
                    else self.store.artifact(ref["id"])
                ) != ref:
                    raise PersonalError(ErrorCode.PIN_MISSING)
        return cores

    def save(self, request):
        closed(request, {"operation_id", "id", "expected_revision", "manifest"})
        validate("personal_id", request["operation_id"])
        validate("personal_id", request["id"])
        integer(request["expected_revision"])
        if len(canonical(request)) > 65536:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        with self.store.transaction() as c:
            old = self._prior(c, request["operation_id"], request)
            if old is not None:
                return old
        m = decode(encode(request["manifest"]))
        cores = self._validate_manifest(m)
        entity = request["id"]
        rev = request["expected_revision"] + 1
        solution = dict(
            id=entity,
            revision=rev,
            object_version_ids=[r["version_id"] for r in cores],
            input_schema=m["input_schema"],
            output_schema=m["output_schema"],
            dependency_digests=[d["digest"] for d in m["dependencies"]],
            effect_class=m["effect_policy"],
            state="draft",
            visibility="private",
            test_evidence_refs=[],
            approval_digest=None,
        )
        solution["digest"] = digest(
            {k: v for k, v in solution.items() if k not in {"digest", "approval_digest", "state", "test_evidence_refs"}}
        )
        doc = dict(
            schema_version=1,
            kind="data_only_solution_draft",
            installation_id=self.store.installation_id,
            project_id=self.store.project_id,
            owner_id=self.store.owner_id,
            solution=solution,
            manifest=m,
            core_metadata=cores,
        )
        doc["digest"] = digest(doc)
        if len(canonical(doc)) > 65536:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        answer = {}

        def commit(c, existing):
            old = self._prior(c, request["operation_id"], request)
            if old is not None:
                answer.update(old)
                return
            current = (
                c.execute("SELECT max(revision) FROM solution12_manifests WHERE id=?", (entity,)).fetchone()[0] or 0
            )
            if current != request["expected_revision"]:
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=current)
            if existing:
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=current)
            if current:
                self._owned(c, entity)
            elif c.execute("SELECT count(DISTINCT id) FROM solution12_manifests").fetchone()[0] >= 100:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            if c.execute("SELECT 1 FROM solution12_archives WHERE id=?", (entity,)).fetchone():
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            c.execute(
                "INSERT INTO solution12_manifests VALUES('solution',?,?,?,?,?)",
                (entity, rev, self.store.owner_id, self.store.project_id, encode(doc)),
            )
            for ref in m["artifact_refs"] + m["evidence_refs"]:
                self.store._pin(c, ref["id"], "solution", f"{entity}:{rev}")
            answer.update(self._view(c, doc))
            c.execute(
                "INSERT INTO solution12_commands VALUES(?,?,?,?,?)",
                (request["operation_id"], self.store.owner_id, self.store.project_id, digest(request), encode(answer)),
            )
            self.store._hit("solution12_before_commit")

        self.store.put_metadata("solution", solution, _before_commit=commit)
        return answer

    def archive(self, entity, request):
        closed(request, {"operation_id", "expected_revision"})
        validate("personal_id", request["operation_id"])
        integer(request["expected_revision"], minimum=1)
        body = dict(kind="archive_solution_draft", id=entity, **request)
        with self.store.transaction() as c:
            prior = self._prior(c, request["operation_id"], body)
            if prior is not None:
                return prior
            doc = self._owned(c, entity)
            if doc["solution"]["revision"] != request["expected_revision"]:
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=doc["solution"]["revision"])
            result = dict(id=entity, revision=request["expected_revision"], archived=True)
            c.execute(
                "INSERT INTO solution12_commands VALUES(?,?,?,?,?)",
                (request["operation_id"], self.store.owner_id, self.store.project_id, digest(body), encode(result)),
            )
            c.execute("INSERT OR IGNORE INTO solution12_archives VALUES(?,?)", (entity, request["operation_id"]))
            return result

    def unavailable(self, entity):
        self.get(entity)
        raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
