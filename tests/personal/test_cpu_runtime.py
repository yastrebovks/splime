"""Native CPU overlay preserves published catalog identities and archive boundaries."""

from io import BytesIO
import tarfile
import pytest
from .test_local_python import python_service as python_service
from spl.personal.cpu_runtime import official_cpu_runtime, extract_cpu_runtime
from spl.personal.model_catalog import ModelError


def test_linux_overlay_binds_official_runtime_in_native_consent_only(python_service, monkeypatch):
    import spl.personal.cpu_runtime as runtime

    service = python_service.service
    original = service.models.catalog.current()["digest"]
    monkeypatch.setattr(runtime.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runtime.platform, "machine", lambda: "aarch64")
    selected = next(x for x in service.native_models.catalog() if "0.5B" in x["title"])
    assert selected["downloadable"] and selected["runtime_platform"] == {"os": "Linux", "arch": "aarch64"}
    assert selected["runtime_download_bytes"] == 18944490 and selected["catalog_digest"] != original
    assert service.models.catalog.current()["digest"] == original
    assert official_cpu_runtime()["sources"][0].startswith(
        "https://github.com/ggml-org/llama.cpp/releases/download/b12722/"
    )


def test_linux_cpu_archive_cannot_create_external_alias(tmp_path):
    packed = tmp_path / "runtime.tar.gz"
    with tarfile.open(packed, "w:gz") as tar:
        data = b"not executed"
        member = tarfile.TarInfo("bin/llama-server")
        member.size = len(data)
        tar.addfile(member, BytesIO(data))
        link = tarfile.TarInfo("bin/libllama.so")
        link.type = tarfile.SYMTYPE
        link.linkname = "../outside"
        tar.addfile(link)
    with pytest.raises(ModelError, match="runtime_archive_invalid"):
        extract_cpu_runtime(packed, tmp_path / "out")
    assert not (tmp_path / "outside").exists()


def test_unknown_architecture_never_receives_a_linux_binary(monkeypatch):
    import spl.personal.cpu_runtime as runtime

    monkeypatch.setattr(runtime.platform, "system", lambda: "Linux")
    monkeypatch.setattr(runtime.platform, "machine", lambda: "unsupported")
    assert official_cpu_runtime() is None


def test_backend_specific_extraction_budget_keeps_a_bounded_cpu_default(tmp_path):
    packed = tmp_path / "runtime.tar.gz"
    with tarfile.open(packed, "w:gz") as tar:
        data = b"bin"
        member = tarfile.TarInfo("bin/llama-server")
        member.size = len(data)
        tar.addfile(member, BytesIO(data))
    with pytest.raises(ModelError, match="runtime_archive_invalid"):
        extract_cpu_runtime(packed, tmp_path / "small", max_file_bytes=2)
    assert extract_cpu_runtime(packed, tmp_path / "allowed", max_file_bytes=3, max_total_bytes=3).read_bytes() == b"bin"
