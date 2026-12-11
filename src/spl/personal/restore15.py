"""Restored history is evidence, never live ownership or new execution consent."""

from pathlib import Path
import json
import os
import stat
from .errors import ErrorCode, PersonalError


def info(home):
    p = Path(home) / "restore15.json"
    try:
        st = p.lstat()
    except FileNotFoundError:
        return {}
    if (
        not stat.S_ISREG(st.st_mode)
        or st.st_uid != os.getuid()
        or st.st_nlink != 1
        or st.st_size > 8 << 20
        or st.st_mode & 0o077
    ):
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    return json.loads(p.read_bytes())


def pending(home):
    value = info(home)
    return bool(value) and value.get("state") != "rebound_execution_stopped"


def archived(home, kind, entity):
    return entity in info(home).get(kind + "_ids", [])


def require_new(home, kind, entity):
    if archived(home, kind, entity):
        raise PersonalError(ErrorCode.REVOKED)


def old_binding(home, body):
    previous = info(home).get("mcp_generations", {}).get(body["id"])
    return previous is not None and body["binding_generation"] <= previous


def old_schedule(home, entity, revision):
    value = info(home)
    return pending(home) or revision <= value.get("schedule_revisions", {}).get(entity, -1)


def current_component(home, descriptor):
    # Historical absolute descriptors remain evidence across successive MOVEs.
    if not info(home):
        return True
    executable = Path(descriptor["executable"])
    return executable.is_relative_to(Path(home) / "context09/components")
