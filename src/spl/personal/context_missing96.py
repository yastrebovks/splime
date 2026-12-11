"""Trusted END-only resolution of a standalone accepted registration gap.

This is a local control consumer, not an HTTP proof-import or replay API. The
legacy descriptor is only an eligibility precondition. Current canonical Host
END, a permanent registration barrier and a final Personal CAS are all required.
"""

from importlib.resources import files
from copy import deepcopy
from .database import decode, encode
from .errors import ErrorCode, PersonalError
from .validation import canonical, digest, validate, integer
from .context_policy import closed
from .context_registration96 import BARRIER, REGISTRATION, BOUND, PROTOCOL


def require(ok, code=ErrorCode.PROCESS_UNCERTAIN):
    if not ok:
        raise PersonalError(code)


class MissingContextReconciliation96:
    def __init__(self, context):
        self.context, self.store, self.host = context, context.store, context.host

    def _rows(self, c, table, where="", args=()):
        # Table/column expressions below are internal constants, never caller SQL.
        projection = self.descriptor["json_column_projection"]
        rows = []
        for row in c.execute("SELECT * FROM " + table + (" WHERE " + where if where else ""), args):
            value = dict(row)
            for key in projection.get(table, []):
                if value.get(key) is not None:
                    value[key] = decode(value[key])
            rows.append(value)
        return sorted(rows, key=canonical)

    def _one(self, c, table, where="", args=()):
        rows = self._rows(c, table, where, args)
        require(len(rows) == 1, ErrorCode.PIN_MISSING)
        return rows[0]

    def _checkpoint(self, c, request, campaign, posts):
        op, tid = request["operation_id"], request["task_id"]
        task = self._one(c, "tasks", "id=?", (tid,))
        self.store._cas(self.store._task_row(c, tid), request["expected_revision"])
        require(task["state"] == "needs_review" and task["reason"] == "accepted_context_job_missing_after_restart")
        command = self._one(c, "context09_commands", "id=? AND kind='context_budget'", (op,))
        intents = [
            r
            for r in self._rows(c, "context09_plans")
            if r["body"].get("kind") == "context_budget_intent" and r["body"].get("operation_id") == op
        ]
        require(len(intents) == 1, ErrorCode.PIN_MISSING)
        intent = intents[0]
        require(
            digest(intent["body"]) == intent["digest"]
            and command["digest"] == digest(dict(kind="context_budget", body=intent["body"]["command_body"]))
            and command["result"]
            == dict(
                task_id=tid, action_key=request["action_key"], request_digest=digest(intent["body"]["command_body"])
            ),
            ErrorCode.SCOPE_DENIED,
        )
        related = {
            t: len(self._rows(c, t, "task_id=?", (tid,)))
            for t in ("dispatches", "attempts", "task08_work", "task08_actions")
        }
        related["context09_jobs_for_op"] = len(self._rows(c, "context09_jobs", "id=?", (op,)))
        related["context_children"] = c.execute(
            "SELECT count(*) FROM context09_commands WHERE kind='context_child' AND json_extract(result,'$.task_id')=?",
            (tid,),
        ).fetchone()[0]
        counts = {
            t: c.execute("SELECT count(*) FROM " + t).fetchone()[0]
            for t in ("runtime07_operations", "runtime07_events", "runtime11_slots", "model_download_operations")
        }
        require(not any(related.values()))
        require(not c.execute("SELECT 1 FROM runtime07_operations WHERE id=?", (op,)).fetchone())
        require(
            not c.execute(
                "SELECT 1 FROM context09_plans WHERE json_extract(body,'$.kind')=? AND json_extract(body,'$.operation_id')=?",
                (BOUND, op),
            ).fetchone()
        )
        holds = self._rows(c, "holds", "task_id=?", (tid,))
        require(
            len(holds) == 1
            and holds[0]["id"] == request["hold_id"]
            and holds[0]["resolved"] == 0
            and holds[0]["resolution_digest"] is None
            and holds[0]["evidence_digest"] == digest(dict(operation_id=op, reason=task["reason"], result=None)),
            ErrorCode.HOLD_ACTIVE,
        )
        actions = self._rows(c, "action_ledger", "task_id=?", (tid,))
        selected = [a for a in actions if a["action_key"] == request["action_key"]]
        require(
            len(actions) == 2
            and len(selected) == 1
            and selected[0]["state"] == "unknown"
            and selected[0]["actual_tokens"] is None
            and selected[0]["actual_ms"] is None
        )
        require(self.store._ledger_projection(c, tid, deepcopy(task["budget"])) == task["budget"])
        identity = self._one(c, "identity")
        require(
            (identity["installation"], identity["project"], identity["owner"])
            == (self.store.installation_id, self.store.project_id, self.store.owner_id),
            ErrorCode.IDENTITY_MISMATCH,
        )
        personal = dict(
            identity=identity,
            task=task,
            task_events=self._rows(c, "task_events", "task_id=?", (tid,)),
            actions=actions,
            holds=holds,
            context_budget_command=command,
            context_budget_intent=intent,
            accepted_context=self._one(c, "contexts", "digest=?", (task["context_digest"],)),
            accepted_context_plan=self._one(
                c, "context09_plans", "digest=?", (task["snapshot"]["context"]["context_plan_digest"],)
            ),
            admission_operations=self._rows(c, "operations", "operation='admit' AND key=?", (op,)),
            pending_intents=self._rows(c, "pending_intents", "operation='admit' AND key=?", (op,)),
            operation_events=self._rows(c, "operation_events", "operation='admit' AND key=?", (op,)),
            admission_outbox=self._rows(c, "outbox", "task_id=?", (tid,)),
            grants=self._rows(c, "grants", "task_id=?", (tid,)),
        )
        accepted = personal["admission_operations"]
        command_body = intent["body"]["command_body"]
        context = personal["accepted_context"]
        plan = personal["accepted_context_plan"]
        original = canonical(dict(context_job=command_body["request"])).decode()
        require(
            len(accepted) == 1
            and accepted[0]["status"] == "accepted"
            and accepted[0]["caller"] == self.store.owner_id
            and accepted[0]["task_id"] == tid
            and task["snapshot"] == intent["body"]["snapshot"] == accepted[0]["snapshot"]
            and accepted[0]["digest"] == digest(task["snapshot"])
            and task["original_request"] == task["snapshot"]["payload"]["text"] == original
            and task["context_digest"] == context["digest"] == digest(context["body"])
            and context["body"] == task["snapshot"]["context"]
            and plan["digest"] == plan["body"]["digest"] == context["body"]["context_plan_digest"]
            and plan["digest"] == digest({k: v for k, v in plan["body"].items() if k != "digest"})
            and selected[0]["tokens"] == command_body["tokens"]
            and selected[0]["active_ms"] == command_body["active_ms"],
            ErrorCode.PIN_MISSING,
        )
        require(len(personal["grants"]) == 1 and not personal["pending_intents"], ErrorCode.PIN_MISSING)
        grant = personal["grants"][0]
        require(
            grant["id"] == grant["body"]["id"]
            and grant["body"]["root_task_id"] == tid
            and grant["body"]["context"] == context["body"]
            and grant["body"]["installation_id"] == self.store.installation_id
            and grant["body"]["owner_id"] == grant["body"]["caller_id"] == self.store.owner_id,
            ErrorCode.SCOPE_DENIED,
        )
        events = personal["task_events"]
        require(
            sorted(e["seq"] for e in events) == list(range(1, task["seq"] + 1))
            and task["revision"] == task["seq"]
            and any(
                e["kind"] == "context_job_settled"
                and e["body"].get("operation_id") == op
                and e["body"].get("reason") == task["reason"]
                and e["body"].get("result_digest") == digest(None)
                for e in events
            ),
            ErrorCode.PIN_MISSING,
        )
        return dict(
            schema=self.descriptor["schema"],
            purpose="compatibility_precondition_NOT_END_capability_NOT_replay_permission",
            scope=dict(
                home=str(self.store.home),
                root=str(self.host.root),
                authority_id=self.host.authority_id,
                installation_id=self.store.installation_id,
                project_id=self.store.project_id,
                owner_id=self.store.owner_id,
                **{k: request[k] for k in ("operation_id", "task_id", "action_key", "hold_id", "campaign_id")},
            ),
            personal=personal,
            host=campaign,
            absence_checkpoint=dict(
                personal_global_counts=counts, original_task_counts=related, campaign_POST_intents=posts
            ),
        )

    def _eligibility(self, c, request, campaign, posts):
        self.descriptor = decode(files("spl.personal").joinpath("context-missing95-checkpoint.json").read_text())
        expected = self.descriptor["logical_checkpoint"]
        require(digest(expected) == self.descriptor["semantic_digest"], ErrorCode.PIN_MISSING)
        checkpoint = self._checkpoint(c, request, campaign, posts)
        op = request["operation_id"]
        registrations = [
            r
            for r in self._rows(c, "context09_plans")
            if r["body"].get("kind") == REGISTRATION and r["body"].get("operation_id") == op
        ]
        if registrations:
            # Prospective protocol: immutable marker + immutable BOUND absence,
            # same accepted standalone budget. Helpers are deliberately excluded.
            require(len(registrations) == 1)
            marker = registrations[0]
            p = checkpoint["personal"]
            receipt = p["context_budget_command"]
            body = marker["body"]
            authority = body.get("authority", {})
            require(
                digest(body) == marker["digest"]
                and body.get("protocol") == PROTOCOL
                and all(
                    body.get(k) == checkpoint["scope"][k]
                    for k in (
                        "operation_id",
                        "task_id",
                        "action_key",
                        "home",
                        "installation_id",
                        "project_id",
                        "owner_id",
                    )
                )
                and authority
                == dict(
                    root=str(self.host.root),
                    authority_id=self.host.authority_id,
                    epoch=campaign["campaign_events"][-1]["body"]["epoch"],
                )
                and body.get("command_digest") == receipt["digest"],
                ErrorCode.SCOPE_DENIED,
            )
            # Only the explicitly enrolled standalone preparation/query/sequence
            # keys of this finite operator. Helpers retain their typed consumers.
            command = p["context_budget_intent"]["body"]["command_body"]
            source = campaign["campaign"]["body"]["source"]
            request_kind = command["request"].get("kind")
            selftest = (
                request_kind == "stage16_cached_model_selftest96"
                and op in campaign["campaign"]["body"]["allowed_self_tests"]
            )
            corpus = (
                request_kind == "xerj_prepare"
                and source.get("case_keys", {}).get("xerj_prepare") == op
                and command["request"].get("request", {}).get("operation_id") == op
            )
            query = request_kind == "xerj_query" and op in [
                source.get("case_keys", {}).get(k) for k in ("xerj_partial", "xerj_all")
            ]
            sequence = request_kind == "bounded_model_sequence" and source.get("case_keys", {}).get("sequence") == op
            arm = False
            if request_kind == "bounded_context_arm":
                from .context_arm import matches
                from .model_catalog import ModelError

                # Exact new protocol, both original keys and immutable request;
                # no legacy key/scope is reinterpreted as a 512-arm authority.
                try:
                    matches(campaign["campaign"]["body"], op, command["request"]["request"])
                    arm = command.get("plan_digest") == command["request"]["request"]["plan_digest"]
                except (ModelError, KeyError, TypeError, ValueError):
                    arm = False
            require(selftest or corpus or query or sequence or arm, ErrorCode.SCOPE_DENIED)
            # Other jobs may have ended earlier in this same serial scope.
            # Every retained runtime row must now have a typed terminal END;
            # this consumer never settles another operation or its costs.
            require(
                not c.execute(
                    "SELECT 1 FROM runtime07_operations WHERE state NOT IN('completed','failed','cancelled','unavailable','paused')"
                ).fetchone()
            )
            require(
                not c.execute(
                    "SELECT 1 FROM model_download_operations WHERE state NOT IN('completed','failed','cancelled')"
                ).fetchone()
            )
            require(not any(p["operation_id"] == op for p in posts))
            checkpoint["personal"]["registration_marker"] = marker
            checkpoint["personal"]["other_runtime_rows"] = self._rows(c, "runtime07_operations")
            checkpoint["personal"]["runtime_slots"] = self._rows(c, "runtime11_slots")
            checkpoint["personal"]["download_rows"] = self._rows(c, "model_download_operations")
            return checkpoint, dict(protocol=PROTOCOL, marker_digest=marker["digest"])
        # Exact known legacy checkpoint only. No blanket old-row exemption.
        for key in ("blocked_runtime_plan", "blocked_download_plan"):
            table = "runtime07_plans" if key == "blocked_runtime_plan" else "model_download_plans"
            checkpoint["personal"][key] = self._one(c, table, "id=?", (expected["personal"][key]["id"],))
        normalized = deepcopy(checkpoint)
        for projection in self.descriptor["projection_paths"]:
            parts = projection["path"].lstrip("/").split("/")
            target = normalized
            for key in parts[:-1]:
                target = target[key]
            token = projection["token"]
            require(
                target[parts[-1]] == (str(self.store.home) if token == "$HOME" else str(self.host.root)),
                ErrorCode.SCOPE_DENIED,
            )
            target[parts[-1]] = token
        require(
            normalized == expected and digest(normalized) == self.descriptor["semantic_digest"], ErrorCode.PIN_MISSING
        )
        return checkpoint, dict(
            protocol="legacy95-exact-checkpoint",
            semantic_digest=self.descriptor["semantic_digest"],
            source_ordering_contract=self.descriptor["source_ordering_contract"],
        )

    def reconcile(self, request):
        closed(
            request,
            {"operation_id", "task_id", "action_key", "hold_id", "campaign_id", "command_id", "expected_revision"},
        )
        for key in ("operation_id", "task_id", "action_key", "hold_id", "campaign_id", "command_id"):
            validate("personal_id", request[key])
        integer(request["expected_revision"], minimum=1)
        from .restore15 import require_new

        require_new(self.store.home, "context", request["operation_id"])
        require_new(self.store.home, "task", request["task_id"])
        command = request["command_id"]
        kind = "context_missing_end96"
        with self.store.transaction() as c:
            old = self.context.policies._command(c, command, kind, request)
            if old:
                return old
        # Never acquire Host while holding a Personal writer.
        from spl.daemon.host_context_missing96 import campaign_state

        with self.host.transaction() as h:
            campaign = campaign_state(self.host, h, request["campaign_id"], str(self.store.home))
            posts = [
                dict(r)
                for r in h.execute(
                    "SELECT * FROM completion_intents11 WHERE trial_id=? ORDER BY operation_id,kind,ordinal",
                    (request["campaign_id"],),
                )
            ]
        with self.store.transaction() as c:
            old = self.context.policies._command(c, command, kind, request)
            if old:
                return old
            checkpoint, compatibility = self._eligibility(c, request, campaign, posts)
            binding = dict(
                schema_version=1,
                kind=kind,
                **checkpoint["scope"],
                expected_revision=request["expected_revision"],
                command_id=command,
                campaign_digest=digest(campaign["campaign"]["body"]),
                campaign_events_digest=digest(campaign["campaign_events"]),
                campaign_epoch=campaign["campaign_events"][-1]["body"]["epoch"],
                campaign_POST_digest=digest(posts),
                checkpoint_digest=digest(checkpoint),
                compatibility=compatibility,
            )
            barrier = dict(kind=BARRIER, operation_id=request["operation_id"], request=request, binding=binding)
            existing = [
                decode(r[0])
                for r in c.execute(
                    "SELECT body FROM context09_plans WHERE json_extract(body,'$.kind')=? AND json_extract(body,'$.operation_id')=?",
                    (BARRIER, request["operation_id"]),
                )
            ]
            if existing:
                require(existing == [barrier], ErrorCode.RECEIPT_PENDING)
            else:
                c.execute("INSERT INTO context09_plans VALUES(?,?)", (digest(barrier), encode(barrier)))
        self.store._hit("context96_barrier_committed")
        fenced_binding = dict(binding, barrier_digest=digest(barrier))
        with self.host.missing_context_end_fence96(fenced_binding, command) as prove:
            with self.store.transaction() as c:
                old = self.context.policies._command(c, command, kind, request)
                if old:
                    return old
                current, current_compatibility = self._eligibility(c, request, campaign, posts)
                require(
                    digest(current) == binding["checkpoint_digest"] and current_compatibility == compatibility,
                    ErrorCode.REVISION_CONFLICT,
                )
                row = c.execute(
                    "SELECT body FROM context09_plans WHERE digest=?", (fenced_binding["barrier_digest"],)
                ).fetchone()
                require(row is not None and decode(row[0]) == barrier, ErrorCode.PIN_MISSING)
                proof = prove()
                self.store._hit("context96_host_proof_committed")
                task = self.store._task_row(c, request["task_id"])
                cancelled = any(e["kind"] == "cancel_intent" for e in current["personal"]["task_events"])
                state = "cancelled" if cancelled else "failed"
                proof_digest = digest(proof)
                changed = c.execute(
                    "UPDATE holds SET resolved=1,resolution_digest=? WHERE id=? AND task_id=? AND resolved=0",
                    (proof_digest, request["hold_id"], request["task_id"]),
                )
                require(changed.rowcount == 1, ErrorCode.HOLD_ACTIVE)
                c.execute("DELETE FROM artifact_roots WHERE kind='hold' AND root_id=?", (request["hold_id"],))
                # Do not touch the original ledger or budget: NULL/unknown and
                # the conservative original ceilings are immutable history.
                self.store._change(
                    c,
                    task,
                    "context_missing_end_reconciled96",
                    dict(
                        operation_id=request["operation_id"],
                        proof_digest=proof_digest,
                        checkpoint_digest=binding["checkpoint_digest"],
                        original_cost="unknown_ceiling_and_NULL_preserved",
                        task_success=False,
                        replay_permitted=False,
                    ),
                    state=state,
                    phase="complete",
                    reason="context_missing_job_end_reconciled96",
                )
                result = dict(
                    schema_version=1,
                    operation_id=request["operation_id"],
                    task_id=request["task_id"],
                    hold_id=request["hold_id"],
                    state=state,
                    resource_end_proven=True,
                    task_success=False,
                    replay_permitted=False,
                    unknown_cost_preserved=True,
                    host_proof=proof,
                )
                self.context.policies._receipt(c, command, kind, request, result)
        self.store._hit("context96_personal_committed")
        return result
