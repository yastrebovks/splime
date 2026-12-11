"""Installed immutable package files and private control files have different contracts."""

import hashlib
from importlib import metadata
import json
import os
import pytest
from spl.personal import mcp_wrapper14 as wrapper
from spl.personal.dispatch_process import read_bytes
from spl.personal.errors import PersonalError


def test_hardlinked_installed_component_keeps_exact_digest_checks(tmp_path, monkeypatch):
    package = tmp_path / "installed" / "spl"
    canonical = tmp_path / "canonical"
    files = {}
    for relative in wrapper.COMPONENT_FILES:
        source = canonical / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        raw = ("# fixture " + relative + "\n").encode()
        source.write_bytes(raw)
        installed = package / relative
        installed.parent.mkdir(parents=True, exist_ok=True)
        os.link(source, installed)
        files[relative] = hashlib.sha256(raw).hexdigest()
    manifest = dict(
        schema_version=1, sdk_version=metadata.version("splime"), protocol_version="2025-11-25", files=files
    )
    source = canonical / "manifest.json"
    source.write_text(json.dumps(manifest))
    os.link(source, package / "personal/mcp14-component.json")
    monkeypatch.setattr(wrapper, "__file__", str(package / "personal/mcp_wrapper14.py"))
    assert len(wrapper.verify_component()["digest"]) == 64
    with pytest.raises(PersonalError):
        read_bytes(package / "personal/mcp14-component.json")
    (canonical / "personal/launcher.py").write_bytes(b"changed source")
    with pytest.raises(PersonalError, match="pin_missing"):
        wrapper.verify_component()


def test_package_component_never_follows_a_symlink(tmp_path):
    source = tmp_path / "source"
    source.write_bytes(b"package bytes")
    link = tmp_path / "link"
    link.symlink_to(source)
    with pytest.raises(PersonalError, match="pin_missing"):
        wrapper._component_bytes(link, 128)
