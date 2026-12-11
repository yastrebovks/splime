"""Versioned Solution resolver/composer integrated into ordinary08 Task/ledger.

No second Task is created for an execution attempt. Approval and execution grant
are separate exact authorities; current revocation and immutable input/source
pins are checked at admission, create and GO. No automatic effect retry.
"""

import io
import copy
import hashlib
from jsonschema import Draft202012Validator
from referencing import Registry
from .database import encode, decode
from .validation import canonical, digest, new_id, schema
from .solutions12 import closed
from .solution_qualification12 import literal
from .sandbox_adapter12 import BackendError, FAMILY
from .errors import PersonalError, ErrorCode
from .task_tools import work


class SolutionExecution:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    def resolve(self, ref, arguments, *, new=True, connection=None):
        literal(arguments)
        if len(canonical(arguments)) > 4096:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        if connection is None:
            with self.store.transaction() as c:
                doc, h = self.service.solution_lifecycle.resolve(c, ref, new=new)
        else:
            doc, h = self.service.solution_lifecycle.resolve(connection, ref, new=new)
        if not Draft202012Validator(
            {**doc["manifest"]["input_schema"], "$defs": schema()["$defs"]}, registry=Registry()
        ).is_valid(arguments):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        env = getattr(self.service, "solution_environment85", None)
        if env is None:
            raise BackendError("owned_solution_environment_unprepared")
        runtime = env.for_ref(ref)
        runtime.require_current()
        runtime.require_solution(doc, connection=connection)
        if runtime.identity() != h["evidence"]["runtime"]:
            raise BackendError("approved_solution_environment_changed")
        return doc, h, runtime

    def describe(self, value):
        closed(value, {"solution_ref"})
        ref = value["solution_ref"]
        with self.store.transaction() as c:
            closed(ref, {"id", "revision", "digest"})
            doc = self.service.solutions._owned(c, ref["id"], ref["revision"])
            if doc["digest"] != ref["digest"]:
                raise PersonalError(ErrorCode.PIN_MISSING)
            view = self.service.solutions._view(c, doc)
        return dict(
            solution_ref=ref,
            manifest=doc["manifest"],
            lifecycle=view["lifecycle"],
            environment=view["environment"],
            capabilities=view["capabilities"],
            visibility="private",
            execution_grant=False,
        )

    def search(self, value):
        closed(value, {"query", "arguments"})
        from .validation import text_bytes

        text_bytes(value["query"], 256)
        literal(value["arguments"])
        if len(canonical(value["arguments"])) > 4096:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        terms = value["query"].casefold().split()
        matches = []
        truncated = False
        # Count the server-owned window separately: list() is intentionally capped.
        with self.store.transaction() as c:
            total = c.execute(
                "SELECT count(DISTINCT id)FROM solution12_manifests WHERE owner_id=?AND project_id=?AND id NOT IN(SELECT id FROM solution12_archives)",
                (self.store.owner_id, self.store.project_id),
            ).fetchone()[0]
        base = dict(
            scope="private_owner_current_revisions",
            matches=matches,
            selected=None,
            automatic_execution=False,
            truncated=False,
            limits=dict(matches=20, response_bytes=16384, scanned_revisions=100),
            scan_truncated=total > 100,
        )
        for v in self.service.solutions.list():
            doc = v["manifest"]
            m = doc["manifest"]
            hay = (m["title"] + " " + m["applicability"]).casefold()
            if any(t not in hay for t in terms):
                continue
            compatible = Draft202012Validator(
                {**m["input_schema"], "$defs": schema()["$defs"]}, registry=Registry()
            ).is_valid(value["arguments"])
            item = dict(
                solution_ref=dict(id=doc["solution"]["id"], revision=doc["solution"]["revision"], digest=doc["digest"]),
                title=m["title"],
                applicability=m["applicability"],
                input_compatible=compatible,
                state=v["state"],
                runnable=compatible and v["capabilities"]["run"],
                reason="input_schema_incompatible"
                if not compatible
                else v["reason"] or None
                if v["state"] == "approved"
                else "exact_version_not_approved",
            )
            if len(matches) >= 20 or len(canonical(dict(base, matches=matches + [item], truncated=False))) > 16384:
                truncated = True
                break
            matches.append(item)
        return dict(base, truncated=truncated or total > 100)

    def compose(self, entity, value, *, authorization=None):
        with self.service.lock:
            return self._compose(entity, value, authorization=authorization)

    def _compose(self, entity, value, *, authorization=None):
        keys = {"operation_id", "solution_ref", "arguments", "effect_consent"}
        if type(value) is not dict or set(value) not in (keys, keys | {"expected_output"}):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        from .validation import validate

        validate("personal_id", value["operation_id"])
        if value["solution_ref"]["id"] != entity or value["effect_consent"] is not True:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        b = dict(kind="compose_solution85", **value)
        if authorization is not None:
            parent = authorization["parent"]
            index = authorization["export_index"]
            b["connection_authorization14"] = dict(id=parent["id"], revision=parent["revision"], export_index=index)
        with self.store.transaction() as c:
            prior = self.service.solutions._prior(c, b["operation_id"], b)
            if prior is not None:
                return prior
        doc, h, runtime = self.resolve(value["solution_ref"], value["arguments"])
        engine = self.service.engine
        if engine is None:
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
        policy = self.service.context.policies.active(role="assistant")
        criteria = [
            "Independent output schema, exact approved source/environment and bounded literal file; owner-fixed tests "
            + h["evidence"]["suite_ref"]["digest"]
        ]
        expected_output = value.get("expected_output")
        if "expected_output" not in value:
            suite = self.service.solution_qualification.get_suite(
                h["evidence"]["suite_ref"]["id"], h["evidence"]["suite_ref"]["revision"]
            )
            matches = [
                c["expected"]["output"]
                for c in suite["cases"]
                if c["expected"]["kind"] == "success" and canonical(c["input"]) == canonical(value["arguments"])
            ]
            if not matches or any(canonical(x) != canonical(matches[0]) for x in matches):
                raise BackendError("explicit_owner_output_criterion_required")
            expected_output = matches[0]
        literal(expected_output)
        if not Draft202012Validator(doc["manifest"]["output_schema"], registry=Registry()).is_valid(expected_output):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        binding = dict(
            solution_ref=value["solution_ref"],
            approval_digest=h["approval"]["digest"],
            core_refs=doc["manifest"]["core_refs"],
            dependencies=doc["manifest"]["dependencies"],
            resource_policy=doc["manifest"]["resource_policy"],
            effect_policy=doc["manifest"]["effect_policy"],
            validator_refs=doc["manifest"]["validator_refs"],
            environment=runtime.identity(),
            arguments=value["arguments"],
            expected_output=expected_output,
            effect_consent=True,
        )
        binding["digest"] = digest(binding)
        text = (
            "Approved Solution: "
            + doc["manifest"]["title"]
            + "\nInput: "
            + canonical(value["arguments"]).decode()
            + "\nOwner-fixed expected output: "
            + canonical(expected_output).decode()
            + "\nExact execution binding: "
            + binding["digest"]
        )
        if len(text.encode()) > 8192:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        cp = self.service.context.assemble(text, criteria, policy, {}, None, deterministic_route=True)
        ctx = dict(
            revision=1,
            route="approved_solution",
            object_version_ids=[r["version_id"] for r in doc["manifest"]["core_refs"]],
            solution_ref=value["solution_ref"],
            model_pin=None,
            tool_digests=[],
            validator_digests=[r["digest"] for r in doc["manifest"]["validator_refs"]],
            resource_profile=self.service.host.execution_profile(),
            policy_ref=dict(id=policy["id"], revision=policy["revision"]),
            context_plan_digest=cp["digest"],
        )
        parent_ref = None
        limits = dict(max_tokens=1, max_actions=6, max_active_ms=180000, wall_seconds=600)
        if authorization is not None:
            from .validation import integer

            integer(index, maximum=15)
            with self.store.transaction() as c:
                current = self.store._authorization(c, dict(id=parent["id"], revision=parent["revision"]))
            if current != parent or parent["binding"]["kind"] != "connection" or index >= len(parent["exports"]):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            export = parent["exports"][index]
            selected = export["context"]
            if (
                selected["solution_ref"] != value["solution_ref"]
                or selected["object_version_ids"] != ctx["object_version_ids"]
                or selected["validator_digests"] != ctx["validator_digests"]
                or selected["model_pin"] is not None
                or selected["tool_digests"]
                or export["effects"] != "read_selected_write_task"
                or export["argument_schema_digest"] != digest(doc["manifest"]["input_schema"])
            ):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            self.service.context.check(selected)
            ctx = copy.deepcopy(selected)
            cp = self.service.context.plan(ctx["context_plan_digest"])
            parent_ref = dict(id=parent["id"], revision=parent["revision"])
            limits = {k: min(v, parent["budget_limits"][k]) for k, v in limits.items()}
        draft = dict(
            id=b["operation_id"],
            installation_id=self.store.installation_id,
            project_id=self.store.project_id,
            owner_id=self.store.owner_id,
            revision=1,
            payload=dict(kind="freeform", text=text, input_refs=[]),
            lineage=None,
            launch_summary_digest=None,
        )
        snap = dict(
            draft_id=draft["id"],
            draft_revision=1,
            payload=draft["payload"],
            context=ctx,
            budget_limits=limits,
            scope=dict(
                input_refs=[], tool_digests=[], effects="read_selected_write_task", output_policy="new_task_owned"
            ),
            authorization_template_ref=parent_ref,
        )
        snap["summary_digest"] = digest(snap)
        draft["launch_summary_digest"] = snap["summary_digest"]
        plan = dict(
            route="solution",
            requested_route="solution",
            context09=cp["digest"],
            context=ctx,
            context_options={},
            inputs=[],
            expected=None,
            entry=None,
            profile_digest=digest(runtime.profile),
            snapshot=snap,
            criteria=criteria,
            phase_limits=dict(inference_calls=0, tool_calls=1, questions=0, steps=1, retries=0, retained_bytes=65536),
            blocked_reason=None,
            solution85=binding,
            attempt_id85=new_id(),
            request_id85=new_id(),
            case_id85=new_id(),
        )
        result = dict(
            draft=draft,
            summary=snap,
            request_digest=digest(snap),
            launch=dict(route="solution", expected=None, phase_limits=plan["phase_limits"], blocked_reason=None),
            solution85=binding,
        )

        def commit(c, _draft):
            c.execute("INSERT INTO task08_previews VALUES(?,?,?)", (draft["id"], 1, encode(plan)))
            self.service.solution_lifecycle._command(c, b, result)

        self.store.save_draft(draft, expected_revision=0, _before_commit=commit)
        return result

    def guard(self, task_id):
        w = work(self.store, task_id)
        if w is None or w["plan"]["route"] != "solution":
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        b = w["plan"]["solution85"]
        if digest({k: v for k, v in b.items() if k != "digest"}) != b["digest"] or not w["plan"]["snapshot"]["payload"][
            "text"
        ].endswith(b["digest"]):
            raise PersonalError(ErrorCode.PIN_MISSING)
        with self.store.transaction() as c:
            row = self.store._task_row(c, task_id)
            task = self.store._task(c, task_id)
            self.store._start_guards(c, row)
            self._admission(c, task_id)
            doc, h, runtime = self.resolve(b["solution_ref"], b["arguments"], new=False, connection=c)
            grants = [decode(r[0]) for r in c.execute("SELECT body FROM grants WHERE task_id=?", (task_id,))]
            if len(grants) != 1:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            g = grants[0]
            if (
                task["context"] != w["plan"]["context"]
                or task["accepted_snapshot"] != w["plan"]["snapshot"]
                or h["approval"]["digest"] != b["approval_digest"]
                or runtime.identity() != b["environment"]
            ):
                raise PersonalError(ErrorCode.PIN_MISSING)
            if (
                g["context"] != task["context"]
                or g["effects"] != "read_selected_write_task"
                or g["output_namespace"] != "task:" + task_id
                or g["owner_id"] != self.store.owner_id
                or g["installation_id"] != self.store.installation_id
                or not b["effect_consent"]
            ):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
        return doc, h, runtime

    def _binding(self, tid):
        w = work(self.store, tid)
        p = w["plan"]
        with self.store.transaction() as c:
            row = c.execute("SELECT body FROM solution12_executions WHERE task_id=?", (tid,)).fetchone()
            if row:
                ex = decode(row[0])
                self._execution_identity(c, ex, task_id=tid)
                return ex
        self.guard(tid)
        b = p["solution85"]
        h = self.service.solutions.get(b["solution_ref"]["id"], b["solution_ref"]["revision"])["lifecycle"]
        suite = h["evidence"]["suite_ref"]
        request = dict(
            operation_id=p["request_id85"],
            id=p["request_id85"],
            solution_ref=b["solution_ref"],
            suite_ref=suite,
            backend_intent=dict(kind="desired", family=FAMILY, profile_digest=p["profile_digest"]),
            planned_resources=dict(max_tokens=0, max_active_ms=30000, max_actions=6),
        )
        ex = dict(
            task_id=tid,
            request_id=p["request_id85"],
            attempt_id=p["attempt_id85"],
            case_id=p["case_id85"],
            solution_ref=b["solution_ref"],
            suite_ref=suite,
            arguments=b["arguments"],
            expected_output=b["expected_output"],
            binding_digest=b["digest"],
        )

        def bind(c, request_doc):
            if (
                request_doc["id"] != ex["request_id"]
                or request_doc["solution_ref"] != ex["solution_ref"]
                or request_doc["suite_ref"] != ex["suite_ref"]
            ):
                raise PersonalError(ErrorCode.PIN_MISSING)
            prior = c.execute("SELECT body FROM solution12_executions WHERE task_id=?", (tid,)).fetchone()
            if prior:
                if decode(prior[0]) != ex:
                    raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
            else:
                c.execute(
                    "INSERT INTO solution12_executions VALUES(?,?,?,?)",
                    (tid, ex["request_id"], ex["attempt_id"], encode(ex)),
                )
            self.store._hit("solution85_before_execution_binding_commit")

        self.service.solution_qualification.create_request(request, _before_commit=bind)
        return ex

    def step(self, tid):
        w = work(self.store, tid)
        q = self.service.qualification_attempts
        ex = self._binding(tid)
        try:
            current = q.get(ex["attempt_id"])
        except PersonalError as e:
            if e.code != ErrorCode.MISSING_ENTITY:
                raise
            q.create(dict(operation_id=ex["attempt_id"], id=ex["attempt_id"], request_id=ex["request_id"]))
            current = q.get(ex["attempt_id"])
        h = current["observation"]

        def command(action):
            head = q.get(ex["attempt_id"])["observation"]
            return getattr(q, action)(ex["attempt_id"], dict(operation_id=new_id(), expected_revision=head["revision"]))

        if self.store.task(tid)["state"] == "cancel_requested" and h["state"] not in {
            "completed",
            "failed",
            "cancelled",
            "blocked",
        }:
            command("cancel")
        elif h["state"] == "queued":
            command("advance")
        elif h["state"] not in {"completed", "failed", "cancelled", "blocked"}:
            command("reconcile")
            h = q.get(ex["attempt_id"])["observation"]
            if h.get("end") and not h.get("removed"):
                command("finalize")
        h = q.get(ex["attempt_id"])["observation"]
        t = self.store.task(tid)
        if h["state"] in {"failed", "cancelled", "blocked"} and t["state"] not in {
            "succeeded",
            "failed",
            "cancelled",
            "expired",
        }:
            if not h.get("task_id"):
                self.settle_admission(tid)
                task = self.store.task(tid)
                self.store.transition(
                    tid,
                    expected_revision=task["revision"],
                    state="cancelled" if task["state"] == "cancel_requested" else "failed",
                    reason=h["reason"],
                    proof=dict(kind="proven_ended", digest=current["attempt"]["digest"]),
                )

    def publish(self, doc):
        ex = doc["execution85"]
        tid = ex["task_id"]
        w = work(self.store, tid)
        h = self.service.qualification_attempts.get(doc["id"])["observation"]
        if w["result"]:
            return w["result"]
        if (
            not h.get("end")
            or not h.get("removed")
            or h.get("first_error")
            or h.get("cleanup_errors")
            or h.get("verdict") != "PASS_SOLUTION_TESTS"
        ):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        positives = [o for o in h["outcomes"] if o["status"] == "PASS"]
        if len(positives) != 1:
            raise PersonalError(ErrorCode.RESULT_INVALID)
        value = positives[0]["value"]
        raw = canonical(value)
        if len(raw) > 65536:
            raise PersonalError(ErrorCode.RESULT_INVALID)
        ref = self.store.upload(
            io.BytesIO(raw),
            sha256=hashlib.sha256(raw).hexdigest(),
            size=len(raw),
            media_type="application/json",
            scope="task_output",
            task_id=tid,
        )
        result = dict(
            status="succeeded",
            value=value,
            artifact=ref,
            validation="independent_owner_fixed_output_schema_and_actual_file_sha256; guest_executable_validator_supplemental",
            solution_ref=doc["solution_ref"],
            attempt_id=ex["attempt_id"],
        )
        with self.store.transaction() as c:
            c.execute(
                "UPDATE task08_work SET result=?,arguments=? WHERE task_id=?",
                (encode(result), encode(w["plan"]["solution85"]["arguments"]), tid),
            )
        return result

    def _admission(self, c, tid):
        rows = c.execute(
            "SELECT * FROM operations WHERE operation='admit' AND task_id=? AND status='accepted'", (tid,)
        ).fetchall()
        grants = c.execute("SELECT body FROM grants WHERE task_id=?", (tid,)).fetchall()
        t = self.store._task(c, tid)
        if (
            len(rows) != 1
            or len(grants) != 1
            or not rows[0]["snapshot"]
            or decode(rows[0]["snapshot"]) != t["accepted_snapshot"]
        ):
            raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
        g = decode(grants[0][0])
        r = rows[0]
        snap = t["accepted_snapshot"]
        if (
            r["digest"] != digest(snap)
            or g["caller_id"] != r["caller"]
            or g["root_task_id"] != tid
            or g["owner_id"] != self.store.owner_id
            or g["installation_id"] != self.store.installation_id
            or g["issuer_id"] != self.store.owner_id
            or g["context"] != snap["context"]
            or g["input_refs"] != snap["scope"]["input_refs"]
            or g["effects"] != snap["scope"]["effects"]
            or g["output_namespace"] != "task:" + tid
            or g["parent_authorization_ref"] != snap["authorization_template_ref"]
        ):
            raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
        parent_ref = g["parent_authorization_ref"]
        index = g["authorization_export_index"]
        if parent_ref is None:
            if r["caller"] != self.store.owner_id or index is not None:
                raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
        else:
            # Historical identity is needed even after expiry/revocation for END and
            # settlement. Current execution permission remains in _start_guards.
            parent = self.store._authorization(c, parent_ref, current=False)
            if (
                parent["binding"] != dict(kind="connection", connection_id=r["caller"])
                or parent["owner_id"] != self.store.owner_id
                or parent["installation_id"] != self.store.installation_id
                or type(index) is not int
                or not 0 <= index < len(parent["exports"])
            ):
                raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
            export = parent["exports"][index]
            if (
                export["context"] != snap["context"]
                or export["effects"] != g["effects"]
                or parent["input_scope"] != dict(kind="selected", input_refs=[])
                or g["input_refs"]
                or any(snap["budget_limits"][k] > parent["budget_limits"][k] for k in snap["budget_limits"])
            ):
                raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
        return r

    def _execution_identity(self, c, ex, request=None, *, task_id=None):
        """Validate the saved execution against the one admitted worker plan."""
        if task_id is not None and ex["task_id"] != task_id:
            raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
        row = self._admission(c, ex["task_id"])
        w = work(self.store, ex["task_id"], c)
        if not w or w["plan"]["route"] != "solution":
            raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
        p = w["plan"]
        b = p["solution85"]
        expected = dict(
            task_id=ex["task_id"],
            request_id=p["request_id85"],
            attempt_id=p["attempt_id85"],
            case_id=p["case_id85"],
            solution_ref=b["solution_ref"],
            suite_ref=ex["suite_ref"],
            arguments=b["arguments"],
            expected_output=b["expected_output"],
            binding_digest=b["digest"],
        )
        reqrow = c.execute("SELECT body FROM solution12_requests WHERE id=?", (ex["request_id"],)).fetchone()
        req = decode(reqrow[0]) if reqrow else None
        if (
            ex != expected
            or p["snapshot"] != decode(row["snapshot"])
            or req is None
            or req["solution_ref"] != ex["solution_ref"]
            or req["suite_ref"] != ex["suite_ref"]
            or request is not None
            and req != request
        ):
            raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
        return row

    def settle_admission(self, tid):
        from .restore15 import require_new

        require_new(self.store.home, "task", tid)
        with self.store.transaction() as c:
            r = self._admission(c, tid)
        self.store.settle_action(tid, r["key"], tokens=0, active_ms=0)
        self.store.settle_intent(
            r["caller"], "admit", r["key"], r["digest"], commit_id=r["commit_id"], revision=r["revision"]
        )

    def reconcile(self, tid):
        from .restore15 import archived

        if archived(self.store.home, "task", tid):
            return self.service.engine.view(tid)
        # Existing immutable attempt only. This path never creates/restarts a payload.
        with self.store.transaction() as c:
            r = c.execute("SELECT body FROM solution12_executions WHERE task_id=?", (tid,)).fetchone()
        if r is None:
            return self.service.engine.view(tid)
        ex = decode(r[0])
        q = self.service.qualification_attempts
        if not hasattr(q, "environment"):
            raise BackendError("owned_solution_environment_unprepared", unknown=True)
        with self.store.transaction() as c:
            self._execution_identity(c, ex, task_id=tid)
        saved = q.get(ex["attempt_id"])
        h = saved["observation"]
        if h["state"] in {"completed", "failed", "cancelled", "blocked"}:
            q._admission_settle(saved["attempt"])
        if h["state"] not in {"completed", "failed", "cancelled", "blocked"}:
            q.reconcile(ex["attempt_id"], dict(operation_id=new_id(), expected_revision=h["revision"]))
            h = q.get(ex["attempt_id"])["observation"]
            if h.get("end") and not h.get("removed"):
                q.finalize(
                    ex["attempt_id"],
                    dict(operation_id=new_id(), expected_revision=q.get(ex["attempt_id"])["observation"]["revision"]),
                )
        return self.service.engine.view(tid)

    def cancel(self, tid, expected_revision):
        with self.service.lock:
            return self._cancel(tid, expected_revision)

    def _cancel(self, tid, expected_revision):
        from .restore15 import require_new

        require_new(self.store.home, "task", tid)
        with self.store.transaction() as c:
            self._admission(c, tid)
            r = c.execute("SELECT body FROM solution12_executions WHERE task_id=?", (tid,)).fetchone()
            if r:
                self._execution_identity(c, decode(r[0]), task_id=tid)
        t = self.store.request_cancel(tid, expected_revision=expected_revision)
        if r:
            ex = decode(r[0])
            q = self.service.qualification_attempts
            try:
                h = q.get(ex["attempt_id"])["observation"]
            except PersonalError as e:
                if e.code != ErrorCode.MISSING_ENTITY:
                    raise
                h = None
            if h:
                q.cancel(ex["attempt_id"], dict(operation_id=new_id(), expected_revision=h["revision"]))
            else:
                self._cancel_never_attempted(tid)
        else:
            self._cancel_never_attempted(tid)
        return self.service.engine.view(tid)

    def no_attempt_proof(self, tid, connection):
        # CREATE/GO paths persist their immutable attempt before any physical effect.
        # An admission marker is the only permitted ledger row at this boundary.
        c = connection
        w = work(self.store, tid, c)
        t = self.store._task(c, tid)
        if not w or w["plan"]["route"] != "solution" or w["plan"]["snapshot"] != t["accepted_snapshot"]:
            raise BackendError("solution_no_start_unproven", unknown=True)
        p = w["plan"]
        aid = p["attempt_id85"]
        if (
            c.execute(
                "SELECT 1 FROM solution12_attempts WHERE id=?OR json_extract(body,'$.execution85.task_id')=?OR request_id=?",
                (aid, tid, p["request_id85"]),
            ).fetchone()
            or c.execute("SELECT 1 FROM dispatches WHERE task_id=?", (tid,)).fetchone() is not None
            or c.execute("SELECT 1 FROM task08_actions WHERE task_id=?", (tid,)).fetchone()
        ):
            raise BackendError("solution_no_start_unproven", unknown=True)
        admission = self._admission(c, tid)
        if any(
            r["action_key"] != admission["key"]
            for r in c.execute("SELECT action_key FROM action_ledger WHERE task_id=?", (tid,))
        ):
            raise BackendError("solution_no_start_unproven", unknown=True)
        from spl.daemon.scoped_campaign11 import reader

        with reader(self.service.host.root / "host.sqlite3") as hc:
            if (
                hc.execute(
                    "SELECT 1 FROM allocations WHERE key=?OR json_extract(consumer,'$.task_id')=?",
                    ("sandbox12:" + aid, tid),
                ).fetchone()
                or hc.execute(
                    "SELECT 1 FROM completion_intents11 WHERE operation_id=?AND kind='solution85_container'", (aid,)
                ).fetchone()
            ):
                raise BackendError("solution_no_start_unproven", unknown=True)
        return dict(
            kind="solution85_no_attempt_v1",
            task_id=tid,
            snapshot_digest=digest(t["accepted_snapshot"]),
            attempt_id=aid,
            request_id=p["request_id85"],
            admission_key=admission["key"],
        )

    def _cancel_never_attempted(self, tid):
        with self.store.transaction() as c:
            never = self.no_attempt_proof(tid, c)
            holds = c.execute("SELECT id,evidence_digest FROM holds WHERE task_id=?AND resolved=0", (tid,)).fetchall()
            events = [
                decode(r[0])
                for r in c.execute(
                    "SELECT body FROM task_events WHERE task_id=?AND kind='solution85_controller_failure'", (tid,)
                )
            ]
            # Only the exact controller hold that recorded this proof is ours to resolve.
            if any(
                not any(e.get("no_attempt") == never and digest(e) == h["evidence_digest"] for e in events)
                for h in holds
            ):
                raise BackendError("solution_hold_outcome_unknown", unknown=True)
        self.settle_admission(tid)
        proof = dict(kind="authoritative_reconciliation", digest=digest(never))
        for h in holds:
            self.store.resolve_hold(h["id"], proof=proof)
        t = self.store.task(tid)
        if t["state"] == "needs_review":
            self.store.reconcile_task(tid, expected_revision=t["revision"], state="cancelled", proof=proof)
        else:
            self.store.transition(
                tid,
                expected_revision=t["revision"],
                state="cancelled",
                reason="solution85_never_started_cancelled",
                proof=dict(kind="proven_ended", digest=digest(never)),
            )
