"""Owner placement decisions. Failure never selects the host implicitly."""

from copy import deepcopy
import os
import platform
import re
import time
from dataclasses import dataclass
from .database import encode, decode
from .local_python.service import PythonFailure
from .validation import new_id


@dataclass(frozen=True)
class ResourceDemand:
    ram_bytes: int = 0
    vram_bytes: int = 0
    unified_bytes: int = 0
    gpu_exclusive: bool = False
    cpu_millicores: int = 1000
    tmp_bytes: int = 0
    weights_bytes: int = 0
    workspace_bytes: int = 0
    kv_bytes: int = 0
    uncertainty_bytes: int = 0

    def admission(self):
        value = {
            "memory_bytes": self.ram_bytes + self.unified_bytes,
            "cpu_millicores": self.cpu_millicores,
            "processes": 4,
            "disk_bytes": self.tmp_bytes,
            "vram_bytes": self.vram_bytes,
            "unified_bytes": self.unified_bytes,
            "gpu_exclusive": self.gpu_exclusive,
        }
        terms = {k: getattr(self, k) for k in ("weights_bytes", "workspace_bytes", "kv_bytes", "uncertainty_bytes")}
        if any(terms.values()):
            value["memory_terms"] = terms
        return value


def host_environment(extra=None):
    permitted = {
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TMPDIR",
        "SYSTEMROOT",
        "LD_LIBRARY_PATH",
        "DYLD_LIBRARY_PATH",
        "VK_ICD_FILENAMES",
        "GGML_VK_VISIBLE_DEVICES",
        "CUDA_VISIBLE_DEVICES",
        "__NV_PRIME_RENDER_OFFLOAD",
        "__VK_LAYER_NV_optimus",
        "__GLX_VENDOR_LIBRARY_NAME",
        "ROCR_VISIBLE_DEVICES",
        "HIP_VISIBLE_DEVICES",
    }
    return {k: v for k, v in {**os.environ, **(extra or {})}.items() if k in permitted}


class Placements:
    def __init__(self, service):
        self.service = service
        self.docker_facts = None
        # Only existing installations inherit the historical host decision.
        legacy = {
            p["id"] for p in service.local_ai.snapshot["profiles"] if p.get("engine", {}).get("id") == "llama.cpp"
        }
        upgrading = 0 < getattr(service.store, "opened_schema_version", 0) < 28
        if upgrading and any(
            key in legacy and m.get("state") == "ready" and m.get("placement", "host") == "host"
            for key, m in service.local_ai.models.items()
        ):
            with service.store.transaction() as conn:
                rows = [
                    decode(r[0])
                    for r in conn.execute(
                        "SELECT body FROM runtime_placements WHERE engine='llama.cpp' AND scope='engine'"
                    )
                ]
                if not rows:
                    self._insert(
                        conn,
                        {
                            "engine": "llama.cpp",
                            "scope": "engine",
                            "placement": "host",
                            "accelerator": service.local_ai.snapshot["runtime"].get("backend", "cpu").lower(),
                            "risk_tier": "A",
                            "confirmations": [],
                            "engine_version": "b12722",
                            "source": "migration_0_7",
                            "migration_reviewed": False,
                        },
                    )
        self._refresh()

    def _refresh(self):
        with self.service.store.transaction() as conn:
            self.records = tuple(
                decode(r[0]) for r in conn.execute("SELECT body FROM runtime_placements ORDER BY rowid DESC")
            )

    def _insert(self, conn, value):
        saved = {
            "id": new_id(),
            "platform": platform.system().lower() + "-" + platform.machine(),
            "decided_at": time.time(),
            "revoked_at": None,
            **deepcopy(value),
        }
        conn.execute(
            "INSERT INTO runtime_placements VALUES(?,?,?,?)",
            (saved["id"], saved["engine"], saved["scope"], encode(saved)),
        )
        return saved

    def list(self):
        return deepcopy(list(self.records))

    def view(self):
        rows = self.list()
        latest = {}
        for row in rows:
            key = (row["engine"], row["scope"], row["platform"])
            row["superseded_by"] = latest.get(key)
            latest.setdefault(key, row["id"])
        return rows

    def choose(self, engine, value):
        if (
            not isinstance(value, dict)
            or not {"placement", "risk_tier", "confirmations", "engine_version"} <= set(value)
            or set(value)
            - {"placement", "risk_tier", "confirmations", "engine_version", "scope", "accelerator", "builder_image"}
        ):
            raise PythonFailure("invalid_schema", 422, "Review one runtime placement and its confirmations.")
        if (
            value["placement"] not in {"host", "docker"}
            or value["risk_tier"] not in {"A", "B", "C"}
            or type(value["confirmations"]) is not list
            or any(type(c) is not str for c in value["confirmations"])
        ):
            raise PythonFailure("invalid_schema", 422, "Choose Docker or this computer and a valid risk tier.")
        if value.get("builder_image") and (
            value["placement"] != "docker"
            or not isinstance(value["builder_image"], str)
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", value["builder_image"])
        ):
            raise PythonFailure(
                "invalid_schema", 422, "Review an immutable local CUDA builder image ID for Docker placement."
            )
        required = {"host_not_isolated"} if value["placement"] == "host" else set()
        if value["placement"] == "host" and value["risk_tier"] == "C":
            required.add("host_executable_model_code")
        if not required <= set(value["confirmations"]):
            raise PythonFailure(
                "placement_consent_required",
                403,
                "Explicitly accept running this runtime outside Docker and any executable model code.",
            )
        scope = value.get("scope", "engine")
        if (
            not isinstance(scope, str)
            or len(scope) > 200
            or scope != "engine"
            and not scope.startswith(("profile:", "function_version:", "proposal_call:"))
        ):
            raise PythonFailure("invalid_schema", 422, "Choose a runtime or exact profile scope.")
        if (
            not isinstance(engine, str)
            or not 1 <= len(engine) <= 80
            or not isinstance(value["engine_version"], str)
            or not 1 <= len(value["engine_version"]) <= 100
            or value.get("accelerator", "auto") not in {"auto", "cpu", "metal", "cuda", "vulkan"}
        ):
            raise PythonFailure("invalid_schema", 422, "Choose a bounded runtime version and supported accelerator.")
        with self.service.store.transaction() as conn:
            saved = self._insert(
                conn,
                {
                    "engine": engine,
                    "scope": scope,
                    "accelerator": value.get("accelerator", "auto"),
                    "source": "install_dialog",
                    **value,
                },
            )
        self._refresh()
        return saved

    def resolve(self, profile):
        engine = profile["engine"]["id"]
        tier = profile["risk"]["engine_tier"]
        scopes = ("profile:" + profile["id"], "engine")
        values = [
            p
            for p in self.list()
            if p["engine"] == engine
            and p["scope"] in scopes
            and p["platform"] == platform.system().lower() + "-" + platform.machine()
        ]
        for scope in scopes:
            current = next((p for p in values if p["scope"] == scope), None)
            if current:
                return current if current["revoked_at"] is None and current["risk_tier"] == tier else None
        return None

    def preferred(self, profile):
        """Remembered presentation choice; it never grants another runtime access."""
        current = self.resolve(profile)
        if current:
            return current["placement"]
        machine = platform.system().lower() + "-" + platform.machine()
        latest = next(
            (p for p in self.records if p["scope"] == "engine" and p["platform"] == machine and not p["revoked_at"]),
            None,
        )
        return latest["placement"] if latest else None

    def review_revoke(self, entity):
        """Current scope and effects, without granting or stopping anything."""
        current = next((p for p in self.list() if p["id"] == entity), None)
        if current is None:
            raise PythonFailure("missing_entity", 404, "The runtime decision was not found.")
        tasks = getattr(self.service, "task_models", None)
        unfinished = [r for r in tasks.unfinished() if r.get("placement_id") == entity] if tasks else []
        # A previous decision may no longer authorize this profile's current
        # tier, but work already bound to it is still affected by revocation.
        active_profiles = {r["profile_id"] for r in unfinished}
        profiles = []
        for profile in self.service.local_ai.all_profiles():
            if (
                profile["id"] in active_profiles
                or (self.resolve(profile) or {}).get("id") == entity
                or self.service.local_ai.models.get(profile["id"], {}).get("placement_id") == entity
            ):
                profiles.append(
                    {
                        "id": profile["id"],
                        "title": profile["title"],
                        "state": self.service.local_ai.models.get(profile["id"], {}).get("state", "not_downloaded"),
                    }
                )
        runs = [
            {"id": r["id"], "name": r["name"], "task": r["task"], "state": r["state"], "end_confirmed": False}
            for r in unfinished
        ]
        python = getattr(self.service, "local_python", None)
        if current["engine"] == "python" and python:
            runs += [
                {
                    "id": r["id"],
                    "name": r.get("name", "Function"),
                    "task": "function",
                    "state": r["state"],
                    "end_confirmed": False,
                }
                for r in python.list("tasks")
                if r.get("code_placement", {}).get("id") == entity and not r.get("exit_confirmed")
            ]
        setup = getattr(self.service, "task_setup", None)
        installing = (
            setup.current
            if setup
            and setup.current
            and setup.current.get("placement_id") == entity
            and not setup.current.get("end_confirmed")
            else None
        )
        residents = []
        generations = []
        ids = {p["id"] for p in profiles}
        if current["engine"] == "llama.cpp":
            for runtime in self.service.local_ai._members():
                with runtime.lock:
                    if runtime.loaded and runtime.loaded["profile_id"] in ids:
                        residents.append(
                            {
                                "profile_id": runtime.loaded["profile_id"],
                                "state": runtime.loaded.get("state", "loaded"),
                                "busy_slots": sum(bool(s["busy"]) for s in runtime.slots),
                            }
                        )
                    generations += [
                        {"id": r["id"], "profile_id": r["profile_id"], "state": r["state"]}
                        for r in runtime.generations.values()
                        if r["profile_id"] in ids and not r.get("request_end_confirmed")
                    ]
        return {
            "consent": current,
            "profiles": profiles,
            "runs": runs,
            "residents": residents,
            "generations": generations,
            "setup": {"profile_id": installing["profile_id"], "state": installing["state"]} if installing else None,
            "notice": "Revocation blocks new submissions immediately. Active work is stopped; resources stay reserved until runtime END is confirmed. Saved files and results are kept.",
        }

    def revoke(self, entity):
        current = next((p for p in self.list() if p["id"] == entity), None)
        if current is None:
            raise PythonFailure("missing_entity", 404, "The runtime decision was not found.")
        # Revocation fences new submissions before draining current work.
        with self.service.store.transaction() as conn:
            current["revoked_at"] = time.time()
            conn.execute("UPDATE runtime_placements SET body=? WHERE id=?", (encode(current), entity))
        self._refresh()
        tasks = getattr(self.service, "task_models", None)
        if tasks:
            tasks.revoke_placement(entity)
        setup = getattr(self.service, "task_setup", None)
        if (
            setup
            and setup.current
            and setup.current.get("placement_id") == entity
            and not setup.current.get("end_confirmed")
        ):
            setup.cancel()
        if current["engine"] == "python":
            for task in self.service.local_python.list("tasks"):
                if task.get("code_placement", {}).get("id") == entity and not task.get("exit_confirmed"):
                    self.service.local_python.cancel(task["id"])
        if current["engine"] == "llama.cpp":
            self.service.local_ai.revoke_placement(current)
        return current

    def keep_migration(self, entity):
        with self.service.store.transaction() as conn:
            row = conn.execute("SELECT body FROM runtime_placements WHERE id=?", (entity,)).fetchone()
            if not row:
                raise PythonFailure("missing_entity", 404, "The runtime decision was not found.")
            current = decode(row[0])
            current["migration_reviewed"] = True
            conn.execute("UPDATE runtime_placements SET body=? WHERE id=?", (encode(current), entity))
        self._refresh()
        return current

    def docker(self, *, rescan=False):
        if self.docker_facts is None or rescan:
            from spl.daemon.docker_source import pin_engine, DockerSourceError

            try:
                engine = pin_engine()
                info = engine.verify()
                self.docker_facts = {
                    "available": True,
                    "version": info.get("ServerVersion"),
                    "memory_bytes": info.get("MemTotal"),
                    "cpu_count": info.get("NCPU"),
                    "architecture": info.get("Architecture"),
                    "nvidia_runtime": "nvidia" in info.get("Runtimes", {}),
                    "engine_id": info["ID"],
                    "checked_at": time.time(),
                    "gpu_reason": "GPU is not available in Docker on macOS — runs on CPU."
                    if platform.system() == "Darwin"
                    else "Install NVIDIA Container Toolkit, then choose Check again."
                    if "nvidia" not in info.get("Runtimes", {})
                    else None,
                }
            except (DockerSourceError, OSError, ValueError):
                self.docker_facts = {
                    "available": False,
                    "memory_bytes": None,
                    "nvidia_runtime": False,
                    "reason": "Docker isn't running. Start Docker Desktop, then choose Check again.",
                    "checked_at": time.time(),
                }
        return deepcopy(self.docker_facts)
