"""Existing exact Core registry adapter, with data-only safe browser projection."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from spl.daemon.store import RegistryStore
from .validation import validate


class LocalRegistry:
    def __init__(self, home: Path):
        self.store = RegistryStore(home)
        self.store._storage.managed_no_interpreter_probes = True

    def exists(self, version_id: str) -> bool:
        validate("core_object_version_id", version_id)
        return self.store.object_version_exists(version_id)

    def plans(self) -> list[dict[str, Any]]:
        result = []
        objects = self.store.list_objects()
        for obj in objects.values():
            for version in self.store.list_object_versions(obj["id"]):
                result.append(
                    {"id": version["version_id"], "label": str(obj["name"]), "kind": obj.get("kind", "function")}
                )
                if len(result) >= 100:
                    return result
        return result

    def close(self) -> None:
        self.store.close()
