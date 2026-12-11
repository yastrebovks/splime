"""Addressed end-only recovery paid by the existing preparation Task.

No create/start/arm capability. The expired child keeps its original budget and
first cause. Its live parent may pay one bounded control operation to prove
NO_GO and retire that exact child; this never creates another preparation.
"""

import json
import time
import math
from .sandbox_adapter12 import BackendError, DockerSandboxAdapter
from .validation import new_id, digest


def require(ok, code):
    if not ok:
        raise BackendError(code, unknown=True)


class ParentRecovery:
    def __init__(self, q, session):
        from .qualification_actual81 import EndOnlyController

        require(isinstance(q, EndOnlyController), "parent_recovery_end_only_handle")
        d = session.driver
        require(d is not None, "parent_recovery_session_missing")
        record = q.get(q.entity81)
        require(
            record["observation"]["state"] not in {"failed", "completed", "cancelled", "blocked"}
            and not record["observation"]["removed"],
            "parent_recovery_child_terminal",
        )
        self.q, self.d = q, d
        doc = record["attempt"]
        self.entity = doc["id"]
        b = doc["runtime"]["infrastructure"]
        r = d.backend.rights
        require(
            d.host.authority_id == q.service.host.authority_id
            and d.host.epoch == q.service.host.epoch
            and d.host.root == q.service.host.root,
            "parent_recovery_authority",
        )
        require(
            d.plan["generation"] == b["generation"]
            and d.binding["keys"] == b["keys"]
            and d.binding["allocations"] == b["allocations"]
            and d.identity["plan_digest"] == doc["runtime"]["profile"]["preparation_digest"],
            "parent_recovery_binding",
        )
        own_payer = r.store.home == q.store.home
        if not own_payer and doc["runtime"].get("evidence_kind") == "ACTUAL_SOLUTION_RUNTIME85":
            # Explicit two-owner solution85 envelope, exact server enrolment and
            # same physical parent. An unrelated home cannot borrow this payer.
            from spl.daemon.solution_scope85 import active, _current

            with d.host.transaction() as c:
                grant, event = active(c)
                require(grant is not None, "parent_recovery_solution_grant_missing")
                _current(d.host, grant, event)
                homes = grant["homes"]
                parent = homes.get(str(r.store.home))
                child = homes.get(str(q.store.home))
                require(
                    parent is not None
                    and child is not None
                    and parent["installation_id"] == r.store.installation_id
                    and child["installation_id"] == q.store.installation_id
                    and child["owner_id"] == q.store.owner_id,
                    "parent_recovery_solution_owner",
                )
                events = [
                    json.loads(x[0])
                    for x in c.execute(
                        "SELECT body FROM preparation_events WHERE allocation=?", (b["keys"]["process"],)
                    )
                ]
                require(
                    any(
                        x.get("step") == "solution85_enrolment"
                        and x.get("state") == "observed"
                        and digest(x.get("receipt")) == doc["runtime"]["enrolment_digest"]
                        for x in events
                    ),
                    "parent_recovery_solution_enrolment",
                )
            own_payer = True
        require(own_payer and r.task_id != q.get(self.entity)["observation"]["task_id"], "parent_recovery_payer")
        r.check(d.plan, cleanup=True)
        task = r.store.task(r.task_id)
        require(
            task["state"] not in {"cancelled", "failed", "succeeded", "expired"}
            and task["budget"]["max_actions"] == 32
            and task["budget"]["max_active_ms"] == 1920000,
            "parent_recovery_Task",
        )
        h = q.get(self.entity)["observation"]
        prior = h.get("parent_recovery81")
        if prior:
            closed = h.get("parent_recovery_closed81") or {}
            require(
                closed.get("action_id") == prior["action_id"] and closed.get("HTTP_handles_closed") is True,
                "parent_recovery_existing_intent_requires_reconcile",
            )
            with r.store.transaction() as c:
                old = c.execute(
                    "SELECT * FROM action_ledger WHERE task_id=?AND action_key=?",
                    (prior["task_id"], prior["action_id"]),
                ).fetchone()
            require(old is not None and old["state"] == "charged", "parent_recovery_previous_charge_unknown")
        self.started = time.monotonic()
        self.deadline = self.started + 60
        self.key = new_id()
        self.proof = None
        self.closed = False
        # The canonical reservation and immutable payer mapping precede HTTP.
        q._event(
            self.entity,
            "parent_end_recovery_intent",
            parent_recovery81=dict(
                action_id=self.key,
                task_id=r.task_id,
                attempt_digest=doc["digest"],
                plan_digest=d.identity["plan_digest"],
                cap_ms=60000,
                deadline_mono=self.deadline,
            ),
        )
        r.reserve(self.key, 60000)
        q._parent_recovery81 = self

    def check(self, doc):
        require(
            doc["id"] == self.entity and time.monotonic() < self.deadline and not self.closed,
            "parent_recovery_finite_or_foreign",
        )
        self.d.backend.rights.check(self.d.plan, cleanup=True)
        r = self.d.backend.rights
        with r.store.transaction() as c:
            row = c.execute(
                "SELECT * FROM action_ledger WHERE task_id=?AND action_key=?", (r.task_id, self.key)
            ).fetchone()
            require(row is not None and row["state"] == "reserved", "parent_recovery_not_funded")
        return r.task_id

    def no_go(self):
        q = self.q
        doc = q.get(self.entity)["attempt"]
        self.check(doc)
        a = q.runtime.adapter
        cid = q.get(self.entity)["observation"]["container_id"]
        binding = a.binding(doc)
        q._reopen_io(self.entity)
        before = a.watchdog.call("status", binding, cid)
        q._event(self.entity, "parent_end_status", parent_status81=before)
        require(
            before.get("start_count") == 0 and before.get("go_returned") is False and not before.get("first_go_error"),
            "parent_recovery_not_NO_GO",
        )
        retired = a.watchdog.call("retire", binding, cid)
        gc = q.runtime.enrolment["guest"]["config"]
        identity = dict(
            config_digest=digest(gc),
            source_sha256=gc["source_sha256"],
            daemon_id=gc["daemon_id"],
            boot_id=gc["boot_id"],
            cgroup_identity=gc["cgroup_identity"],
        )
        require(
            retired.get("watchdog_identity") == identity
            and retired.get("start_count") == 0
            and retired.get("launch_closed") is True
            and retired.get("go_returned") is False
            and not retired.get("first_go_error"),
            "parent_recovery_launch_not_closed",
        )
        counts = retired.get("current_counters", {})
        require(
            "populated 0" in (counts.get("cgroup.events") or "") and counts.get("pids.current") == "0",
            "parent_recovery_cgroup_not_empty",
        )
        view = DockerSandboxAdapter.inspect(a, doc, cid, policy=False, require_stopped=True)
        require(view["status"] == "created" and view["end"] is not None, "parent_recovery_created_unproven")
        self.proof = dict(
            kind="root_watchdog_closed_NO_GO81",
            attempt_digest=doc["digest"],
            container_id=cid,
            watchdog=retired,
            engine=view,
        )
        q._event(self.entity, "parent_NO_GO_proven", parent_NO_GO81=self.proof)
        from .sandbox_lease12 import created_stopped

        created_stopped(q.service.host, doc, view)
        q._cleanup(doc, cid)
        result = q.get(self.entity)
        terminal = q.store.task(result["observation"]["task_id"])["state"]
        require(
            terminal in {"failed", "cancelled"}
            and result["observation"]["state"] == terminal
            and result["observation"]["removed"] is True,
            "parent_recovery_cleanup_incomplete",
        )
        return result

    def settle(self, doc, terminal):
        self.check(doc)
        q = self.q
        h = q.get(self.entity)["observation"]
        receipt = h.get("cleanup_receipt") or {}
        if (
            self.proof is None
            and receipt.get("removed") is False
            and receipt.get("deferred_to_parent") == doc["runtime"]["infrastructure"]
        ):
            self._committed_engine_end(doc)
            h = q.get(self.entity)["observation"]
            receipt = h.get("cleanup_receipt") or {}
        created = (
            self.proof is not None
            and self.proof.get("kind") == "root_watchdog_closed_NO_GO81"
            and receipt.get("removed") is True
            and (receipt.get("end") or {}).get("state", {}).get("Status") == "created"
        )
        engine = (
            self.proof is not None
            and self.proof.get("kind") in {"canonical_root_descriptor_end81", "canonical_committed_runtime_end81"}
            and receipt.get("removed") is False
            and receipt.get("deferred_to_parent") == doc["runtime"]["infrastructure"]
            and receipt.get("end") == self.proof["end"]
        )
        require(created or engine, "parent_recovery_settlement_without_end")
        q._admission_settle(doc)
        tid = h["task_id"]
        keys = [doc["batch_action"], *h["cleanup_action_ids"]]
        # Preserve the original unknown charge at every reserved cap. No refund,
        # new child funds, elapsed reset or rewriting of a charged row.
        with q.store.transaction() as c:
            rows = {r["action_key"]: dict(r) for r in c.execute("SELECT * FROM action_ledger WHERE task_id=?", (tid,))}
        require(len(keys) == 3 and all(k in rows for k in keys), "parent_recovery_child_funding")
        for key, cap in zip(keys, [120000, 30000, 30000]):
            if rows[key]["state"] != "charged":
                q.store.settle_action(tid, key, tokens=0, active_ms=cap)
        task = q.store.task(tid)
        if task["state"] not in {"cancelled", "failed", "succeeded", "expired"}:
            terminal = "cancelled" if task["state"] == "cancel_requested" else "failed"
            hook = getattr(q, "_reconcile_terminal85", None)
            if (task["state"] == "needs_review" or task["effect_hold_refs"]) and hook is not None:
                hook(doc, terminal)
            else:
                q.store.transition(
                    tid,
                    expected_revision=task["revision"],
                    state=terminal,
                    reason="fixed_backend81_proven_end_after_unknown",
                    proof=dict(kind="proven_ended", digest=digest(self.proof)),
                )

    def _committed_engine_end(self, doc):
        """Adopt an ALREADY committed physical END; no effect or replacement.

        Successful quiesce may commit complete() before its budget settlement
        raises. The separately read descriptor proof must not overwrite that
        exact original receipt. Only this server-owned, fully bound row is used.
        """
        q = self.q
        key = "sandbox12:" + doc["id"]
        with q.service.host.transaction() as c:
            row = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            saved = c.execute("SELECT body FROM physical_reconciliations WHERE allocation=?", (key,)).fetchone()
        require(
            row is not None
            and row["state"] == "released"
            and row["uncertainty"] is None
            and row["link"] == doc["id"]
            and row["scope"] == "qualification12:" + doc["installation_id"]
            and row["process"] is None
            and row["prep"] is None
            and saved is not None,
            "parent_recovery_committed_end_missing",
        )
        body = json.loads(saved[0])
        receipt = body.get("receipt") or {}
        expected = dict(
            kind="sandbox12_qualified_runtime_end_and_cleanup",
            attempt_id=doc["id"],
            attempt_digest=doc["digest"],
            runtime=doc["runtime"],
            receipt=receipt,
            evidence_kind=doc["runtime"]["evidence_kind"],
        )
        require(
            body == expected
            and set(receipt) == {"removed", "container_id", "end", "deferred_to_parent"}
            and receipt["removed"] is False
            and receipt["deferred_to_parent"] == doc["runtime"]["infrastructure"],
            "parent_recovery_committed_end_binding",
        )
        h = q.get(self.entity)["observation"]
        end = receipt["end"]
        cid = h["container_id"]
        state = dict(Running=False, Pid=0, Dead=False, Status="namespace_ended_engine_quiesced")
        require(
            receipt["container_id"] == cid
            and end.get("kind") == "owned_guest_cgroup_runtime_end81"
            and end.get("container_id") == cid
            and end.get("binding") == q.runtime.adapter.binding(doc)
            and end.get("state") in (state, dict(state, ExitCode=None)),
            "parent_recovery_committed_end_receipt",
        )
        q.runtime.adapter._proof(doc, cid, end.get("guest_authority"), engine_closed=True)
        require(
            h.get("cleanup_receipt") == receipt and h.get("end") == end, "parent_recovery_committed_end_observation"
        )
        self.proof = dict(
            kind="canonical_committed_runtime_end81", end=end, canonical_physical_reconciliation_digest=digest(body)
        )
        return receipt

    def committed_engine_end(self):
        """End-only restart after committed END, with the same old charges."""
        q = self.q
        doc = q.get(self.entity)["attempt"]
        self.check(doc)
        self._committed_engine_end(doc)
        self.settle(doc, "failed")
        q._event(
            self.entity,
            "terminal",
            state=q.store.task(q.get(self.entity)["observation"]["task_id"])["state"],
            reason="canonical_committed_Engine_end_settled_without_effect_replay",
            verdict="FAIL",
        )
        return q.get(self.entity)

    def engine_end(self, root):
        """Accept only the existing canonical fixed root-read command result."""
        q = self.q
        doc = q.get(self.entity)["attempt"]
        self.check(doc)
        d = self.d
        with d.host.transaction() as c:
            events = [
                json.loads(r[0])
                for r in c.execute(
                    "SELECT body FROM preparation_events WHERE allocation=?", (d.binding["keys"]["process"],)
                )
            ]

        def saved(e):
            r = e.get("receipt") or {}
            if (
                e.get("state") != "observed"
                or not e.get("step", "").startswith("command_result:")
                or r.get("step") != "observe_qualification_end81"
                or r.get("primary") is not None
                or r.get("exit_code") != 0
                or r.get("process_waited") is not True
                or r.get("pipes_closed") is not True
            ):
                return False
            try:
                return json.loads(r["output"]["stdout"]["text"]) == root and r["argv"] == d.backend.control_command(
                    d, "observe_qualification_end81"
                )
            except (KeyError, ValueError, TypeError):
                return False

        require(any(saved(e) for e in events), "parent_recovery_root_receipt_not_canonical")
        require(
            root.get("scope") == "READ_ONLY_ROOT_DESCRIPTOR_END81"
            and root.get("config") == q.runtime.enrolment["guest"]["config"],
            "parent_recovery_root_config_changed",
        )
        cid = q.get(self.entity)["observation"]["container_id"]
        proof = q.runtime.adapter._proof(doc, cid, root["end_proof"], engine_closed=True)
        end = dict(
            kind="owned_guest_cgroup_runtime_end81",
            binding=q.runtime.adapter.binding(doc),
            container_id=cid,
            state=dict(Running=False, Pid=0, Dead=False, Status="namespace_ended_engine_quiesced"),
            guest_authority=proof,
        )
        self.proof = dict(kind="canonical_root_descriptor_end81", end=end, canonical_root_receipt_digest=digest(root))
        receipt = dict(removed=False, container_id=cid, end=end, deferred_to_parent=doc["runtime"]["infrastructure"])
        from .sandbox_lease12 import complete

        complete(q.service.host, doc, receipt)
        q._event(
            self.entity,
            "parent_Engine_end_proven",
            end=end,
            cleanup_receipt=receipt,
            removed=False,
            storage_retained_by_parent=True,
            parent_Engine_end81=self.proof,
        )
        self.settle(doc, "failed")
        q._event(
            self.entity,
            "terminal",
            state=q.store.task(q.get(self.entity)["observation"]["task_id"])["state"],
            reason="positive_Engine_namespace_end_parent_storage_retained",
            verdict="FAIL",
        )
        return q.get(self.entity)

    def close(self, *, unknown=False):
        if self.closed:
            return
        primary = None
        try:
            self.q.close()
        except BaseException as e:
            primary = e
            unknown = True
        elapsed = math.ceil((time.monotonic() - self.started) * 1000)
        try:
            self.d.backend.rights.store.settle_action(
                self.d.backend.rights.task_id,
                self.key,
                tokens=0,
                active_ms=60000 if unknown or elapsed > 60000 else elapsed,
            )
        except BaseException as secondary:
            if primary is None:
                raise
            primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (
                "parent_recovery_settlement:" + type(secondary).__name__,
            )
        self.closed = True
        if primary is None:
            self.q._event(
                self.entity,
                "parent_end_recovery_closed",
                parent_recovery_closed81=dict(
                    action_id=self.key,
                    HTTP_handles_closed=True,
                    unknown_effect_retained=unknown,
                    previous_child_unknown_retained=self.proof is None,
                ),
            )
        if primary:
            raise primary
