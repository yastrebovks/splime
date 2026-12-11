"""Preparation73 end-only recovery on the existing Host journal.

No generic force release, PID kill/adoption, Dispatch scope alteration or new Task.
OS producer functions are trusted internals, replaced only in isolated tests.
"""

from pathlib import Path
import copy
import json
import re
import sqlite3
import stat
import os
from .os_session import session_witness, prior_session_ended
from .validation import digest
from .sandbox_adapter12 import BackendError
from .dispatch_process import process_argv, boot_identity
from spl.daemon.host_resources import ended
from spl.daemon.host_dependencies12 import children
from .preparation_diagnostics79 import error as error_dto

PURPOSE = "preparation73_physical_end_only_no_success_no_GO"
CREATORS = frozenset(
    {"create_vm", "start_vm", "stage_guest", "prepare_guest", "start_engine", "forward_engine", "materialize_image"}
)


def _rows(d, c):
    return {r["step"]: r for r in d._rows(c)}


def _event(d, c, step, state, receipt):
    d._append(c, d._rows(c), step, state, receipt)


def _fail(code):
    raise BackendError("preparation79_" + code, unknown=True)


def creator_guard(d, c=None):
    """Rechecked under the actual Host start gate, not only in advance()."""
    if c is None:
        # The caller holds the existing Host start gate. Read committed journal
        # without re-entering its flock or opening a second writer transaction.
        path = (d.host.root / "host.sqlite3").as_uri() + "?mode=ro"
        conn = sqlite3.connect(path, uri=True, timeout=2)
        conn.row_factory = sqlite3.Row
        try:
            return creator_guard(d, conn)
        finally:
            conn.close()
    rows = _rows(d, c)
    if (
        "cleanup" in rows
        or "checkpoint79" in rows
        or "cut80_launch_frozen" in rows
        or any(k.startswith(("recovery79:", "recovery80:")) for k in rows)
    ):
        _fail("creator_frozen_no_replay")


def verify_creator_session(d, key, child):
    p = (d.host.root / "host.sqlite3").as_uri() + "?mode=ro"
    c = sqlite3.connect(p, uri=True, timeout=2)
    c.row_factory = sqlite3.Row
    try:
        row = _rows(d, c).get("launch_creator80:" + key) or _rows(d, c).get("forward_creator79:" + key)
        if not row or row["receipt"]["os_session"]["legacy_boot_sha256"] != child["boot"]:
            _fail("creator_boot_mismatch")
    finally:
        c.close()


def _parent(row):
    return {k: row[k] for k in ["key", "scope", "digest", "link", "consumer", "demand"]}


def _context(d, c):
    rows = _rows(d, c)
    d.backend.authorize(d, cleanup=True, rows=d._rows(c))
    from .preparation_bridge73 import TaskPreparationRights, control_root

    if not isinstance(d.backend.rights, TaskPreparationRights):
        _fail("canonical_rights_required")
    if not d.binding or d.binding["authority_id"] != d.host.authority_id:
        _fail("authority_mismatch")
    rows = _rows(d, c)
    parents = {}
    for kind, key in d.binding["keys"].items():
        row = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
        if (
            not row
            or key != "sandbox12infra:" + d.plan["generation"] + ":" + kind
            or row["digest"] != d.binding["allocations"][kind]
            or row["scope"] != "qualification12infra:" + d.plan["installation_id"]
            or row["link"] != d.plan["generation"]
            or json.loads(row["consumer"]).get("kind") != "qualification12_infrastructure_" + kind
            or row["uncertainty"] not in {None, "preparation73_unknown"}
            or row["prep"]
            or row["process"]
        ):
            _fail("parent_foreign")
        parents[kind] = _parent(row)
    if children(c, d.binding, d.plan["installation_id"]):
        _fail("children_live")
    own = set(d.binding["keys"].values())
    if any(
        x["key"] not in own
        for x in c.execute("SELECT key FROM allocations WHERE uncertainty IS NOT NULL OR state='quarantined'")
    ):
        _fail("unrelated_unknown")
    active = getattr(d, "_recovery79_key", None)
    if c.execute("SELECT 1 FROM file_io WHERE state!='ended'AND key!=?", (active or "",)).fetchone():
        _fail("IO_busy")
    control = None
    for name in ["stage_inputs", "stage_outputs", "control_root_created"]:
        r = rows.get(name, {})
        if r.get("state") == "observed" and (r.get("receipt") or {}).get("control_binding"):
            control = r["receipt"]["control_binding"]
            break
    if not control:
        _fail("control_binding_missing")
    lineage = dict(
        schema_version=1,
        kind="preparation73",
        authority_id=d.host.authority_id,
        host_root=str(d.host.root),
        identity=d.identity,
        task_id=d.backend.rights.task_id,
        grant_id=d.backend.rights.grant_id,
        parents=parents,
        control_tree=dict(path=str(control_root(d)), binding=control),
    )
    return rows, lineage


def _creators(d, c, rows):
    attempts = {}
    for r in d._rows(c):
        if r["step"].startswith("command:") and (r.get("receipt") or {}).get("step") in CREATORS:
            attempts.setdefault(r["step"], []).append(r)
    if not attempts:
        _fail("creator_history_missing")
    forward = []
    bindings = []
    for step, history in attempts.items():
        intents = [r for r in history if r["state"] == "intent"]
        if len(intents) != 1:
            _fail("ambiguous_creator")
        intent = intents[0]
        key = step.removeprefix("command:")
        argv = intent["receipt"]["argv"]
        last = history[-1]
        if last["state"] == "not_started" and last["receipt"].get("permission_sent") is False:
            bindings.append(dict(key=key, intent=digest(intent), no_GO=digest(last)))
            continue
        result = rows.get("command_result:" + key)
        allocation = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
        if not allocation or allocation["scope"] != "qualification12:" + d.plan["installation_id"]:
            _fail("creator_allocation_missing")
        if allocation["state"] not in {"released", "cancelled"} or allocation["uncertainty"] is not None:
            _fail("creator_unfinished")
        if result and (
            result["state"] != "observed"
            or result["receipt"].get("argv") != argv
            or not result["receipt"].get("process_waited")
            or not result["receipt"].get("pipes_closed")
        ):
            _fail("creator_result_unknown")
        if result is None and intent["receipt"]["step"] != "forward_engine":
            _fail("creator_result_unknown")
        binding = dict(
            key=key,
            intent=digest(intent),
            result=digest(result) if result else None,
            allocation=dict(key=key, digest=allocation["digest"]),
            step=intent["receipt"]["step"],
        )
        witness = json.loads(allocation["process"]) if allocation["process"] else None
        if witness:
            if not process_argv(witness) or witness["argv"][-len(argv) :] != argv:
                _fail("creator_witness_foreign")
            binding["witness"] = witness
        if intent["receipt"]["step"] == "forward_engine":
            if not argv or argv[0] != "/usr/bin/ssh" or "-fN" not in argv:
                _fail("forward_command_foreign")
            creator = rows.get("forward_creator79:" + key)
            if creator:
                typed = creator["receipt"]
                if (
                    typed.get("operation_key") != key
                    or typed.get("argv_digest") != digest(argv)
                    or typed.get("task_id") != d.backend.rights.task_id
                    or typed.get("grant_id") != d.backend.rights.grant_id
                ):
                    _fail("creator_session_foreign")
                if witness and typed["os_session"]["legacy_boot_sha256"] != witness["boot"]:
                    _fail("creator_session_boot_mismatch")
                binding["creator_session"] = typed["os_session"]
            elif witness is None:
                _fail("historical_creator_boot_unavailable")
            forward.append((binding, argv))
        bindings.append(binding)
    if len(forward) != 1:
        _fail("ambiguous_forward")
    return bindings, forward[0]


def _endpoint(d, lineage, rows):
    from .preparation_storage73 import check_control

    root = Path(lineage["control_tree"]["path"])
    check_control(root, lineage["control_tree"]["binding"])
    from .preparation_staging73 import verify_home

    verify_home(d, rows=rows)
    return root


def recover_owner(d, c, *, resolve_only=False):
    rows, lineage = _context(d, c)
    previous = rows.get("forward_owner79")
    if previous:
        helper = previous["receipt"]["helper"]
        if ended(helper):
            return dict(state="owner_ended", helper=helper)
        from .dispatch_process import alive

        if not alive(helper):
            _fail("owner_unknown")
        return dict(state="owner_bound", helper=helper)
    if resolve_only:
        _fail("owner_resolution_unknown")
    creators, (forward, argv) = _creators(d, c, rows)
    root = Path(lineage["control_tree"]["path"])
    try:
        # Endpoint absence is a checkpoint prerequisite, never physical end.
        from .preparation_storage73 import check_control

        root.lstat()
        view = check_control(root, lineage["control_tree"]["binding"])
        (root / "engine-control.sock").lstat()
    except FileNotFoundError:
        result = dict(state="checkpoint_required", reason="exact_endpoint_absent_owner_unwitnessed", physical_end=False)
        _event(d, c, "owner_recovery79", "observed", dict(lineage=lineage, creator=forward, result=result))
        return result
    _endpoint(d, lineage, rows)
    from .preparation_socket73 import bind_forward

    helper = bind_forward(root, operation=forward["key"], expected_argv=argv)
    boot = forward.get("witness", {}).get("boot") or forward.get("creator_session", {}).get("legacy_boot_sha256")
    if helper["boot"] != boot:
        _fail("owner_creator_boot_mismatch")
    node = (root / "engine-control.sock").lstat()
    _event(
        d,
        c,
        "forward_owner79",
        "observed",
        dict(
            helper=helper,
            lineage=lineage,
            creator=forward,
            endpoint_binding=dict(dev=node.st_dev, ino=node.st_ino),
            source="bounded_addressed_mux_recovery",
        ),
    )
    return dict(state="owner_bound", helper=helper)


def _stop(stop):
    if (
        type(stop) is not dict
        or set(stop) != {"bytes", "sha256"}
        or type(stop["bytes"]) is not int
        or not 0 < stop["bytes"] <= 65536
        or not isinstance(stop["sha256"], str)
        or not re.fullmatch("[a-f0-9]{64}", stop["sha256"])
    ):
        _fail("STOP_binding_invalid")
    return copy.deepcopy(stop)


def checkpoint(d, c, stop_binding, *, resolve_only=False):
    rows, lineage = _context(d, c)
    stop = _stop(stop_binding)
    key = d.binding["keys"]["process"]
    previous = c.execute("SELECT body,digest FROM os_session_checkpoints WHERE allocation=?", (key,)).fetchone()
    creators, (forward, argv) = _creators(d, c, rows)
    if previous:
        body = json.loads(previous["body"])
        if (
            body.get("purpose") != PURPOSE
            or body.get("lineage") != lineage
            or body.get("historical_STOP") != stop
            or body.get("creators") != creators
            or digest(body) != previous["digest"]
        ):
            _fail("checkpoint_foreign")
        return dict(checkpoint_id=previous["digest"], **body)
    if resolve_only:
        _fail("checkpoint_resolution_unknown")
    witness = session_witness()
    typed = forward.get("creator_session")
    boot = forward.get("witness", {}).get("boot") or (typed or {}).get("legacy_boot_sha256")
    if typed:
        if typed["legacy_boot_sha256"] != boot or not (typed == witness or prior_session_ended(typed, witness)):
            _fail("creator_session_unproven")
        old = typed
        origin = "trusted_forward_pre_GO_session"
    else:
        if witness["legacy_boot_sha256"] != boot:
            _fail("historical_boot_not_current_no_predecessor_chain")
        old = witness
        origin = "trusted_current_session_exact_historical_command_boot"
    owners = rows.get("start_vm", {}).get("receipt", {}).get("witnesses", [])
    if not owners or any(not process_argv(w) or w["boot"] != old["legacy_boot_sha256"] for w in owners):
        _fail("VM_session_unbound")
    if "cleanup" not in rows:
        _event(d, c, "cleanup", "intent", dict(plan=d.plan))
    body = dict(
        schema_version=1,
        purpose=PURPOSE,
        lineage=lineage,
        historical_STOP=stop,
        creators=creators,
        vm_witnesses=owners,
        os_session=old,
        session_binding_origin=origin,
        task_success=False,
        no_start_proven=False,
        replay_permitted=False,
    )
    cp = digest(body)
    c.execute("INSERT INTO os_session_checkpoints VALUES(?,?,?)", (key, cp, json.dumps(body)))
    _event(
        d,
        c,
        "checkpoint79",
        "observed",
        dict(
            checkpoint_id=cp,
            lineage=lineage,
            creator_key=forward["key"],
            creators_digest=digest(creators),
            historical_STOP=stop,
        ),
    )
    return dict(checkpoint_id=cp, **body)


def recover_session(d, c, checkpoint_id, *, resolve_only=False):
    rows, lineage = _context(d, c)
    key = d.binding["keys"]["process"]
    stored = c.execute(
        "SELECT * FROM os_session_checkpoints WHERE allocation=? AND digest=?", (key, checkpoint_id)
    ).fetchone()
    if not stored:
        _fail("checkpoint_missing")
    cp = json.loads(stored["body"])
    creators, _ = _creators(d, c, rows)
    if (
        cp.get("purpose") != PURPOSE
        or cp.get("lineage") != lineage
        or cp.get("creators") != creators
        or digest(cp) != checkpoint_id
    ):
        _fail("checkpoint_foreign")
    old = c.execute("SELECT body FROM physical_reconciliations WHERE allocation=?", (key,)).fetchone()
    if old:
        proof = json.loads(old[0])
        if (
            proof.get("kind") != "preparation79_prior_session_end"
            or proof.get("checkpoint_id") != checkpoint_id
            or proof.get("lineage") != lineage
        ):
            _fail("end_proof_foreign")
        return proof
    if resolve_only:
        _fail("end_resolution_unknown")
    current = session_witness()
    if not prior_session_ended(cp["os_session"], current):
        _fail("prior_session_not_ended")
    proof = dict(
        kind="preparation79_prior_session_end",
        checkpoint_id=checkpoint_id,
        lineage=lineage,
        previous_os_session=cp["os_session"],
        current_os_session=current,
        creator_digest=digest(creators),
        vm_witnesses=cp["vm_witnesses"],
        helper_end=True,
        task_success=False,
        no_start_proven=False,
        replay_permitted=False,
    )
    c.execute("INSERT INTO physical_reconciliations VALUES(?,?)", (key, json.dumps(proof)))
    _event(d, c, "process_end79", "observed", proof)
    c.execute(
        "UPDATE allocations SET state='released',uncertainty=NULL,reason='preparation79_prior_session_ended' WHERE key=?",
        (key,),
    )
    return proof


def save_owner(d, helper):
    """Publish an independently verified owner before Engine/candidate publication."""
    with d.host.transaction() as c:
        rows, lineage = _context(d, c)
        creators, (forward, argv) = _creators(d, c, rows)
        from .dispatch_process import alive

        if not process_argv(helper) or helper["argv"] != argv or not alive(helper):
            _fail("owner_foreign")
        root = _endpoint(d, lineage, rows)
        node = (root / "engine-control.sock").lstat()
        if not stat.S_ISSOCK(node.st_mode) or node.st_uid != os.getuid() or stat.S_IMODE(node.st_mode) != 0o600:
            _fail("endpoint_foreign")
        _event(
            d,
            c,
            "forward_owner79",
            "observed",
            dict(
                helper=helper,
                lineage=lineage,
                creator=forward,
                endpoint_binding=dict(dev=node.st_dev, ino=node.st_ino),
                source="verified_live_mux_before_channel",
            ),
        )


def verified_end(d, c):
    rows, lineage = _context(d, c)
    key = d.binding["keys"]["process"]
    row = c.execute("SELECT body FROM physical_reconciliations WHERE allocation=?", (key,)).fetchone()
    if not row:
        return None
    proof = json.loads(row[0])
    event = rows.get("process_end79")
    from .preparation_recovery80 import PURPOSE, verified_end as verified80

    if proof.get("kind") == PURPOSE:
        return verified80(d, c)
    if (
        proof.get("kind") not in {"preparation79_prior_session_end", "preparation79_saved_owner_end"}
        or proof.get("lineage") != lineage
        or not event
        or event["state"] != "observed"
        or event["receipt"] != proof
    ):
        _fail("end_proof_foreign")
    creators, _ = _creators(d, c, rows)
    if (
        proof.get("creator_digest") != digest(creators)
        or c.execute("SELECT state FROM allocations WHERE key=?", (key,)).fetchone()[0] != "released"
    ):
        _fail("end_proof_changed")
    bridge = proof.get("session_end81")
    if bridge and bridge.get("kind") == "same_trusted_session_owned_stop_end_only81":
        _, (forward, _) = _creators(d, c, rows)
        saved = rows.get("forward_owner79", {}).get("receipt", {})
        witnesses = [saved.get("helper"), *rows.get("start_vm", {}).get("receipt", {}).get("witnesses", [])]
        stops = _end_stops81(d, rows)
        if (
            proof.get("witnesses") != witnesses
            or bridge.get("previous") != forward.get("creator_session")
            or not _same_session81(bridge.get("previous"), bridge.get("current"), witnesses)
            or len(stops) != 1
            or bridge.get("stop_receipt_digest") != digest(stops[0])
            or bridge.get("launch_permitted") is not False
            or bridge.get("historical_witnesses_remapped") is not False
        ):
            _fail("end_session_proof_changed")
    if proof["kind"] == "preparation79_prior_session_end":
        cp = c.execute("SELECT body,digest FROM os_session_checkpoints WHERE allocation=?", (key,)).fetchone()
        if (
            not cp
            or cp["digest"] != proof["checkpoint_id"]
            or digest(json.loads(cp["body"])) != cp["digest"]
            or not prior_session_ended(proof["previous_os_session"], proof["current_os_session"])
        ):
            _fail("end_checkpoint_foreign")
    return proof


def _same_session81(old, current, witnesses):
    from uuid import UUID

    keys = {"provider", "session_uuid", "legacy_boot_sha256"}
    try:
        return bool(
            set(old) == set(current) == keys
            and old["provider"] == current["provider"]
            and old["provider"] in {"darwin-kern.bootsessionuuid-v1", "linux-proc-boot-id-v1"}
            and old["session_uuid"] == current["session_uuid"]
            and all(
                str(UUID(x["session_uuid"])) == x["session_uuid"]
                and UUID(x["session_uuid"]).int
                and re.fullmatch("[a-f0-9]{64}", x["legacy_boot_sha256"])
                for x in (old, current)
            )
            and all(w["boot"] == old["legacy_boot_sha256"] for w in witnesses)
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _end_stops81(d, rows):
    def stopped(e):
        r = e.get("receipt") or {}
        return (
            e.get("state") == "observed"
            and e.get("step", "").startswith("command_result:")
            and r.get("step") == "stop_VM"
            and r.get("control") is True
            and r.get("primary") is None
            and r.get("exit_code") == 0
            and r.get("process_waited") is True
            and r.get("pipes_closed") is True
            and r.get("identity") == d.identity
            and r.get("task_id") == d.backend.rights.task_id
            and r.get("grant_id") == d.backend.rights.grant_id
            and r.get("argv") == d.backend.control_command(d, "stop_VM")
        )

    return [e for e in rows.values() if stopped(e)]


def end_session81(d, rows, lineage, saved, forward, witnesses, boot):
    """End only: stable trusted session plus positive owned stop after legacy drift.

    Never remap a process witness or permit launch. A changed session UUID must
    use the separate supported historical-session recovery path.
    """
    if all(w["boot"] == boot for w in witnesses):
        return dict(kind="exact_legacy_boot", boot=boot)
    old = forward.get("creator_session")
    current = session_witness()
    valid = _same_session81(old, current, witnesses)
    if not valid or saved["receipt"].get("creator") != forward or saved["receipt"].get("lineage") != lineage:
        _fail("end_session_unproven")
    stops = _end_stops81(d, rows)
    if len(stops) != 1:
        _fail("end_session_stop_unproven")
    return dict(
        kind="same_trusted_session_owned_stop_end_only81",
        previous=old,
        current=current,
        stop_receipt_digest=digest(stops[0]),
        launch_permitted=False,
        historical_witnesses_remapped=False,
    )


def live_end(d, c, *, resolve_only=False):
    old = verified_end(d, c)
    if old:
        return old
    if resolve_only:
        _fail("live_end_resolution_unknown")
    rows, lineage = _context(d, c)
    saved = rows.get("forward_owner79")
    owners = rows.get("start_vm", {}).get("receipt", {}).get("witnesses", [])
    if not saved or not owners:
        _fail("owner_end_unknown")
    helper = saved["receipt"]["helper"]
    witnesses = [helper, *owners]
    boot = boot_identity()
    if any(not process_argv(w) or not ended(w) for w in witnesses):
        _fail("physical_end_unknown")
    creators, (forward, _) = _creators(d, c, rows)
    session = end_session81(d, rows, lineage, saved, forward, witnesses, boot)
    key = d.binding["keys"]["process"]
    proof = dict(
        kind="preparation79_saved_owner_end",
        lineage=lineage,
        witnesses=witnesses,
        helper_end=True,
        creator_digest=digest(creators),
        session_end81=session,
        task_success=False,
        no_start_proven=False,
        replay_permitted=False,
    )
    c.execute("INSERT INTO physical_reconciliations VALUES(?,?)", (key, json.dumps(proof)))
    _event(d, c, "process_end79", "observed", proof)
    c.execute(
        "UPDATE allocations SET state='released',uncertainty=NULL,reason='preparation79_saved_owner_end' WHERE key=?",
        (key,),
    )
    return proof


def addressed_control_absence(d, binding):
    """After positive end only: absence without forging an old removal intent."""
    from .preparation_bridge73 import control_root

    root = control_root(d)
    with d.host.transaction() as c:
        proof = verified_end(d, c)
        if proof is None:
            return None
        rows, lineage = _context(d, c)
        if lineage["control_tree"]["binding"] != binding:
            _fail("control_binding_foreign")
        previous = rows.get("addressed_control_absence79")
        try:
            root.lstat()
        except FileNotFoundError:
            pass
        else:
            if previous:
                _fail("control_reappeared")
            return None
        if previous:
            return previous["receipt"]
        result = dict(
            absent=True,
            device=binding["dev"],
            inode=binding["ino"],
            kind="post_end_addressed_absence79",
            end_proof_digest=digest(proof),
            checkpoint_id=proof.get("checkpoint_id"),
            identity=d.identity,
            removal_attempted=False,
        )
        _event(d, c, "addressed_control_absence79", "observed", result)
        return result


def verify_session_change(d, checkpoint_id):
    """Bounded trusted read before claiming the last safety UUID.

    Same-session/foreign checkpoint refuses without an attempted recovery or new
    action. The effect path repeats this check inside its admitted finite fence.
    """
    with d.host.transaction() as c:
        rows, lineage = _context(d, c)
        key = d.binding["keys"]["process"]
        prior = verified_end(d, c)
        if prior:
            if prior.get("checkpoint_id") != checkpoint_id:
                _fail("checkpoint_foreign")
            return
        stored = c.execute(
            "SELECT body FROM os_session_checkpoints WHERE allocation=? AND digest=?", (key, checkpoint_id)
        ).fetchone()
        if not stored:
            _fail("checkpoint_missing")
        cp = json.loads(stored[0])
        creators, _ = _creators(d, c, rows)
        if (
            cp.get("purpose") != PURPOSE
            or cp.get("lineage") != lineage
            or cp.get("creators") != creators
            or digest(cp) != checkpoint_id
        ):
            _fail("checkpoint_foreign")
        if not prior_session_ended(cp["os_session"], session_witness()):
            _fail("prior_session_not_ended")
