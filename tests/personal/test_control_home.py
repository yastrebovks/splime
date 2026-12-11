"""Only canonical system prefixes may redirect the Personal control home."""

from pathlib import Path
import os
import tempfile
import pytest
from spl.personal.launcher import control_home


def test_system_temporary_prefix_is_canonicalized_once():
    with tempfile.TemporaryDirectory(prefix="splime-home-", dir="/tmp") as raw:
        assert control_home(Path(raw) / "personal") == Path(raw).resolve() / "personal"


def test_user_symlink_is_rejected_with_actionable_component(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "user-link"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink.*user-link.*real directory"):
        control_home(link / "personal")
    assert not (target / "personal").exists()


def test_parent_traversal_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="without '..'"):
        control_home(tmp_path / "one/../two")
