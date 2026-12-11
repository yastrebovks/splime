"""Bounded diagnostic read from the exact ended, Task-owned Core run."""

from pathlib import Path
import hashlib
import re
from .context_paths import directory, read_file
from .context_policy import redact
from .model_catalog import ModelError


def stderr_for_task(service, saved, run):
    run_id = saved.get("run_id")
    if not run or not isinstance(run_id, str) or not re.fullmatch("[0-9a-f]{32}", run_id):
        return None, dict(state="unavailable", reason="canonical_run_missing")
    expected = service.store.home / "core" / "runs" / run_id
    if Path(run.get("run_dir", "")) != expected:
        raise ModelError("tool_diagnostic_scope_changed")
    lease = service.host.linked(saved["attempt_id"])
    if (
        not lease
        or lease["state"] != "released"
        or lease["reason"] != "physical_tree_ended"
        or lease["uncertainty"] is not None
    ):
        return None, dict(state="unavailable", reason="physical_owner_end_not_proven")
    try:
        with service.models.verification_io(), directory(service.store, expected) as fd:
            raw = read_file(fd, "personal-stderr.log", maximum=65536)
    except FileNotFoundError:
        return None, dict(state="unavailable", reason="canonical_stderr_not_retained")
    text = raw.decode("utf8", errors="replace")
    rendered = redact(text)
    return rendered, dict(
        state="captured",
        source="task_owned_ended_core_stderr",
        run_id=run_id,
        raw_sha256=hashlib.sha256(raw).hexdigest(),
        bytes=len(raw),
        redacted=rendered != text,
        physical_end="canonical_Host_physical_tree_ended",
    )
