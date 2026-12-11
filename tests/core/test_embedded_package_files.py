"""Package-manager hardlinks are regular inputs; path changes remain unsafe."""

import os
from pathlib import Path
import pytest
import spl.embedded as embedded
from spl.daemon_client import ClientError


def test_package_manager_hardlink_is_read_without_requiring_unique_inode(tmp_path):
    cached = tmp_path / "cached.py"
    cached.write_bytes(b"print(42)\n")
    installed = tmp_path / "installed.py"
    os.link(cached, installed)
    assert installed.stat().st_nlink == 2
    assert embedded._read_bounded_regular(installed, maximum=100, label="package file") == cached.read_bytes()


def test_package_file_symlink_is_rejected(tmp_path):
    real = tmp_path / "real"
    real.write_bytes(b"code")
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(ClientError, match="public_artifact_unsafe"):
        embedded._read_bounded_regular(link, maximum=100, label="package file")


def test_package_file_change_during_read_is_rejected(tmp_path, monkeypatch):
    file = tmp_path / "installed.py"
    file.write_bytes(b"print(42)\n")
    read = os.read
    changed = False

    def mutate(fd, size):
        nonlocal changed
        chunk = read(fd, size)
        if not changed:
            changed = True
            file.write_bytes(b"print(43)\n")
        return chunk

    monkeypatch.setattr(embedded.os, "read", mutate)
    with pytest.raises(ClientError, match="changed while it was read"):
        embedded._read_bounded_regular(file, maximum=100, label="package file")


def test_same_size_change_is_rejected_even_with_identical_file_timestamps(tmp_path, monkeypatch):
    from types import SimpleNamespace

    file = tmp_path / "installed.py"
    file.write_bytes(b"print(42)\n")
    stamp = file.stat()
    real_lstat = Path.lstat
    real_fstat = os.fstat
    real_read = os.read

    def frozen(st):
        values = {name: getattr(st, name) for name in dir(st) if name.startswith("st_")}
        values.update(st_mtime_ns=stamp.st_mtime_ns, st_ctime_ns=stamp.st_ctime_ns)
        return SimpleNamespace(**values)

    monkeypatch.setattr(Path, "lstat", lambda p, **kw: frozen(real_lstat(p, **kw)))
    monkeypatch.setattr(embedded.os, "fstat", lambda fd: frozen(real_fstat(fd)))
    changed = False

    def mutate(fd, size):
        nonlocal changed
        chunk = real_read(fd, size)
        if not changed:
            changed = True
            file.write_bytes(b"print(43)\n")
        return chunk

    monkeypatch.setattr(embedded.os, "read", mutate)
    with pytest.raises(ClientError, match="changed while it was read"):
        embedded._read_bounded_regular(file, maximum=100, label="package file")
