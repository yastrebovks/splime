"""Explicit checkpoint/recovery for an existing Dispatch allocation. Never runs a Task."""

from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
from .dispatch import DispatchEngine
from .dispatch_store import DispatchStore
from .local_registry import LocalRegistry
from .errors import PersonalError
from .validation import validate
from spl.daemon.host_resources import HostAuthority


def execute(
    home: Path, host_root: Path, task_id: str, ids: tuple[str, str, str], checkpoint_id: str | None = None
) -> dict:
    # This command cannot silently create an alternative empty installation.
    if not (home / "personal.sqlite3").is_file() or not (host_root / "host.sqlite3").is_file():
        raise ValueError("existing home and authority required")
    if len(ids) != 3:
        raise ValueError("exact existing identity required")
    for value in ids:
        validate("personal_id", value)
    os.environ["SPL_PERSONAL_HOST_ROOT"] = str(host_root)
    host = HostAuthority.open(home)
    registry = store = None
    try:
        registry = LocalRegistry(home / "core")
        store = DispatchStore(home, *ids, core_version_exists=registry.exists, reserve_bytes=0)
        d = store.dispatch(task_id)
        if d is None:
            raise ValueError("existing dispatch required")
        engine = DispatchEngine(store, registry.store, d["profile_digest"], host=host)
        return engine.preparation_session_recovery(task_id, checkpoint_id=checkpoint_id)
    finally:
        if store is not None:
            store.close()
        if registry is not None:
            registry.close()
        host.close()


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("checkpoint", "recover"))
    p.add_argument("--home", type=Path, required=True)
    p.add_argument("--host-root", type=Path, required=True)
    p.add_argument("--task-id", required=True)
    p.add_argument(
        "--ids-file",
        type=Path,
        required=True,
        help="Existing JSON array [installation, project, owner]; never creates identity",
    )
    p.add_argument("--checkpoint-id")
    args = p.parse_args()
    if (args.action == "recover") != bool(args.checkpoint_id):
        p.error("recover requires --checkpoint-id; checkpoint must omit it")
    try:
        if args.ids_file.is_symlink() or args.ids_file.stat().st_size > 1024:
            raise ValueError("invalid existing identity file")
        ids = json.loads(args.ids_file.read_bytes())
        if not isinstance(ids, list):
            raise ValueError("existing identity array required")
        result = execute(args.home, args.host_root, args.task_id, tuple(ids), args.checkpoint_id)
    except (PersonalError, OSError, ValueError, RuntimeError) as exc:
        code = getattr(getattr(exc, "code", None), "value", type(exc).__name__)
        print(json.dumps({"status": "BLOCKED", "reason": code, "physical_end_proven": False}))
        return 1
    print(
        json.dumps(
            {"status": "CHECKPOINTED" if args.action == "checkpoint" else "PHYSICAL_END_PROVEN", "receipt": result},
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
