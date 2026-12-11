"""The production atomic-exchange pattern verifies exact Console payloads first."""

import hashlib
import io
import json
import tarfile

import pytest
from tools.deploy_console_release import unpack


def archive(tmp_path, extra=None, corrupt=False):
    files = {
        "build.json": json.dumps(
            {"version": "0.6.0", "release_id": "splime-0.6.0", "source": {"ref": "v0.6.0"}, "evidence_state": "built"}
        ).encode(),
        "app.js": b'console.log("release")',
    }
    manifest = {
        "schema_version": 3,
        "release_id": "splime-0.6.0",
        "assets": {"./" + name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }
    files["static-integrity.json"] = json.dumps(manifest).encode()
    if corrupt:
        files["app.js"] = b"tampered"
    if extra:
        files[extra] = b"unexpected"
    path = tmp_path / "console.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo("splime-console-0.6.0/" + name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def test_verified_archive_needs_no_deployment_or_root(tmp_path):
    path, sha = archive(tmp_path)
    stage = unpack(path, sha, tmp_path / "stage", "0.6.0")
    assert (stage / "app.js").read_bytes() == b'console.log("release")'


@pytest.mark.parametrize("extra", ["unexpected.js", "../outside"])
def test_archive_cannot_add_unreviewed_or_escaping_files(tmp_path, extra):
    path, sha = archive(tmp_path, extra=extra)
    with pytest.raises(ValueError):
        unpack(path, sha, tmp_path / "stage", "0.6.0")
    assert not (tmp_path / "outside").exists()


def test_payload_and_archive_hashes_are_independently_required(tmp_path):
    path, sha = archive(tmp_path, corrupt=True)
    with pytest.raises(ValueError, match="archive checksum"):
        unpack(path, "0" * 64, tmp_path / "first", "0.6.0")
    with pytest.raises(ValueError, match="asset checksum"):
        unpack(path, sha, tmp_path / "second", "0.6.0")
