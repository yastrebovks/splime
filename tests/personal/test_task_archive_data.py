import hashlib
import zipfile
from threading import Event
import pytest
from spl.personal.task_setup import TaskSetup
from spl.personal.model_catalog import ModelError


def test_locked_task_publishers_keep_the_same_https_and_public_address_policy():
    from spl.personal.task_setup import TaskArtifactTransport
    from spl.personal.model_transport import HTTPTransport

    transport = TaskArtifactTransport()
    assert (
        transport.validate_url("https://files.pythonhosted.org/packages/fixed/model.whl")[1] == "files.pythonhosted.org"
    )
    assert transport.validate_url("https://alphacephei.com/vosk/models/fixed.zip")[1] == "alphacephei.com"
    for url in (
        "http://files.pythonhosted.org/package",
        "https://files.pythonhosted.org.evil.test/package",
        "https://127.0.0.1/package",
        "https://user:password@alphacephei.com/package",
    ):
        with pytest.raises(ModelError):
            transport.validate_url(url)
    with pytest.raises(ModelError):
        HTTPTransport().validate_url("https://files.pythonhosted.org/packages/fixed/model.whl")


@pytest.mark.parametrize("bad", [False, True])
def test_pinned_zip_data_extracts_only_the_named_regular_component(tmp_path, bad):
    raw = b"fixed model metadata"
    archive = tmp_path / "model.zip"
    target = tmp_path / "component.data"
    with zipfile.ZipFile(archive, "w") as z:
        info = zipfile.ZipInfo("bundle/config.json")
        if bad:
            info.create_system = 3
            info.external_attr = 0o120777 << 16
        z.writestr(info, raw)
        z.writestr("../outside", "never extracted")
    component = {
        "name": "config.json",
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "format": "data",
        "archive_member": {
            "path": "bundle/config.json",
            "archive": {
                "format": "zip",
                "bytes": archive.stat().st_size,
                "sha256": "a" * 64,
                "url": "https://example.test/fixed.zip",
            },
        },
    }
    setup = object.__new__(TaskSetup)
    setup.cancel_download = Event()
    setup._artifact = lambda _: target
    setup._state = lambda **kw: None
    setup._fetch = lambda _: archive
    if bad:
        with pytest.raises(ModelError):
            setup.component(component)
        assert not target.exists()
    else:
        assert setup.component(component) == target and target.read_bytes() == raw
    assert not (tmp_path / "outside").exists()


def test_tts_distribution_never_overwrites_an_existing_asr_engine(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    import spl.personal.task_setup as module

    setup = object.__new__(TaskSetup)
    setup.cache = tmp_path
    setup.owner = SimpleNamespace()
    setup.pins = {"sherpa-onnx": {"artifacts": {}, "tts_artifacts": {"Darwin-arm64": {"sha256": "f" * 64}}}}
    root = tmp_path / "task-engines/sherpa-onnx/v2.0.3"
    old = root / "asr/bin"
    old.mkdir(parents=True)
    (old / "sherpa-onnx-offline-speaker-diarization").write_text("existing ASR")
    (old / "sherpa-onnx-offline-tts").write_text("wrong distribution")
    (root / "ready.json").write_text(
        json.dumps({"binary": str(old / "sherpa-onnx-offline-speaker-diarization"), "artifact": {"sha256": "a" * 64}})
    )
    monkeypatch.setattr(module.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(module.platform, "machine", lambda: "arm64")
    extracted = []

    def unpack(packed, target):
        extracted.append(target)
        target.mkdir(parents=True)
        (target / "sherpa-onnx-offline-tts").write_text("full TTS distribution")

    monkeypatch.setattr(module, "unpack", unpack)
    setup._fetch = lambda _: tmp_path / "verified.tar.bz2"
    profile = {"engine": {"id": "sherpa-onnx", "min_release": "v2.0.3"}, "tasks": {"tts.speak": {}}}
    binary, sha = setup._engine(profile, {"placement": "host"})
    assert sha == "f" * 64 and "tts-ffffffffffffffff" in binary
    assert (old / "sherpa-onnx-offline-tts").read_text() == "wrong distribution"
    assert setup._engine(profile, {"placement": "host"}) == (binary, sha) and len(extracted) == 1
