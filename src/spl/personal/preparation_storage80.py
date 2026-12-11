"""Resumable addressed deletion of ended preparation-owned derived copies.

Inventory precedes effects and survives interrupted deletion. Missing original
nodes are idempotent, foreign/new/replaced nodes fail closed. No fresh inventory
is substituted on retry. No walk follows symlinks, including roots/HOME.
"""

import json
import os
import stat
from contextlib import contextmanager, ExitStack
from .preparation_diagnostics79 import error as error_dto
from pathlib import Path
from .preparation_storage73 import NAMES
from .sandbox_adapter12 import BackendError
from .preparation_deadline75 import check
from .validation import digest

MAX_NODES = 30000


def fail(code):
    raise BackendError("preparation80_storage_" + code, unknown=True)


def _meta(s):
    k = (
        "dir"
        if stat.S_ISDIR(s.st_mode)
        else "file"
        if stat.S_ISREG(s.st_mode)
        else "socket"
        if stat.S_ISSOCK(s.st_mode)
        else "link"
        if stat.S_ISLNK(s.st_mode)
        else "other"
    )
    if s.st_uid != os.getuid() or k == "other" or (k != "dir" and s.st_nlink != 1):
        fail("foreign")
    out = dict(dev=s.st_dev, ino=s.st_ino, uid=s.st_uid, mode=stat.S_IMODE(s.st_mode), kind=k)
    if k != "dir":
        out.update(size=s.st_size, mtime=str(s.st_mtime_ns), ctime=str(s.st_ctime_ns))
    return out


@contextmanager
def owned_fd(fd):
    primary = None
    try:
        yield fd
    except BaseException as exc:
        primary = exc
        raise
    finally:
        try:
            os.close(fd)
        except BaseException as cleanup:
            if primary is not None:
                primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (
                    "storage80_fd_close:" + str(getattr(cleanup, "code", type(cleanup).__name__)),
                )
                primary.cleanup_diagnostics = tuple(getattr(primary, "cleanup_diagnostics", ())) + (error_dto(cleanup),)
            else:
                cleanup.cleanup_errors = tuple(getattr(cleanup, "cleanup_errors", ())) + ("storage80_fd_end_unknown",)
                raise


@contextmanager
def opened(root, binding):
    with owned_fd(os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)) as fd:
        m = _meta(os.fstat(fd))
        if m["kind"] != "dir" or m["mode"] != 0o700 or (m["dev"], m["ino"]) != (binding["dev"], binding["ino"]):
            fail("root_replaced")
        yield fd


def inventory(root, binding, *, whole, deadline=None):
    stack = ExitStack()
    try:
        fd = stack.enter_context(opened(root, binding))
    except FileNotFoundError:
        if whole:
            return dict(root=str(root), binding=binding, whole=True, initial_absent=True, nodes={})
        raise
    nodes = {}

    def walk(parent, name, rel):
        check(deadline, "storage80_inventory")
        if len(nodes) >= MAX_NODES:
            fail("inventory_cap")
        s = os.stat(name, dir_fd=parent, follow_symlinks=False)
        m = _meta(s)
        nodes[rel] = m
        if m["kind"] == "dir":
            with owned_fd(os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=parent)) as child:
                if _meta(os.fstat(child)) != m:
                    fail("replaced")
                for n in sorted(os.listdir(child)):
                    walk(child, n, rel + "/" + n)

    with stack:
        if not whole and any(n not in NAMES for n in os.listdir(fd)):
            fail("unrecorded_top_level")
        for n in sorted(os.listdir(fd)):
            if whole or n in NAMES:
                walk(fd, n, n)
        return dict(root=str(root), binding=binding, whole=whole, initial_absent=False, nodes=nodes)


def remove(inv, *, deadline=None):
    root = Path(inv["root"])
    binding = inv["binding"]
    nodes = inv["nodes"]
    stack = ExitStack()
    try:
        fd = stack.enter_context(opened(root, binding))
    except FileNotFoundError:
        if inv["whole"]:
            return dict(absent=True, inventory_digest=digest(inv), addressed_root=binding)
        raise
    if inv["initial_absent"]:
        with stack:
            fail("root_reappeared")

    def walk(parent, name, rel):
        check(deadline, "storage80_remove")
        expected = nodes.get(rel)
        if expected is None:
            fail("unrecorded_node")
        s = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if _meta(s) != expected:
            fail("replaced_node")
        if expected["kind"] == "dir":
            with owned_fd(os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=parent)) as child:
                if _meta(os.fstat(child)) != expected:
                    fail("replaced_node")
                for n in sorted(os.listdir(child)):
                    walk(child, n, rel + "/" + n)
                os.fsync(child)
            if _meta(os.stat(name, dir_fd=parent, follow_symlinks=False)) != expected:
                fail("replaced_node")
            os.rmdir(name, dir_fd=parent)
        else:
            os.unlink(name, dir_fd=parent)

    with stack:
        if not inv["whole"] and any(n not in NAMES for n in os.listdir(fd)):
            fail("unrecorded_top_level")
        for n in sorted(os.listdir(fd)):
            if inv["whole"] or n in NAMES:
                walk(fd, n, n)
        os.fsync(fd)
        if any(inv["whole"] or n in NAMES for n in os.listdir(fd)):
            fail("residue")
    if inv["whole"]:
        # Recheck exact bound root after closing. Parent itself is never removed.
        with opened(root, binding):
            pass
        os.rmdir(root)
    return dict(absent=True, inventory_digest=digest(inv), addressed_root=binding)


def cleanup(d, c, *, resolve_only=False):
    from .preparation_recovery79 import _context, verified_end, _event
    from .preparation_bridge73 import control_root
    from spl.daemon.host_dependencies12 import children

    rows, lineage = _context(d, c)
    process = c.execute("SELECT state FROM allocations WHERE key=?", (d.binding["keys"]["process"],)).fetchone()
    if not process or process[0] != "released" or children(c, d.binding, d.plan["installation_id"]):
        fail("owner_live")
    # Positive process end must have an immutable reconciliation, not just state.
    proof = c.execute(
        "SELECT body FROM physical_reconciliations WHERE allocation=?", (d.binding["keys"]["process"],)
    ).fetchone()
    if not proof:
        fail("end_missing")
    proof = json.loads(proof[0])
    if proof.get("kind") in {
        "preparation80_current_session_cut_end_only",
        "preparation79_prior_session_end",
        "preparation79_saved_owner_end",
    }:
        if not verified_end(d, c):
            fail("end_missing")
    elif proof.get("kind") != "trusted_preparation73_owned_VZ_process_end" or proof.get("identity") != d.identity:
        fail("end_foreign")
    root = control_root(d)
    p = Path(d.identity["prefix"])
    deadline = getattr(d, "_recovery80_deadline", None)
    if rows.get("cleanup", {}).get("state") == "retired":
        inv = rows.get("storage80_inventory", {}).get("receipt")
        if not inv:
            fail("inventory_missing")
        # Readback never silently accepts reappeared addressed names.
        absence(inv["control"])
        absence(inv["task"])
        return dict(state="retired", ready=False, backend_qualified=False)
    if resolve_only:
        fail("partial_cleanup_requires_new_operation")
    saved = rows.get("storage80_inventory")
    if saved:
        inv = saved["receipt"]
    else:
        from .preparation_filesystem80 import continuity

        physical = continuity(d, c, proof, lineage, rows)
        if physical["rebound"]:
            _event(d, c, "filesystem80_continuity", "observed", physical["receipt"])
        inv = dict(
            control=inventory(root, physical["control"], whole=True, deadline=deadline),
            task=inventory(p, physical["task"], whole=False, deadline=deadline),
            end_digest=digest(proof),
        )
        _event(d, c, "storage80_inventory", "intent", inv)
        c.commit()
        c.execute("BEGIN IMMEDIATE")  # Durable ownership intent BEFORE unlink.
    if inv["end_digest"] != digest(proof):
        fail("end_changed")
    control = remove(inv["control"], deadline=deadline)
    _event(d, c, "remove_control", "observed", control)
    c.commit()
    c.execute("BEGIN IMMEDIATE")
    if "remove_storage" not in rows:
        _event(d, c, "remove_storage", "intent", dict(inventory_digest=digest(inv), end_digest=digest(proof)))
        c.commit()
        c.execute("BEGIN IMMEDIATE")
    task = remove(inv["task"], deadline=deadline)
    # A proven absent control name must remain absent throughout Task deletion.
    try:
        root.lstat()
    except FileNotFoundError:
        pass
    else:
        fail("control_reappeared")
    key = d.binding["keys"]["storage"]
    row = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
    if row["digest"] != d.binding["allocations"]["storage"]:
        fail("parent_foreign")
    result = dict(control=control, task=task, end_digest=digest(proof))
    c.execute(
        "INSERT OR IGNORE INTO physical_reconciliations VALUES(?,?)",
        (key, json.dumps(dict(kind="preparation80_addressed_storage_absence", identity=d.identity, inventory=result))),
    )
    c.execute(
        "UPDATE allocations SET state='released',uncertainty=NULL,reason='preparation80_storage_removed'WHERE key=?",
        (key,),
    )
    _event(d, c, "remove_storage", "observed", result)
    _event(
        d,
        c,
        "cleanup",
        "retired",
        dict(
            process_end=True,
            storage_removed=True,
            retained_history=[
                "canonical Task/grant and immutable Host preparation_events, including plan and step outputs"
            ],
        ),
    )
    return dict(state="retired", ready=False, backend_qualified=False, inventory=result)


def absence(inv):
    root = Path(inv["root"])
    if inv["whole"]:
        try:
            root.lstat()
        except FileNotFoundError:
            return
        fail("root_reappeared")
    with opened(root, inv["binding"]) as fd:
        if os.listdir(fd):
            fail("node_reappeared")
