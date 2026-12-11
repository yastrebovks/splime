"""Trusted late settlement of an unused ZERO ordinary admission marker.

This is not Task no-effect evidence: a Task may have completed helper/inference
work, whose charged/unknown ledger rows are immutable. No generic hold API,
Task replay, reservation, registration or payload is exposed.
"""

from .database import decode, encode
from .errors import ErrorCode, PersonalError
from .validation import digest, validate


def require(ok, code=ErrorCode.PROCESS_UNCERTAIN):
    if not ok:
        raise PersonalError(code)


class TerminalAdmission96:
    def __init__(self, engine):
        self.engine = engine
        self.store = engine.store
        self.host = engine.host

    def _lookup(self, c, request):
        row = c.execute(
            "SELECT *FROM operations WHERE caller=? AND operation='terminal_zero_admission96' AND key=?",
            (self.store.owner_id, request["command_id"]),
        ).fetchone()
        if row is None:
            return None
        body = decode(row["snapshot"])
        result = body["result"]
        require(
            row["status"] == "accepted"
            and row["task_id"] == request["task_id"]
            and row["digest"] == digest(request)
            and body["request"] == request,
            ErrorCode.IDEMPOTENCY_CONFLICT,
        )
        require(
            digest(dict(self.store._task_row(c, request["task_id"]))) == result["original_task_row_digest"],
            ErrorCode.REVISION_CONFLICT,
        )
        ledger = [
            dict(x)
            for x in c.execute("SELECT *FROM action_ledger WHERE task_id=? ORDER BY action_key", (request["task_id"],))
        ]
        selected = [x for x in ledger if x["action_key"] == request["action_key"]]
        require(
            len(selected) == 1
            and selected[0]["state"] == "charged"
            and selected[0]["tokens"]
            == selected[0]["active_ms"]
            == selected[0]["actual_tokens"]
            == selected[0]["actual_ms"]
            == 0
        )
        require(
            digest([x for x in ledger if x["action_key"] != request["action_key"]]) == result["other_ledger_digest"]
        )
        require(
            self.store._ledger_projection(c, request["task_id"], dict(result["original_budget"]))
            == result["current_ledger_projection"]
        )
        require(digest(self._logical(c, request, settled=True)) == result["host_proof"]["lineage"]["logical_digest"])
        return result

    def _logical(self, c, r, *, settled=False):
        t = dict(self.store._task_row(c, r["task_id"]))
        require(t["state"] in ("failed", "cancelled") and t["phase"] in ("complete", "reconciled"))
        require(t["revision"] == t["seq"] == r["expected_revision"], ErrorCode.REVISION_CONFLICT)
        require(not self.store._holds(c, t["id"]), ErrorCode.HOLD_ACTIVE)
        snap = decode(t["snapshot"])
        ctx = c.execute("SELECT body FROM contexts WHERE digest=?", (t["context_digest"],)).fetchone()
        require(
            ctx is not None
            and digest(decode(ctx[0])) == t["context_digest"]
            and decode(ctx[0]) == snap["context"]
            and t["original_request"] == snap["payload"]["text"],
            ErrorCode.PIN_MISSING,
        )
        w = c.execute("SELECT *FROM task08_work WHERE task_id=?", (t["id"],)).fetchone()
        require(
            w is not None
            and decode(w["plan"])["route"] in ("file", "answer", "agent", "deterministic")
            and w["result"] is None,
            ErrorCode.SCOPE_DENIED,
        )
        plan = decode(w["plan"])
        preview = c.execute(
            "SELECT body FROM task08_previews WHERE draft_id=? AND draft_revision=?",
            (snap["draft_id"], snap["draft_revision"]),
        ).fetchone()
        require(
            preview is not None
            and decode(preview[0]) == plan
            and plan["snapshot"] == snap
            and plan["criteria"] == decode(t["criteria"]),
            ErrorCode.PIN_MISSING,
        )
        require(
            not c.execute("SELECT 1 FROM dispatches WHERE task_id=?", (t["id"],)).fetchone()
            and not c.execute("SELECT 1 FROM attempts WHERE task_id=?", (t["id"],)).fetchone()
        )
        actions = [
            dict(x) for x in c.execute("SELECT *FROM task08_actions WHERE task_id=? ORDER BY ordinal", (t["id"],))
        ]
        require(all(x["kind"] in ("question", "inference") and x["state"] == "completed" for x in actions))
        for x in actions:
            if x["kind"] == "inference":
                result = decode(x["result"]) if x["result"] else None
                require(
                    isinstance(result, dict)
                    and result.get("state") in ("completed", "cancelled", "failed", "unavailable")
                )
        # First settlement still requires global quiescence as well as the
        # separate current Host/FileIO END proof. A verified cached receipt is
        # historical: unrelated new work cannot invalidate its original logical
        # digest. All exact target/history/ledger checks below remain required.
        if not settled:
            require(
                not c.execute(
                    "SELECT 1 FROM runtime07_operations WHERE state NOT IN('completed','cancelled','failed','unavailable','paused')"
                ).fetchone()
            )
            require(
                not c.execute(
                    "SELECT 1 FROM context09_jobs WHERE state NOT IN('completed','cancelled','failed')"
                ).fetchone()
            )
        marker = c.execute(
            "SELECT *FROM outbox WHERE task_id=? AND action_key=? AND json_extract(payload,'$.kind')='admission_plan'",
            (t["id"], r["action_key"]),
        ).fetchall()
        require(len(marker) == 1, ErrorCode.PIN_MISSING)
        payload = decode(marker[0]["payload"])
        require(payload["context_digest"] == t["context_digest"])
        grants = c.execute("SELECT task_id,body FROM grants WHERE id=?", (payload["grant_id"],)).fetchone()
        require(grants is not None and grants["task_id"] == t["id"], ErrorCode.PIN_MISSING)
        grant = decode(grants["body"])
        require(
            grant["root_task_id"] == t["id"]
            and grant["installation_id"] == self.store.installation_id
            and grant["owner_id"] == grant["caller_id"] == self.store.owner_id
            and grant["context"] == snap["context"],
            ErrorCode.SCOPE_DENIED,
        )
        admission = c.execute(
            "SELECT *FROM operations WHERE caller=? AND operation='admit' AND key=?",
            (self.store.owner_id, r["action_key"]),
        ).fetchone()
        require(
            admission is not None
            and admission["status"] == "accepted"
            and admission["task_id"] == t["id"]
            and decode(admission["snapshot"]) == snap
            and admission["digest"] == digest(snap),
            ErrorCode.PIN_MISSING,
        )
        ledger = [
            dict(x) for x in c.execute("SELECT *FROM action_ledger WHERE task_id=? ORDER BY action_key", (t["id"],))
        ]
        selected = [x for x in ledger if x["action_key"] == r["action_key"]]
        require(len(selected) == 1 and selected[0]["tokens"] == selected[0]["active_ms"] == 0, ErrorCode.SCOPE_DENIED)
        zero = selected[0]
        require(
            (zero["state"] == "charged" and zero["actual_tokens"] == zero["actual_ms"] == 0)
            if settled
            else (zero["state"] == "reserved" and zero["actual_tokens"] is None and zero["actual_ms"] is None),
            ErrorCode.SCOPE_DENIED,
        )
        require(all(x is selected[0] or x["state"] in ("charged", "unknown") for x in ledger))
        budget = decode(t["budget"])
        projected = self.store._ledger_projection(c, t["id"], dict(budget))
        expected = (
            dict(budget, used_actions=budget["used_actions"] + 1, reserved_actions=budget["reserved_actions"] - 1)
            if settled
            else budget
        )
        require(projected == expected)
        if settled:
            ledger = [
                dict(x, state="reserved", actual_tokens=None, actual_ms=None)
                if x["action_key"] == r["action_key"]
                else x
                for x in ledger
            ]
        events = [dict(x) for x in c.execute("SELECT *FROM task_events WHERE task_id=? ORDER BY seq", (t["id"],))]
        require([x["seq"] for x in events] == list(range(1, t["seq"] + 1)))
        last = events[-1]
        last_body = decode(last["body"])
        failed = (
            t["state"] == "failed"
            and t["phase"] == "complete"
            and last["kind"] == "task08_phase"
            and last_body == dict(phase=t["phase"], reason=t["reason"])
        )
        cancelled = (
            t["state"] == "cancelled"
            and t["phase"] == "reconciled"
            and t["reason"] == "authoritative_reconciliation"
            and last["kind"] == "reconciled"
            and last_body.get("state") == "cancelled"
            and last_body.get("proof", {}).get("kind") == "authoritative_reconciliation"
        )
        require(failed or cancelled, ErrorCode.SCOPE_DENIED)
        return dict(
            task=t,
            work=dict(w),
            actions=actions,
            ledger=ledger,
            outbox=dict(marker[0]),
            grant=dict(grants),
            admission=dict(admission),
            events=events,
        )

    def _physical(self, c):
        authority = c.execute("SELECT *FROM authority WHERE id=1").fetchone()
        require(
            authority is not None
            and authority["authority_id"] == self.host.authority_id
            and authority["home"] == str(self.store.home),
            ErrorCode.SCOPE_DENIED,
        )
        require(c.execute("SELECT enabled FROM lifecycle WHERE id=1").fetchone()[0] == 0)
        allocations = [dict(x) for x in c.execute("SELECT *FROM allocations ORDER BY seq")]
        require(bool(allocations))
        from spl.daemon.host_context import _possibly_open_io
        from spl.daemon.host_resources import controller_session_identity

        for x in allocations:
            require(
                x["uncertainty"] is None
                and (
                    (x["state"] == "released" and x["reason"] == "physical_tree_ended")
                    or (
                        x["state"] in ("cancelled", "expired")
                        and x["no_start_proven"] == 1
                        and x["prep"] is None
                        and x["process"] is None
                    )
                )
            )
            owner = decode(x["controller"])
            require(controller_session_identity(owner) is not None and not _possibly_open_io(c, owner))
        io = [dict(x) for x in c.execute("SELECT *FROM file_io ORDER BY key")]
        require(
            all(x["state"] == "ended" and x["reason"] in ("io_handles_closed_joined", "recovered_io_ended") for x in io)
        )
        reqs = [dict(x) for x in c.execute("SELECT *FROM file_io_requests ORDER BY key")]
        require({x["key"] for x in reqs} == {x["key"] for x in io})
        return dict(allocations=allocations, file_io=io, file_io_requests=reqs)

    def _receipt_proof(self, hc, r, result):
        proof = result["host_proof"]
        lineage = proof["lineage"]
        require(
            lineage["request"] == r
            and lineage["home"] == str(self.store.home)
            and lineage["root"] == str(self.host.root)
            and lineage["authority_id"] == self.host.authority_id
            and lineage["installation_id"] == self.store.installation_id
            and lineage["project_id"] == self.store.project_id
            and lineage["owner_id"] == self.store.owner_id,
            ErrorCode.SCOPE_DENIED,
        )
        row = hc.execute(
            "SELECT digest,result FROM operations WHERE key=?", ("terminal-zero-admission96:" + r["command_id"],)
        ).fetchone()
        require(row is not None and row["digest"] == digest(lineage) and decode(row["result"]) == proof)

    def run(self, r):
        from .restore15 import require_new

        require(
            type(r) is dict and set(r) == {"task_id", "action_key", "command_id", "expected_revision"},
            ErrorCode.INVALID_SCHEMA,
        )
        for k in ("task_id", "action_key", "command_id"):
            validate("personal_id", r[k])
        require(type(r["expected_revision"]) is int and r["expected_revision"] >= 1, ErrorCode.INVALID_SCHEMA)
        require_new(self.store.home, "task", r["task_id"])
        with self.store.transaction() as c:
            old = self._lookup(c, r)
            logical = None if old else self._logical(c, r)
        if old:
            with self.host.transaction() as hc:
                self._receipt_proof(hc, r, old)
                with self.store.transaction() as c:
                    require(self._lookup(c, r) == old)
            return old
        binding = dict(
            kind="terminal_zero_admission96",
            request=r,
            home=str(self.store.home),
            root=str(self.host.root),
            authority_id=self.host.authority_id,
            installation_id=self.store.installation_id,
            project_id=self.store.project_id,
            owner_id=self.store.owner_id,
            logical_digest=digest(logical),
        )
        # Same Host→Personal ordering as other trusted END consumers. All SQL
        # checks and the terminal tool-INSERT guard serialize on this writer.
        with self.host.transaction() as hc:
            physical = self._physical(hc)
            with self.store.transaction() as c:
                old = self._lookup(c, r)
                if old:
                    self._receipt_proof(hc, r, old)
                    return old
                require(self._logical(c, r) == logical, ErrorCode.REVISION_CONFLICT)
                key = "terminal-zero-admission96:" + r["command_id"]
                old = hc.execute("SELECT digest,result FROM operations WHERE key=?", (key,)).fetchone()
                proof = dict(
                    kind="terminal_zero_admission96",
                    lineage=binding,
                    current_epoch=self.host.epoch,
                    evidence=physical,
                    physical_end="current_owned_scope_ended",
                    fd_end="proven",
                    Task_never_executed=False,
                    replay_permitted=False,
                )
                if old:
                    from spl.daemon.host_context_missing96 import stable_end_evidence

                    stored = decode(old["result"])
                    require(
                        old["digest"] == digest(binding)
                        and type(stored.get("current_epoch")) is int
                        and stored["current_epoch"] <= self.host.epoch
                        and stable_end_evidence(stored["evidence"]) == stable_end_evidence(physical)
                    )
                    require(stored == dict(proof, current_epoch=stored["current_epoch"], evidence=stored["evidence"]))
                    proof = stored
                else:
                    hc.execute("INSERT INTO operations VALUES(?,?,?)", (key, digest(binding), encode(proof)))
                    hc.commit()
                self.store._hit("terminal96_Host_proof_committed")
                changed = c.execute(
                    "UPDATE action_ledger SET state='charged',actual_tokens=0,actual_ms=0 WHERE task_id=? AND action_key=? AND state='reserved' AND tokens=0 AND active_ms=0 AND actual_tokens IS NULL AND actual_ms IS NULL",
                    (r["task_id"], r["action_key"]),
                ).rowcount
                require(changed == 1, ErrorCode.REVISION_CONFLICT)
                t = logical["task"]
                before = decode(t["budget"])
                after = self.store._ledger_projection(c, t["id"], dict(before))
                require(
                    after["charged_tokens"] == before["charged_tokens"]
                    and after["active_ms"] == before["active_ms"]
                    and after["used_actions"] == before["used_actions"] + 1
                    and after["reserved_actions"] == before["reserved_actions"] - 1
                )
                result = dict(
                    task_id=t["id"],
                    action_key=r["action_key"],
                    state=t["state"],
                    reason=t["reason"],
                    zero_marker_settled=True,
                    other_ledger_rows_preserved=True,
                    original_financial_totals_preserved=True,
                    task_success=False,
                    replay_permitted=False,
                    host_proof=proof,
                    original_task_row_digest=digest(t),
                    other_ledger_digest=digest([x for x in logical["ledger"] if x["action_key"] != r["action_key"]]),
                    original_budget=before,
                    current_ledger_projection=after,
                    Task_row_and_events_immutable=True,
                    cost_classification="zero_bookkeeping_marker_not_measured_inference",
                )
                # Late evidence is a new operation receipt. The terminal Task
                # row/history remains immutable; no trigger exception/migration.
                body = dict(request=r, result=result)
                c.execute(
                    "INSERT INTO operations(caller,operation,key,digest,status,revision,observation,snapshot,source_schedule,source_revision,reason,commit_id,task_id) VALUES(?,'terminal_zero_admission96',?,?,'accepted',1,'known',?,NULL,NULL,'zero_marker_late_END96',?,?)",
                    (self.store.owner_id, r["command_id"], digest(r), encode(body), r["command_id"], t["id"]),
                )
                c.execute(
                    "INSERT INTO operation_events VALUES(?,'terminal_zero_admission96',?,1,'accepted',?,'zero_marker_late_END96')",
                    (self.store.owner_id, r["command_id"], r["command_id"]),
                )
        self.store._hit("terminal96_Personal_committed")
        return result
