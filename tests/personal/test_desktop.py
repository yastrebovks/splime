"""Desktop ownership and exact stable interpreter; no system directories."""

import os
import sys
import json
from pathlib import Path
import pytest
from spl.personal.desktop import install, uninstall, set_autostart, paths, handoff, running, quit_personal


def test_stable_interpreter_required_and_uninstall_preserves_unrelated(tmp_path):
    unstable = tmp_path / ".cache/uv/archive-v0/python"
    unstable.parent.mkdir(parents=True)
    unstable.touch()
    with pytest.raises(ValueError, match="Temporary"):
        install(tmp_path / "personal", user_home=tmp_path, python=str(unstable))
    for system in ["Linux", "Darwin"]:
        result = install(tmp_path / "personal", user_home=tmp_path, system=system)
        assert not result["autostart"]
        set_autostart(tmp_path / "personal", True, user_home=tmp_path, system=system)
        assert paths(tmp_path / "personal", tmp_path, system)[2].is_file()
        extra = Path(result["entrypoint"]).parent / "owner-file"
        extra.write_text("keep")
        uninstall(tmp_path / "personal", user_home=tmp_path, system=system)
        assert extra.read_text() == "keep"
        assert not paths(tmp_path / "personal", tmp_path, system)[2].exists()


def test_launcher_starts_once_and_quits_only_after_owned_end(tmp_path, monkeypatch):
    monkeypatch.setenv("SPL_DAEMON_SECRET_BACKEND", "file")
    home = tmp_path / "personal"
    try:
        first = handoff(home)
        a = running(home)
        second = handoff(home)
        b = running(home)
        from urllib.parse import urlsplit, unquote

        assert (
            first != second
            and urlsplit(first).scheme == "file"
            and not urlsplit(first).query
            and not urlsplit(first).fragment
        )
        page = Path(unquote(urlsplit(first).path))
        assert page.stat().st_mode & 0o077 == 0
        text = page.read_text()
        assert 'method="post"' in text and "/bootstrap/launcher" in text
        assert a["generation"] == b["generation"] and a["origin"] == b["origin"]
        # Detached logs never contain the bootstrap code.
        import re

        ticket = re.search(r'name="ticket" value="([^"]+)"', text)[1]
        assert ticket not in (home / "personal.log").read_text()
        quit_personal(home)
        assert running(home) is None
    finally:
        if running(home):
            quit_personal(home)


def test_control_rpc_never_changes_embedding_cwd(tmp_path, monkeypatch):
    from spl.personal.desktop import handoff, running, quit_personal

    monkeypatch.setenv("SPL_DAEMON_SECRET_BACKEND", "file")
    original = Path.cwd()
    home = tmp_path / "personal"
    try:
        handoff(home)
        assert Path.cwd() == original
        assert running(home)
    finally:
        if running(home):
            quit_personal(home)
        os.chdir(original)


def test_desktop_writer_refuses_hardlink_before_modifying_owner_file(tmp_path):
    from spl.personal.desktop import _write

    source = tmp_path / "owner"
    source.write_text("keep this data")
    linked = tmp_path / "launcher"
    os.link(source, linked)
    with pytest.raises(ValueError):
        _write(linked, b"new")
    assert source.read_text() == "keep this data"


def test_generated_launcher_forwards_background_flag(tmp_path):
    result = install(tmp_path / "personal", user_home=tmp_path)
    assert '"$@"' in Path(result["entrypoint"]).read_text()
    uninstall(tmp_path / "personal", user_home=tmp_path)


@pytest.mark.parametrize(
    "receipt",
    [
        None,
        {"generation": "other", "end_confirmed": True},
        {"generation": "fixture-generation", "end_confirmed": False},
    ],
)
def test_quit_requires_generation_bound_clean_shutdown_receipt(tmp_path, monkeypatch, receipt):
    from spl.personal import desktop_control

    home = tmp_path / "personal"
    home.mkdir(mode=0o700)
    (home / "control.lock").write_bytes(b"")
    if receipt is not None:
        file = home / "desktop-shutdown.json"
        file.write_text(json.dumps(receipt))
        file.chmod(0o600)
    monkeypatch.setattr(desktop_control, "rpc", lambda *args: {"generation": "fixture-generation", "stopping": True})
    with pytest.raises(RuntimeError, match="END"):
        quit_personal(home, seconds=0.1)


@pytest.mark.parametrize("available", ["AyatanaAppIndicator3", "AppIndicator3", None])
def test_linux_tray_recognizes_both_supported_indicator_namespaces(available):
    from spl.personal.tray import indicator_namespace

    class GI:
        def require_version(self, name, version):
            if name != available:
                raise ValueError("not available")

    assert indicator_namespace(GI()) == available


def test_missing_webview_backend_falls_back_silently(monkeypatch, caplog):
    import logging
    from types import SimpleNamespace
    from spl.personal import desktop

    class WebViewException(Exception):
        pass

    logger = logging.getLogger("pywebview")
    disabled = logger.disabled

    def unavailable():
        logger.error("No graphical backend available")
        raise WebViewException("No graphical backend available")

    monkeypatch.setitem(
        sys.modules,
        "webview",
        SimpleNamespace(WebViewException=WebViewException, create_window=lambda *a, **kw: None, start=unavailable),
    )
    opened = []
    monkeypatch.setattr(desktop.webbrowser, "open", opened.append)
    desktop.open_window("http://127.0.0.1:1234/")
    assert opened == ["http://127.0.0.1:1234/"]
    assert logger.disabled == disabled
    assert not any(r.name == "pywebview" for r in caplog.records)


def test_quiet_second_launch_never_prints_a_bootstrap_code(tmp_path, monkeypatch):
    import re
    import subprocess

    monkeypatch.setenv("SPL_DAEMON_SECRET_BACKEND", "file")
    home = tmp_path / "personal"
    try:
        handoff(home)
        reply = subprocess.run(
            [sys.executable, "-m", "spl.personal.launcher", "serve", "--home", str(home), "--quiet"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert reply.returncode == 0
        leaked = bool(re.search(r"\b[0-9]{8}\b", reply.stdout))
        assert not leaked, "Quiet duplicate launch exposed a bootstrap code (value withheld)"
    finally:
        if running(home):
            quit_personal(home)
