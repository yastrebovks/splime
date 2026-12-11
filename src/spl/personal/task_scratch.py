"""Reviewable retention of private task copies; END journals remain intact."""

import os
from pathlib import Path
import re
import shutil
import stat
from .validation import digest

DIRECTORIES = re.compile(r"(inputs|outputs|worker|prepared-[a-f0-9]{64})$")
FILES = re.compile(
    r"(input-[0-9]+|asr-chunk-[0-9]+\.json|native-result(?:\.json|\.rttm)?|native-output\.txt|(?:media|data|container)-job\.json)$"
)
TASK_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$")


def inventory(directory):
    """Finite metadata scan; no media decoding, hashes, or symlink traversal."""
    directory = Path(directory)
    records = []
    roots = []
    if directory.is_symlink() or not directory.is_dir():
        return None

    def scan(path):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise ValueError("Unsafe task scratch entry")
        records.append(
            [
                path.relative_to(directory).as_posix(),
                str(info.st_dev),
                str(info.st_ino),
                info.st_size if stat.S_ISREG(info.st_mode) else 0,
                str(info.st_mtime_ns),
            ]
        )
        if len(records) > 10000:
            raise ValueError("Task scratch scan exceeds its bound")
        if stat.S_ISDIR(info.st_mode):
            for entry in sorted(path.iterdir()):
                scan(entry)

    for path in sorted(directory.iterdir()):
        if DIRECTORIES.fullmatch(path.name) or FILES.fullmatch(path.name):
            roots.append(path.name)
            scan(path)
    return {"bytes": sum(r[3] for r in records), "entries": len(records), "roots": roots, "identity": digest(records)}


def plan(root, rows, cutoff, pinned=()):
    items = []
    protected = []
    more = False
    pinned = set(pinned)
    for row in rows:
        if (
            not TASK_ID.fullmatch(row["id"])
            or not row.get("end_confirmed")
            or row.get("pinned")
            or row["id"] in pinned
            or not row.get("finished_at")
            or row["finished_at"] >= cutoff
        ):
            continue
        try:
            data = inventory(Path(root) / row["id"])
        except (OSError, ValueError):
            if len(protected) < 100:
                protected.append(
                    {
                        "task_id": row["id"],
                        "name": row["name"],
                        "reason": "Temporary files need inspection; no files from this task will be deleted.",
                    }
                )
            continue
        if not data or not data["entries"]:
            continue
        if len(items) >= 100:
            more = True
            break
        items.append(
            {"task_id": row["id"], "task": row["task"], "name": row["name"], "finished_at": row["finished_at"], **data}
        )
    return {
        "items": items,
        "bytes": sum(r["bytes"] for r in items),
        "tasks": len(items),
        "more": more,
        "protected": protected,
    }


def execute(root, items):
    """Only the reviewed per-task copies; fixed ownership/proof names excluded."""
    root = Path(root)
    for item in items:
        directory = root / item["task_id"]
        if inventory(directory) != {key: item[key] for key in ("bytes", "entries", "roots", "identity")}:
            raise ValueError("Task scratch changed; review cleanup again")
    for item in items:
        fd = os.open(root / item["task_id"], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for name in item["roots"]:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    shutil.rmtree(name, dir_fd=fd)
                elif stat.S_ISREG(info.st_mode):
                    os.unlink(name, dir_fd=fd)
                else:
                    raise ValueError("Task scratch changed; review cleanup again")
        finally:
            os.close(fd)
