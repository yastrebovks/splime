"""Exact owner lifecycle on existing immutable Solution manifests/attempts.

Neither a result DTO, a controlled fixture, nor package availability is evidence.
Approval never creates an execution grant. All history is append-only.
"""

from .database import encode, decode
from .validation import digest, canonical, integer, validate, utc_now
from .solutions12 import closed
from .errors import PersonalError, ErrorCode

KIND = "ACTUAL_SOLUTION_RUNTIME85"


class SolutionLifecycle:
    def __init__(self, service):
        self.service = service
        self.store = service.store
        self.solutions = service.solutions

    def head(self, c, doc):
        row = c.execute(
            "SELECT body FROM solution12_lifecycle WHERE solution_id=? AND manifest_revision=? ORDER BY ordinal DESC LIMIT 1",
            (doc["solution"]["id"], doc["solution"]["revision"]),
        ).fetchone()
        return (
            decode(row[0])
            if row
            else dict(state="draft", ordinal=0, manifest_digest=doc["digest"], approval=None, evidence=None)
        )

    def _append(self, c, doc, state, **data):
        h = self.head(c, doc)
        if h["ordinal"] >= 128:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        event = dict(
            state=state,
            ordinal=h["ordinal"] + 1,
            manifest_digest=doc["digest"],
            approval=h.get("approval"),
            evidence=h.get("evidence"),
            actor=self.store.owner_id,
            recorded_at=utc_now(),
        )
        event.update(data)
        c.execute(
            "INSERT INTO solution12_lifecycle VALUES(?,?,?,?)",
            (doc["solution"]["id"], doc["solution"]["revision"], event["ordinal"], encode(event)),
        )
        return event

    def _command(self, c, body, result):
        c.execute(
            "INSERT INTO solution12_commands VALUES(?,?,?,?,?)",
            (body["operation_id"], self.store.owner_id, self.store.project_id, digest(body), encode(result)),
        )
        return result

    def _evidence(self, c, doc, attempt):
        d = self.service.qualification_attempts._owned(c, attempt)
        h = self.service.qualification_attempts._head(c, attempt)
        ref = dict(id=doc["solution"]["id"], revision=doc["solution"]["revision"], digest=doc["digest"])
        if (
            d["solution_ref"] != ref
            or d["runtime"] is None
            or d["runtime"]["evidence_kind"] != KIND
            or h["state"] != "completed"
            or h.get("verdict") != "PASS_SOLUTION_TESTS"
            or h.get("first_error")
            or h.get("cleanup_errors")
            or not h.get("batch_complete")
            or not h.get("end")
            or not h.get("removed")
            or not h.get("task_id")
        ):
            raise PersonalError(ErrorCode.PIN_MISSING)
        task = self.store._task_row(c, h["task_id"])
        budget = decode(task["budget"])
        if task["state"] != "succeeded" or budget["reserved_actions"] or self.store._holds(c, task["id"]):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        suite = self.service.solution_qualification._owned(
            c, "solution12_suites", d["suite_ref"]["id"], d["suite_ref"]["revision"]
        )
        expected = {case["id"] for case in suite["cases"]}
        if {o["id"] for o in h["outcomes"]} != expected or any(
            o["status"] not in {"PASS", "PASS_INPUT_VALIDATION_REJECTION"} for o in h["outcomes"]
        ):
            raise PersonalError(ErrorCode.PIN_MISSING)
        return dict(
            attempt_id=attempt,
            attempt_digest=d["digest"],
            observation_revision=h["revision"],
            observation_digest=digest(h),
            suite_ref=d["suite_ref"],
            runtime=d["runtime"],
            core_refs=d["core_refs"],
            dependencies=d["dependencies"],
            task_id=task["id"],
        )

    def tested(self, attempt):
        with self.store.transaction() as c:
            d = self.service.qualification_attempts._owned(c, attempt)
            doc = self.solutions._owned(c, d["solution_ref"]["id"], d["solution_ref"]["revision"])
            e = self._evidence(c, doc, attempt)
            h = self.head(c, doc)
            if h["state"] in {"retired", "revoked"}:
                return h
            if h.get("evidence") == e:
                return h
            return self._append(c, doc, "tested", evidence=e, approval=None)

    def change(self, entity, action, value):
        closed(value, {"operation_id", "expected_revision", "manifest_digest", "expected_state_revision"})
        validate("personal_id", value["operation_id"])
        integer(value["expected_revision"], minimum=1)
        integer(value["expected_state_revision"])
        b = dict(kind="solution_lifecycle85_" + action, id=entity, **value)
        with self.store.transaction() as c:
            prior = self.solutions._prior(c, b["operation_id"], b)
            if prior is not None:
                return prior
            doc = self.solutions._owned(c, entity)
            h = self.head(c, doc)
            if (
                doc["solution"]["revision"] != b["expected_revision"]
                or doc["digest"] != b["manifest_digest"]
                or h["ordinal"] != b["expected_state_revision"]
            ):
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=doc["solution"]["revision"])
            if c.execute("SELECT 1 FROM solution12_archives WHERE id=?", (entity,)).fetchone():
                raise PersonalError(ErrorCode.REVOKED)
            if action == "approve":
                if h["state"] != "tested" or h.get("evidence") is None:
                    raise PersonalError(ErrorCode.PIN_MISSING)
                e = self._evidence(c, doc, h["evidence"]["attempt_id"])
                if e != h["evidence"]:
                    raise PersonalError(ErrorCode.PIN_MISSING)
                approval = dict(
                    solution_ref=dict(id=entity, revision=doc["solution"]["revision"], digest=doc["digest"]),
                    evidence=e,
                    actor=self.store.owner_id,
                    scope="private_exact_revision",
                    grants_created=0,
                )
                approval["digest"] = digest(approval)
                event = self._append(c, doc, "approved", approval=approval)
            elif action in {"retire", "revoke"}:
                event = self._append(c, doc, "retired" if action == "retire" else "revoked", approval=None)
            else:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            return self._command(
                c,
                b,
                dict(
                    id=entity,
                    manifest_revision=doc["solution"]["revision"],
                    manifest_digest=doc["digest"],
                    lifecycle=event,
                ),
            )

    def resolve(self, c, ref, *, new=True):
        closed(ref, {"id", "revision", "digest"})
        doc = self.solutions._owned(c, ref["id"], ref["revision"])
        if doc["digest"] != ref["digest"]:
            raise PersonalError(ErrorCode.PIN_MISSING)
        if new and self.solutions._owned(c, ref["id"])["digest"] != doc["digest"]:
            raise PersonalError(ErrorCode.SUMMARY_CHANGED)
        if c.execute("SELECT 1 FROM solution12_archives WHERE id=?", (ref["id"],)).fetchone():
            raise PersonalError(ErrorCode.REVOKED)
        h = self.head(c, doc)
        if h["state"] != "approved" or h.get("approval") is None:
            raise PersonalError(ErrorCode.REVOKED)
        a = h["approval"]
        pin = a.get("digest")
        if (
            digest({k: v for k, v in a.items() if k != "digest"}) != pin
            or a["solution_ref"] != ref
            or a["evidence"] != h["evidence"]
        ):
            raise PersonalError(ErrorCode.PIN_MISSING)
        self.solutions._validate_manifest(doc["manifest"], connection=c)
        return doc, h

    def guard_context(self, c, context):
        ref = context["solution_ref"]
        if ref is None:
            return False
        row = c.execute(
            "SELECT 1 FROM solution12_manifests WHERE id=? AND revision=?", (ref["id"], ref["revision"])
        ).fetchone()
        if row is None:
            return False  # legacy metadata contract still applies
        doc, h = self.resolve(c, ref, new=False)
        if (
            context["route"] != "approved_solution"
            or context["object_version_ids"] != [r["version_id"] for r in doc["manifest"]["core_refs"]]
            or context["model_pin"] is not None
            or context["tool_digests"]
            or context["validator_digests"] != [v["digest"] for v in doc["manifest"]["validator_refs"]]
        ):
            raise PersonalError(ErrorCode.PIN_MISSING)
        return True

    def readiness(self, doc, *, connection=None):
        env = getattr(self.service, "solution_environment85", None)
        runtime = (
            env.runtimes.get(doc["digest"]) if env else getattr(self.service.qualification_attempts, "runtime", None)
        )
        if runtime is None or getattr(runtime, "evidence_kind", None) != KIND:
            return dict(available=False, reason="owned_solution_environment_unprepared", profile_digest=None)
        try:
            runtime.require_current()
            runtime.require_solution(doc, connection=connection)
            return dict(
                available=True,
                reason=None,
                profile_digest=digest(runtime.profile),
                generation=runtime.profile["generation"],
            )
        except Exception as e:
            return dict(
                available=False, reason=str(getattr(e, "code", "solution_environment_unavailable")), profile_digest=None
            )
