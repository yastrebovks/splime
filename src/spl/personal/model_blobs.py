"""Content-addressed components with durable references across Personal homes."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat

from .database import safe_directory
from .local_python.environment import write_json
from .local_python.service import PythonFailure


class ModelBlobs:
    def __init__(self, service):
        self.service = service
        self.root = service.local_ai.cache / "models" / "blobs"
        os.close(safe_directory(self.root))
        self.namespace = service.store.owner_id
        self.manifest = self.root.parent / "references.json"
        self.register_known()

    @contextmanager
    def ledger(self):
        with (self.root.parent / "references.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            saved = json.loads(self.manifest.read_text()) if self.manifest.is_file() else {}
            yield saved
            write_json(self.manifest, saved)

    def _key(self, profile, role):
        return self.namespace + ":" + profile + ":" + role

    def register_known(self):
        """Migrate installed components once; optional files need an installed role."""
        owner = self.service.local_ai
        for profile in owner.all_profiles():
            model = owner.models.get(profile["id"], {})
            if model.get("state") != "ready" or not model.get("hash_verified"):
                continue
            installed = model.get("task_components", {})
            for component in profile["components"]:
                if component.get("optional") and component["role"] not in installed:
                    continue
                source = Path(installed.get(component["role"]) or owner._artifact(component))
                try:
                    self.adopt(profile["id"], component, source)
                except FileNotFoundError:
                    # The normal model projection already reports missing files.
                    continue
                except PythonFailure:
                    model.update(
                        state="needs_setup",
                        hash_verified=False,
                        error="A cached component failed verification. Review and set up this model again.",
                    )
                    write_json(owner.root / ("model-" + profile["id"] + ".json"), model)
                    break

    def adopt(self, profile, component, source):
        """A first migration verifies content before linking on the same volume."""
        sha = component["sha256"]
        target = self.root / sha
        source = Path(source)
        with self.ledger() as saved:
            info = source.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size != component["bytes"]:
                raise PythonFailure("model_component_invalid", 422, "The component changed before it could be shared.")
            if not target.exists():
                with source.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                        raise PythonFailure(
                            "model_component_invalid", 422, "The component identity changed before migration."
                        )
                try:
                    os.link(source, target, follow_symlinks=False)
                except FileExistsError:
                    pass
            if target.is_symlink() or target.stat().st_size != component["bytes"]:
                raise PythonFailure("model_component_invalid", 422, "The shared component is unavailable.")
            saved.setdefault(sha, {})[self._key(profile, component["role"])] = {
                "profile_id": profile,
                "role": component["role"],
            }
        with self.service.store.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO model_blob_refs VALUES(?,?,?)", (sha, profile, component["role"]))
        return target

    def plan(self, profile):
        with self.ledger() as saved:
            result = []
            for component in self.service.local_ai.profile(profile)["components"]:
                refs = [
                    r
                    for key, r in saved.get(component["sha256"], {}).items()
                    if not key.startswith(self.namespace + ":" + profile + ":")
                ]
                names = sorted({r["profile_id"] for r in refs})
                result.append(
                    {
                        "sha256": component["sha256"],
                        "role": component["role"],
                        "bytes": component["bytes"],
                        "kept": bool(refs),
                        "shared_with": names,
                        "reason": "Kept: shared with " + ", ".join(names) if refs else "Removed",
                    }
                )
            return result

    def release(self, profile):
        """Caller holds the ordinary download and per-component runtime leases."""
        retained = []
        removed = 0
        with self.ledger() as saved:
            for component in self.service.local_ai.profile(profile)["components"]:
                sha = component["sha256"]
                refs = saved.get(sha, {})
                for key in list(refs):
                    if key.startswith(self.namespace + ":" + profile + ":"):
                        del refs[key]
                if refs:
                    retained.append({"sha256": sha, "shared_with": sorted({r["profile_id"] for r in refs.values()})})
                    continue
                target = self.root / sha
                legacy = self.service.local_ai._artifact_alias(component)
                if target.is_file() or legacy.is_file():
                    removed += component["bytes"]
                target.unlink(missing_ok=True)
                legacy.unlink(missing_ok=True)
                saved.pop(sha, None)
        with self.service.store.transaction() as conn:
            conn.execute("DELETE FROM model_blob_refs WHERE profile_id=?", (profile,))
        return removed, retained
