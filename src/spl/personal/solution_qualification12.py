"""Bounded owner-fixed oracle and immutable preparation metadata; never execution."""

from __future__ import annotations
import math
import re
from jsonschema import Draft202012Validator
from referencing import Registry
from .database import decode, encode
from .errors import ErrorCode, PersonalError
from .validation import canonical, digest, integer, text_bytes, validate, SAFE_INTEGER, schema
from .solutions12 import closed, hashed, CAPABILITIES

SUITE_KEYS = {"operation_id", "id", "expected_revision", "solution_ref", "cases"}
REQUEST_KEYS = {"operation_id", "id", "solution_ref", "suite_ref", "backend_intent", "planned_resources"}


def literal(value, depth=0, count=None):
    """Validate before schema matching. Nothing here resolves data or imports code."""
    if count is None:
        count = [0]
    count[0] += 1
    if depth > 8 or count[0] > 8192:
        raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
    if value is None or type(value) is bool:
        return
    if type(value) is str:
        text_bytes(value, 4096)
        return
    if type(value) in (int, float):
        if not math.isfinite(value) or abs(value) > SAFE_INTEGER:
            raise PersonalError(ErrorCode.INVALID_JSON)
        return
    if type(value) is list:
        for item in value:
            literal(item, depth + 1, count)
        return
    if type(value) is dict:
        for key, item in value.items():
            text_bytes(key, 4096)
            literal(item, depth + 1, count)
        return
    raise PersonalError(ErrorCode.INVALID_JSON)


class SolutionQualification:
    def __init__(self, service):
        self.service, self.store, self.solutions = service, service.store, service.solutions

    def _front(self, value, keys):
        closed(value, keys)
        validate("personal_id", value["operation_id"])
        validate("personal_id", value["id"])
        # Bound direct SDK callers too, before canonicalization/JSON detachment.
        stack = [(value, 0)]
        nodes = size = 0
        while stack:
            item, depth = stack.pop()
            nodes += 1
            if nodes > 8192 or depth > 16:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            if isinstance(item, str):
                text_bytes(item, 69632)
                size += len(item.encode("utf-8"))
            elif type(item) is dict:
                if len(item) > 8192:
                    raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
                for key, child in item.items():
                    text_bytes(key, 4096)
                    size += len(key.encode("utf-8"))
                    stack.append((child, depth + 1))
            elif type(item) is list:
                if len(item) > 8192:
                    raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
                stack.extend((child, depth + 1) for child in item)
            elif item is not None and type(item) not in (bool, int, float):
                raise PersonalError(ErrorCode.INVALID_JSON)
            if size > 69632:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        if len(canonical(value)) > 69632:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        # Detach a caller's object before any transaction or callback.
        return decode(encode(value))

    def _ref(self, ref):
        closed(ref, {"id", "revision", "digest"})
        validate("personal_id", ref["id"])
        integer(ref["revision"], minimum=1)
        hashed(ref["digest"])

    def _solution(self, c, ref, *, writable=False):
        self._ref(ref)
        doc = self.solutions._owned(c, ref["id"], ref["revision"])
        if doc["digest"] != ref["digest"]:
            raise PersonalError(ErrorCode.PIN_MISSING)
        if writable and c.execute("SELECT 1 FROM solution12_archives WHERE id=?", (ref["id"],)).fetchone():
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        return doc

    def _owned(self, c, table, entity, revision=None):
        validate("personal_id", entity)
        if revision is not None:
            integer(revision, minimum=1)
        sql = f"SELECT body FROM {table} WHERE id=? AND owner_id=? AND project_id=?"
        args = [entity, self.store.owner_id, self.store.project_id]
        if table == "solution12_suites":
            if revision is not None:
                sql += " AND revision=?"
                args.append(revision)
            else:
                sql += " ORDER BY revision DESC LIMIT 1"
        row = c.execute(sql, args).fetchone()
        if row is None:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        return decode(row[0])

    def _document(self, kind, **fields):
        doc = dict(
            schema_version=1,
            kind=kind,
            installation_id=self.store.installation_id,
            project_id=self.store.project_id,
            owner_id=self.store.owner_id,
            provenance=dict(source="owner_fixed", actor_id=self.store.owner_id),
            **fields,
        )
        doc["digest"] = digest(doc)
        return doc

    def _history_bound(self, c, entity):
        # A full readback remains bounded without hiding/truncating old versions.
        size = 0
        for table in ("solution12_suites", "solution12_requests"):
            size += c.execute(
                f"SELECT coalesce(sum(length(CAST(body AS BLOB))),0) FROM {table} WHERE solution_id=?", (entity,)
            ).fetchone()[0]
        size += c.execute(
            "SELECT coalesce(sum(length(CAST(o.body AS BLOB))),0) FROM solution12_observations o JOIN solution12_requests r ON r.id=o.request_id WHERE r.solution_id=?",
            (entity,),
        ).fetchone()[0]
        if size > 4 * 1024 * 1024 - 65536:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)

    def _ack(self, c, request, result):
        c.execute(
            "INSERT INTO solution12_commands VALUES(?,?,?,?,?)",
            (request["operation_id"], self.store.owner_id, self.store.project_id, digest(request), encode(result)),
        )
        self.store._hit("qualification12_before_commit")
        return result

    def save_suite(self, value):
        request = self._front(value, SUITE_KEYS)
        integer(request["expected_revision"], maximum=15)
        command = dict(kind="save_acceptance_suite12", **request)
        with self.store.transaction() as c:
            prior = self.solutions._prior(c, request["operation_id"], command)
            if prior is not None:
                return prior
            solution = self._solution(c, request["solution_ref"], writable=True)
            cases = request["cases"]
            if not isinstance(cases, list) or not 1 <= len(cases) <= 16:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            ids, names, count = set(), set(), [0]
            for case in cases:
                closed(case, {"id", "name", "input", "expected"})
                validate("personal_id", case["id"])
                text_bytes(case["name"], 128, nonempty=True)
                if case["id"] in ids or case["name"] in names:
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
                ids.add(case["id"])
                names.add(case["name"])
                literal(case["input"], count=count)
                expected = case["expected"]
                if not isinstance(expected, dict):
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
                valid_input = Draft202012Validator(
                    {**solution["manifest"]["input_schema"], "$defs": schema()["$defs"]}, registry=Registry()
                ).is_valid(case["input"])
                if expected.get("kind") == "success":
                    closed(expected, {"kind", "output"})
                    literal(expected["output"], count=count)
                    if not valid_input or not Draft202012Validator(
                        solution["manifest"]["output_schema"], registry=Registry()
                    ).is_valid(expected["output"]):
                        raise PersonalError(ErrorCode.INVALID_SCHEMA)
                else:
                    closed(expected, {"kind", "stage", "contract", "code"})
                    if (
                        expected
                        != dict(
                            kind="rejection",
                            stage="input_validation",
                            contract="solution_input_schema",
                            code="invalid_schema",
                        )
                        or valid_input
                    ):
                        raise PersonalError(ErrorCode.INVALID_SCHEMA)
            current = (
                c.execute("SELECT max(revision) FROM solution12_suites WHERE id=?", (request["id"],)).fetchone()[0] or 0
            )
            if current != request["expected_revision"]:
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=current)
            if current:
                old = self._owned(c, "solution12_suites", request["id"])
                if old["solution_ref"]["id"] != request["solution_ref"]["id"]:
                    raise PersonalError(ErrorCode.PIN_MISSING)
            elif (
                c.execute(
                    "SELECT count(DISTINCT id) FROM solution12_suites WHERE solution_id=?",
                    (request["solution_ref"]["id"],),
                ).fetchone()[0]
                >= 100
            ):
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            doc = self._document(
                "owner_fixed_acceptance_suite",
                id=request["id"],
                revision=current + 1,
                solution_ref=request["solution_ref"],
                cases=cases,
            )
            if len(canonical(doc)) > 65536:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            c.execute(
                "INSERT INTO solution12_suites VALUES(?,?,?,?,?,?,?)",
                (
                    doc["id"],
                    doc["revision"],
                    self.store.owner_id,
                    self.store.project_id,
                    request["solution_ref"]["id"],
                    request["solution_ref"]["revision"],
                    encode(doc),
                ),
            )
            self._history_bound(c, request["solution_ref"]["id"])
            self.store._hit("qualification12_after_suite")
            return self._ack(c, command, doc)

    @staticmethod
    def _observation(request):
        def fact(state, reason):
            return dict(state=state, reason=reason)

        return dict(
            structure=fact("valid", "bounded_metadata_validated_not_executed"),
            exact_refs=fact("valid", "exact_solution_full_manifest_and_suite_digests_verified"),
            backend=fact(
                "unavailable",
                "backend_unselected"
                if request["backend_intent"]["kind"] == "unselected"
                else "desired_backend_not_qualified",
            ),
            dependency_preparation=fact("not_evaluated", "no_trusted_dependency_preparation_evidence"),
            resource_admission=fact("not_evaluated", "planned_budget_only_no_admission_or_reservation"),
            security_isolation=fact("unavailable", "no_qualified_solution_security_isolation"),
            independent_tests=fact("not_evaluated", "solution_tests_not_run"),
            external_gates=fact("unavailable", "full11_hr11_unaccepted_full12_execution_unqualified"),
        )

    def create_request(self, value, *, _before_commit=None):
        request = self._front(value, REQUEST_KEYS)
        command = dict(kind="create_qualification_request12", **request)
        with self.store.transaction() as c:
            prior = self.solutions._prior(c, request["operation_id"], command)
            if prior is not None:
                if _before_commit is not None:
                    _before_commit(c, prior["request"])
                return prior
            self._solution(c, request["solution_ref"], writable=True)
            self._ref(request["suite_ref"])
            suite = self._owned(c, "solution12_suites", request["suite_ref"]["id"], request["suite_ref"]["revision"])
            if suite["digest"] != request["suite_ref"]["digest"] or suite["solution_ref"] != request["solution_ref"]:
                raise PersonalError(ErrorCode.PIN_MISSING)
            intent = request["backend_intent"]
            if isinstance(intent, dict) and intent.get("kind") == "unselected":
                closed(intent, {"kind"})
            else:
                closed(intent, {"kind", "family", "profile_digest"})
                if (
                    intent["kind"] != "desired"
                    or not isinstance(intent["family"], str)
                    or re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", intent["family"]) is None
                ):
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
                if intent["profile_digest"] is not None:
                    hashed(intent["profile_digest"])
            budget = request["planned_resources"]
            closed(budget, {"max_tokens", "max_active_ms", "max_actions"})
            for key, limit in [("max_tokens", 8192), ("max_active_ms", 600000), ("max_actions", 12)]:
                integer(budget[key], maximum=limit)
            if c.execute("SELECT 1 FROM solution12_requests WHERE id=?", (request["id"],)).fetchone():
                raise PersonalError(ErrorCode.REVISION_CONFLICT)
            if (
                c.execute(
                    "SELECT count(*) FROM solution12_requests WHERE solution_id=?", (request["solution_ref"]["id"],)
                ).fetchone()[0]
                >= 100
            ):
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            doc = self._document(
                "qualification_preparation_request",
                **{k: request[k] for k in ("id", "solution_ref", "suite_ref", "backend_intent", "planned_resources")},
            )
            if len(canonical(doc)) > 16384:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            c.execute(
                "INSERT INTO solution12_requests VALUES(?,?,?,?,?,?,?,?)",
                (
                    doc["id"],
                    self.store.owner_id,
                    self.store.project_id,
                    request["solution_ref"]["id"],
                    request["solution_ref"]["revision"],
                    request["suite_ref"]["id"],
                    request["suite_ref"]["revision"],
                    encode(doc),
                ),
            )
            self.store._hit("qualification12_after_request")
            c.execute(
                "INSERT INTO solution12_observations VALUES(?,?)", (doc["id"], encode(self._observation(request)))
            )
            self._history_bound(c, request["solution_ref"]["id"])
            if _before_commit is not None:
                _before_commit(c, doc)
            return self._ack(c, command, self._view(c, doc))

    def _view(self, c, doc):
        observation = decode(
            c.execute("SELECT body FROM solution12_observations WHERE request_id=?", (doc["id"],)).fetchone()[0]
        )
        archived = bool(
            c.execute("SELECT 1 FROM solution12_archives WHERE id=?", (doc["solution_ref"]["id"],)).fetchone()
        )
        attempts = (
            getattr(self.service, "qualification_attempts", None)
            if hasattr(self, "service")
            else getattr(self.solutions.service, "qualification_attempts", None)
        )
        head = None
        attempt = None
        if attempts is not None:
            row = c.execute(
                "SELECT id,body FROM solution12_attempts WHERE request_id=? ORDER BY rowid DESC LIMIT 1", (doc["id"],)
            ).fetchone()
            if row:
                attempt = decode(row["body"])
                head = attempts._head(c, row["id"])
        ready = (
            self.solutions.service.solution_lifecycle.readiness(self._solution(c, doc["solution_ref"]), connection=c)
            if hasattr(self.solutions.service, "solution_lifecycle")
            else dict(available=False, reason="owned_solution_environment_unprepared")
        )
        return dict(
            request=doc,
            observation=observation,
            state=head["state"] if head else "test_available" if ready["available"] else "blocked_prerequisite",
            capabilities=dict(CAPABILITIES, test=ready["available"] and not archived),
            latest_attempt=dict(attempt=attempt, observation=head) if head else None,
            current_blockers=["solution_archived"] if archived else [] if ready["available"] else [ready["reason"]],
        )

    def get_suite(self, entity, revision):
        with self.store.transaction() as c:
            return self._owned(c, "solution12_suites", entity, revision)

    def get_request(self, entity):
        with self.store.transaction() as c:
            return self._view(c, self._owned(c, "solution12_requests", entity))

    def for_solution(self, entity):
        with self.store.transaction() as c:
            self.solutions._owned(c, entity)
            suites = [
                decode(r[0])
                for r in c.execute(
                    "SELECT body FROM solution12_suites WHERE solution_id=? AND owner_id=? AND project_id=? ORDER BY rowid",
                    (entity, self.store.owner_id, self.store.project_id),
                )
            ]
            requests = [
                self._view(c, decode(r[0]))
                for r in c.execute(
                    "SELECT body FROM solution12_requests WHERE solution_id=? AND owner_id=? AND project_id=? ORDER BY rowid",
                    (entity, self.store.owner_id, self.store.project_id),
                )
            ]
            return dict(suites=suites, requests=requests, capabilities=dict(CAPABILITIES))
