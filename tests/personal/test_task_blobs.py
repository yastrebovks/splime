import hashlib
from types import SimpleNamespace
import pytest
from spl.personal.model_blobs import ModelBlobs
from spl.personal.native_artifacts import NativeArtifacts
from spl.personal.local_python.service import PythonFailure


def service(store, cache, component, namespace):
    class Owner(NativeArtifacts):
        def all_profiles(self):
            return [{"id": "fixture", "components": [component]}]

        def profile(self, entity):
            assert entity == "fixture"
            return self.all_profiles()[0]

    owner = Owner()
    owner.cache = cache
    owner.models = {}
    return SimpleNamespace(local_ai=owner, store=SimpleNamespace(owner_id=namespace, transaction=store.transaction))


def test_shared_component_survives_removal_from_other_home(store, tmp_path):
    raw = b"component data"
    sha = hashlib.sha256(raw).hexdigest()
    c = {"role": "encoder", "format": "onnx", "bytes": len(raw), "sha256": sha}
    cache = tmp_path / "cache"
    cache.mkdir()
    source = cache / (sha + ".onnx")
    source.write_bytes(raw)
    first = ModelBlobs(service(store, cache, c, "first"))
    second = ModelBlobs(service(store, cache, c, "second"))
    a = first.adopt("fixture", c, source)
    b = second.adopt("fixture", c, source)
    assert a == b and a.stat().st_ino == source.stat().st_ino
    assert first.plan("fixture")[0]["reason"] == "Kept: shared with fixture"
    removed, kept = first.release("fixture")
    assert removed == 0 and kept and b.read_bytes() == raw
    assert second.release("fixture") == (len(raw), []) and not b.exists() and not source.exists()


def test_corrupt_migration_never_publishes_shared_bytes(store, tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    source = cache / "old"
    source.write_bytes(b"changed")
    c = {"role": "weights", "format": "gguf", "bytes": 7, "sha256": "a" * 64}
    blobs = ModelBlobs(service(store, cache, c, "first"))
    with pytest.raises(PythonFailure):
        blobs.adopt("fixture", c, source)
    assert not (blobs.root / c["sha256"]).exists() and source.read_bytes() == b"changed"


def test_legacy_ready_model_is_linked_without_registering_missing_optional_role(store, tmp_path):
    raw = b"legacy verified weights"
    sha = hashlib.sha256(raw).hexdigest()
    component = {"role": "weights", "format": "gguf", "bytes": len(raw), "sha256": sha}
    cache = tmp_path / "cache"
    cache.mkdir()
    source = cache / (sha + ".gguf")
    source.write_bytes(raw)
    svc = service(store, cache, component, "migration")
    projector = {**component, "role": "projector", "optional": True, "sha256": "b" * 64}
    svc.local_ai.all_profiles = lambda: [{"id": "fixture", "components": [component, projector]}]
    svc.local_ai.models = {"fixture": {"state": "ready", "hash_verified": True, "model_path": str(source)}}
    blobs = ModelBlobs(svc)
    assert (blobs.root / sha).stat().st_ino == source.stat().st_ino
    with blobs.ledger() as saved:
        assert set(saved) == {sha}
    with store.transaction() as conn:
        assert tuple(conn.execute("SELECT sha256,profile_id,role FROM model_blob_refs").fetchone()) == (
            sha,
            "fixture",
            "weights",
        )


def test_corrupt_legacy_installation_requires_setup_without_breaking_startup(store, tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    component = {"role": "weights", "format": "gguf", "bytes": 7, "sha256": "a" * 64}
    (cache / ("a" * 64 + ".gguf")).write_bytes(b"changed")
    svc = service(store, cache, component, "corrupt")
    svc.local_ai.root = tmp_path / "state"
    svc.local_ai.root.mkdir()
    svc.local_ai.models = {"fixture": {"state": "ready", "hash_verified": True}}
    blobs = ModelBlobs(svc)
    assert not (blobs.root / component["sha256"]).exists()
    assert svc.local_ai.models["fixture"]["state"] == "needs_setup"
    assert not svc.local_ai.models["fixture"]["hash_verified"]
