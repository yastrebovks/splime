"""End-only reopen of immutable journal identity across volatile mount dev_t.

This does not assert a historical filesystem UUID. Logical identity stays exactly
as committed. A distinct post-END, owner-authorized continuity receipt permits only
addressed derived-copy cleanup, never a workload or global dev/inode fallback.
"""

import copy
import json
import os
import stat
from pathlib import Path
from .validation import digest, canonical
from .sandbox_adapter12 import BackendError


def fail(reason):
    raise BackendError("preparation80_filesystem_" + reason, unknown=True)


def journal_identity(d):
    from .preparation_bridge73 import TaskPreparationRights
    from .preparation_recovery80 import PURPOSE

    if not isinstance(d.backend.rights, TaskPreparationRights):
        return None
    with d.host.transaction() as c:
        key = d.binding["keys"]["process"]
        cp = c.execute("SELECT * FROM os_session_checkpoints WHERE allocation=?", (key,)).fetchone()
        if not cp:
            return None
        body = json.loads(cp["body"])
        if body.get("purpose") != PURPOSE:
            return None
        original = body.get("lineage", {}).get("identity", {})
        if (
            digest(body) != cp["digest"]
            or set(original) != set(d.identity) | {"prefix_binding"}
            or any(original[k] != v for k, v in d.identity.items())
        ):
            fail("journal_identity_foreign")
        binding = original["prefix_binding"]
        if set(binding) != {"dev", "ino"} or any(type(v) is not int or v <= 0 for v in binding.values()):
            fail("journal_identity_foreign")
        lineage = body["lineage"]
        rights = d.backend.rights
        if (
            lineage.get("authority_id") != d.host.authority_id
            or lineage.get("task_id") != rights.task_id
            or lineage.get("grant_id") != rights.grant_id
        ):
            fail("journal_identity_foreign")
        events = [
            json.loads(r[0])
            for r in c.execute("SELECT body FROM preparation_events WHERE allocation=?ORDER BY ordinal", (key,))
        ]
        rows = {e["step"]: e for e in events}
        if (
            any(e.get("identity") != original for e in events)
            or rows.get("cut80_launch_frozen", {}).get("receipt", {}).get("checkpoint_id") != cp["digest"]
            or not any(
                e["step"] == "cleanup" and e["state"] == "intent" and e.get("receipt", {}).get("plan") == d.plan
                for e in events
            )
        ):
            fail("journal_identity_foreign")
        rights.check(d.plan, cleanup=True)
        return copy.deepcopy(original)


def private_directory(path):
    if path.resolve() != path:
        fail("symlink_path")
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or stat.S_IMODE(s.st_mode) != 0o700:
        fail("directory_foreign")
    return dict(dev=s.st_dev, ino=s.st_ino)


def continuity(d, c, proof, lineage, rows):
    """Within an admitted cleanup action AFTER verified process-end only.

    Allows the owner to address the unchanged derived namespace despite a new
    mount device number, while retaining every historical identity verbatim.
    """
    from .preparation_recovery80 import PURPOSE, changed, session_witness
    from .preparation_bridge73 import checked_file, control_root
    from .preparation_allowance80 import check

    # Caller holds Host gate; avoid re-entering it. Canonical auth is separate.
    task = Path(d.identity["prefix"])
    original = d.identity["prefix_binding"]
    actual = private_directory(task)
    if actual == original:
        return dict(task=original, control=lineage["control_tree"]["binding"], rebound=False)
    if actual["ino"] != original["ino"] or actual["dev"] == original["dev"]:
        fail("prefix_replaced")
    authorization = check(d, "cleanup_storage80")
    if proof.get("kind") != PURPOSE or proof.get("lineage") != lineage:
        fail("end_only_proof_required")
    current = session_witness()
    if not changed(proof["previous_os_session"], current) or any(
        current[k] != proof["current_os_session"][k] for k in ("provider", "session_uuid")
    ):
        fail("current_session_unbound")
    checked_file(
        task,
        "plan.json",
        dict(bytes=len(canonical(d.plan)), sha256=d.identity["plan_digest"]),
        deadline=getattr(d, "_recovery80_deadline", None),
    )
    for group in ("inputs", "artifacts"):
        for name, pin in d.plan[group].items():
            checked_file(task, group + "/" + name, pin, deadline=getattr(d, "_recovery80_deadline", None))
    root = control_root(d)
    oldcontrol = lineage["control_tree"]["binding"]
    control = None
    home = None
    try:
        observed = private_directory(root)
    except FileNotFoundError:
        pass  # Addressed absence is recorded separately after END.
    else:
        if (
            observed["ino"] != oldcontrol["ino"]
            or oldcontrol["dev"] != original["dev"]
            or observed["dev"] != actual["dev"]
        ):
            fail("control_replaced")
        saved = rows.get("command_home_created", {}).get("receipt", {})
        if saved.get("path") != str(root / "home") or saved.get("control_binding") != oldcontrol:
            fail("HOME_lineage_missing")
        home = private_directory(root / "home")
        oldhome = saved.get("binding", {})
        if home["ino"] != oldhome.get("ino") or oldhome.get("dev") != original["dev"] or home["dev"] != actual["dev"]:
            fail("HOME_replaced")
        control = observed
    result = dict(
        schema_version=1,
        kind="post_end_owner_bound_derived_copy_continuity80",
        cleanup_authorization=digest(authorization),
        identity=copy.deepcopy(d.identity),
        task_id=d.backend.rights.task_id,
        grant_id=d.backend.rights.grant_id,
        checkpoint_id=proof["checkpoint_id"],
        end_digest=digest(proof),
        original=dict(task=original, control=oldcontrol),
        effective=dict(task=actual, control=control, home=home),
        current_os_session=current,
        known_input_pins_digest=digest(dict(inputs=d.plan["inputs"], artifacts=d.plan["artifacts"])),
        claim="authorized cleanup address; no retrospective historical volume UUID or workload identity rebind",
        replay_permitted=False,
    )
    return dict(task=actual, control=control or oldcontrol, rebound=True, receipt=result)
