"""One durable session marker, with no idle polling or periodic disk writes."""

from pathlib import Path
import time

from .local_python.environment import write_json
from .runtime_recovery import read_record
from .validation import new_id


def oom_evidence(since):
    """Best-effort bounded journal metadata; never expose raw command/content logs."""
    import datetime
    import platform
    import shutil
    import subprocess

    if platform.system() != "Linux" or not shutil.which("journalctl"):
        return []
    start = datetime.datetime.fromtimestamp(since, datetime.timezone.utc).isoformat()
    found = []
    for flag, label in (("--user", "user journal / systemd-oomd"), ("-k", "kernel journal")):
        try:
            result = subprocess.run(
                [
                    "journalctl",
                    flag,
                    "--no-pager",
                    "--quiet",
                    "--since",
                    start,
                    "--lines=20",
                    "--output=cat",
                    "--grep=oom|[Oo]ut of memory|[Kk]illed.*memory",
                ],
                capture_output=True,
                timeout=1,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        raw = result.stdout[:32768].decode(errors="replace").lower()
        if result.returncode == 0 and any(term in raw for term in ("oom", "out of memory", "killed")):
            found.append(label)
    return found


class RuntimeSession:
    def __init__(self, home):
        self.home = Path(home)
        self.path = self.home / "runtime-session.json"
        previous = read_record(self.path)
        self.notice = None
        if previous and not previous.get("clean"):
            models = []
            for path in (self.home / "local-ai").rglob("runtime.json"):
                value = read_record(path)
                if value and not value.get("exit_confirmed"):
                    models.append({"profile_id": value.get("profile_id"), "process_directory": str(path.parent)})
            self.notice = {
                "id": previous["id"],
                "started_at": previous["started_at"],
                "models": models,
                "tasks": [],
                "cleanup": [],
                "reason": "The previous Personal session ended unexpectedly; possible out-of-memory or forced termination.",
                "actions": ["Use GPU", "Reduce context", "Choose a smaller model", "Close other apps"],
            }
        if self.notice:
            self.notice["oom_evidence"] = oom_evidence(previous["started_at"])
            if self.notice["oom_evidence"]:
                self.notice["reason"] = (
                    "The previous Personal session ended unexpectedly. OOM activity was found in "
                    + ", ".join(self.notice["oom_evidence"])
                    + " for that session; it may have caused the interruption."
                )
        self.record = {"id": new_id(), "started_at": time.time(), "clean": False}
        write_json(self.path, self.record)

    def recovered(self, service):
        if self.notice is None:
            return
        for model in self.notice["models"]:
            value = read_record(Path(model.pop("process_directory")) / "runtime.json") or {}
            self.notice["cleanup"].append(
                {
                    "profile_id": model["profile_id"],
                    "end_confirmed": bool(value.get("exit_confirmed")),
                    "message": "Processes, slots and reservations released."
                    if value.get("exit_confirmed")
                    else "END needs checking; resources remain reserved. Use Force stop model or repair-runtime.",
                }
            )
        with service.store.transaction() as conn:
            from .database import decode

            self.notice["tasks"] = [
                {"id": row["id"], "name": row["name"], "end_confirmed": row.get("end_confirmed", False)}
                for (raw,) in conn.execute(
                    "SELECT body FROM task_model_runs WHERE json_extract(body,'$.state') IN ('interrupted','unknown')"
                )
                for row in [decode(raw)]
            ]

    def memory_diagnostics(self, service):
        models = []
        for runtime in service.local_ai._members():
            record = runtime.loaded or runtime.last_runtime
            directory = record.get("process_directory") if record else None
            if directory:
                models.append(
                    {
                        "profile_id": record.get("profile_id"),
                        "scope": read_record(Path(directory) / "memory-scope.json")
                        or {"available": False, "reason": "No scope receipt; admission and END checks remain active."},
                    }
                )
        return {
            "personal": read_record(self.home / "personal-memory-scope.json")
            or {
                "available": False,
                "reason": "A Linux user systemd session is unavailable; admission and END checks remain active.",
            },
            "models": models,
        }

    def dismiss(self):
        self.notice = None

    def close(self):
        self.record.update(clean=True, closed_at=time.time())
        write_json(self.path, self.record)
