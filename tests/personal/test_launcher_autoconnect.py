"""Owner-granted bootstrap, durable sessions and default/background CLI contract."""

import asyncio
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit, unquote
import pytest
from spl.personal.local_auth import LocalAuth, LocalFailure
from spl.personal.validation import new_id
from spl.personal.control import create_local_app
from spl.personal import launcher, desktop
from spl.personal.browser_bootstrap import handoff
from .test_local_control import local as local


def auth(home=None, installation=None):
    return LocalAuth(installation or new_id(), new_id(), "http://127.0.0.1:18903", home=home)


def test_durable_granted_session_rotation_and_logout(tmp_path):
    a = auth(tmp_path)
    token, s = a.exchange_ticket(a.issue_ticket(), a.installation, a.generation)
    saved = (tmp_path / "local-sessions.json").read_text()
    assert (
        token not in saved and a._key(token) in saved and (tmp_path / "local-sessions.json").stat().st_mode & 0o077 == 0
    )
    b = auth(tmp_path, a.installation)
    assert b.generation != a.generation and b.session(token).csrf == s.csrf
    fresh, _ = b.rotate(token)
    c = auth(tmp_path, a.installation)
    with pytest.raises(LocalFailure):
        c.session(token)
    assert c.session(fresh)
    c.logout(token)
    with pytest.raises(LocalFailure):
        auth(tmp_path, a.installation).session(fresh)
    with pytest.raises(RuntimeError, match="unsafe_local_sessions"):
        auth(tmp_path)


@pytest.mark.parametrize("bad", ["symlink", "hardlink", "mode"])
def test_session_file_safety(tmp_path, bad):
    a = auth(tmp_path)
    token, _ = a.exchange_ticket(a.issue_ticket(), a.installation, a.generation)
    path = tmp_path / "local-sessions.json"
    saved = path.read_bytes()
    if bad == "mode":
        path.chmod(0o644)
    else:
        path.rename(tmp_path / "kept")
        if bad == "symlink":
            path.symlink_to(tmp_path / "kept")
        else:
            os.link(tmp_path / "kept", path)
    with pytest.raises((OSError, RuntimeError)):
        auth(tmp_path, a.installation)
    assert path.read_bytes() == saved


def test_file_handoff_has_no_url_credentials_and_is_consumed(tmp_path):
    home = tmp_path / "My Personal · test"
    home.mkdir(mode=0o700)
    a = auth()
    url = handoff(home, a)
    parts = urlsplit(url)
    assert parts.scheme == "file" and not parts.query and not parts.fragment
    assert "%20" in url
    path = Path(unquote(parts.path))
    assert path.stat().st_mode & 0o077 == 0
    page = path.read_text()
    ticket = re.search(r'name="ticket" value="([^"]+)"', page)[1]
    assert len(ticket) >= 43 and ticket not in url and "document.forms[0].submit()" in page
    a.exchange_ticket(ticket, a.installation, a.generation)
    assert not path.exists()
    with pytest.raises(LocalFailure):
        a.exchange_ticket(ticket, a.installation, a.generation)


@pytest.mark.asyncio
async def test_bootstrap_does_not_make_private_api_anonymous(local):
    service, a, _, app = local
    client = app.test_client()
    headers = {"Host": "127.0.0.1:18903", "Origin": a.origin}
    assert (await client.get("/personal/v1/tasks", headers=headers)).status_code == 401
    assert (
        await client.post(
            "/personal/v1/bootstrap/launcher",
            headers=headers,
            json={"ticket": "unknown", "installation_id": a.installation, "generation": a.generation},
        )
    ).status_code == 401
    assert (await client.get("/personal/v1/session", headers=headers)).status_code == 401
    grant = {"ticket": a.issue_ticket(), "installation_id": a.installation, "generation": a.generation}
    response = await client.post("/personal/v1/bootstrap/launcher", headers=headers, json=grant)
    assert response.status_code == 200
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Path=/personal/v1" in cookie
    session = (await response.get_json())["data"]
    assert (await client.get("/personal/v1/session", headers=headers)).status_code == 200
    for changes in [
        {"Origin": "null"},
        {"Origin": "http://evil.test"},
        {"Host": "127.0.0.1:18904"},
        {"X-CSRF-Token": "wrong"},
        {"X-SPL-Generation": "old"},
        {"X-Forwarded-Host": "127.0.0.1:18903"},
    ]:
        valid = {**headers, "X-CSRF-Token": session["csrf"], "X-SPL-Generation": a.generation}
        assert (
            await client.post(
                "/personal/v1/drafts",
                headers={**valid, **changes},
                json={"id": None, "expected_revision": 0, "text": "denied", "core_version_id": None},
            )
        ).status_code == 403
    assert not service.drafts()
    foreign = auth()
    other = create_local_app(service, foreign).test_client()
    other.set_cookie("localhost", cookie.split("=")[0], cookie.split("=", 1)[1].split(";")[0])
    assert (await other.get("/personal/v1/session", headers={"Host": "127.0.0.1:18903"})).status_code == 401


@pytest.mark.asyncio
async def test_local_session_revocation_does_not_require_foreign_resource_authority(local):
    service, a, _, app = local
    client = app.test_client()
    headers = {"Host": "127.0.0.1:18903", "Origin": a.origin}
    response = await client.post(
        "/personal/v1/bootstrap/launcher",
        headers=headers,
        json={"ticket": a.issue_ticket(), "installation_id": a.installation, "generation": a.generation},
    )
    session = (await response.get_json())["data"]
    service.boundary.bound = False
    result = await client.delete(
        "/personal/v1/session", headers={**headers, "X-CSRF-Token": session["csrf"], "X-SPL-Generation": a.generation}
    )
    assert result.status_code == 200
    assert (await client.get("/personal/v1/session", headers=headers)).status_code == 401


@pytest.mark.asyncio
async def test_file_post_requires_ticket_and_narrow_origin_exception(local):
    _, a, _, app = local
    client = app.test_client()
    fields = {"ticket": a.issue_ticket(), "installation_id": a.installation, "generation": a.generation}
    headers = {
        "Host": "127.0.0.1:18903",
        "Origin": "null",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "cross-site",
    }
    for changes in [
        {"Origin": "http://evil.test"},
        {"Host": "localhost:18903"},
        {"Sec-Fetch-Mode": "cors"},
        {"X-Forwarded-For": "127.0.0.1"},
    ]:
        assert (
            await client.post("/personal/v1/bootstrap/launcher", headers={**headers, **changes}, form=fields)
        ).status_code == 403
    assert (
        await client.post("/personal/v1/bootstrap/launcher", headers=headers, form={**fields, "ticket": "unknown"})
    ).status_code == 401
    result = await client.post("/personal/v1/bootstrap/launcher", headers=headers, form=fields)
    assert result.status_code == 200 and "/assets/local/launcher-complete.js" in (await result.get_data()).decode()
    assert fields["ticket"] not in (await result.get_data()).decode() and "Location" not in result.headers
    script = await client.get(
        "/assets/local/launcher-complete.js", headers={"Host": "127.0.0.1:18903", "Sec-Fetch-Site": "same-origin"}
    )
    assert script.status_code == 200 and "location.replace('/#home')" in (await script.get_data()).decode()
    assert (await client.post("/personal/v1/bootstrap/launcher", headers=headers, form=fields)).status_code == 401


@pytest.mark.asyncio
async def test_http_cookie_survives_restart_but_wrong_generation_cannot_mutate(local):
    service, _, _, _ = local
    a = auth(service.store.home)
    app = create_local_app(service, a)
    client = app.test_client()
    headers = {"Host": "127.0.0.1:18903", "Origin": a.origin}
    response = await client.post(
        "/personal/v1/bootstrap/launcher",
        headers=headers,
        json={"ticket": a.issue_ticket(), "installation_id": a.installation, "generation": a.generation},
    )
    cookie = response.headers["Set-Cookie"]
    session = (await response.get_json())["data"]
    b = auth(service.store.home, a.installation)
    restarted = create_local_app(service, b).test_client()
    restarted.set_cookie("localhost", cookie.split("=")[0], cookie.split("=", 1)[1].split(";")[0])
    result = await restarted.get("/personal/v1/session", headers=headers)
    assert result.status_code == 200 and (await result.get_json())["data"]["generation"] == b.generation
    assert (
        await restarted.post(
            "/personal/v1/drafts",
            headers={**headers, "X-CSRF-Token": session["csrf"], "X-SPL-Generation": a.generation},
            json={},
        )
    ).status_code == 403
    assert not service.drafts()


@pytest.mark.parametrize(
    "args,opens", [([], True), (["--no-browser"], False), (["open"], True), (["serve", "--browser"], None)]
)
def test_cli_default_home_and_background_contract(tmp_path, monkeypatch, args, opens):
    calls = []
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        desktop,
        "ensure_running",
        lambda home, **kw: calls.append(("ensure", home, kw)) or {"origin": "http://127.0.0.1:18903"},
    )
    monkeypatch.setattr(
        desktop, "handoff", lambda home: calls.append(("handoff", home)) or "file:///private/launcher.html"
    )
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: calls.append(("browser", url)))
    if opens is None:

        async def run(home, port, reserve, browser, *rest):
            calls.append(("serve", home, browser))

        monkeypatch.setattr(launcher, "_run", run)
    monkeypatch.setattr(sys, "argv", ["splime-personal", *args])
    launcher.main()
    assert calls[0][1] == tmp_path / "splime-personal"
    if opens is None:
        assert calls[0][0] == "serve" and calls[0][2]
    else:
        assert bool([c for c in calls if c[0] == "browser"]) is opens


def test_explicit_home_overrides_default_and_desktop_uses_same_default(tmp_path, monkeypatch):
    from spl.personal.home import default_home

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    seen = []
    monkeypatch.setattr(
        desktop, "ensure_running", lambda home, **kw: seen.append(home) or {"origin": "http://127.0.0.1:18903"}
    )
    monkeypatch.setattr(desktop, "start_tray", lambda home: None)
    desktop.main(["launch", "--background"])
    assert seen == [default_home()]
    monkeypatch.setattr(sys, "argv", ["splime-personal", "--home", str(tmp_path / "My Personal"), "--no-browser"])
    launcher.main()
    assert seen[-1] == tmp_path / "My Personal"


def test_ordinary_interface_contains_no_code_form_or_signout():
    root = Path(__file__).parents[2] / "src/spl/personal/console/local"
    source = (root / "app.js").read_text()
    assert "bootstrap-code" not in source and ">Sign out<" not in source and ">Sign in<" not in source
    assert "recoverSession" in source and "Opening Personal" in source


def test_host_binding_is_per_new_home_and_retains_legacy_and_explicit_roots(tmp_path, monkeypatch):
    from spl.personal.launcher_host import binding
    from spl.daemon.host_resources import root_path

    monkeypatch.delenv("SPL_PERSONAL_HOST_ROOT", raising=False)
    a = tmp_path / "new A"
    b = tmp_path / "new B"
    legacy = tmp_path / "legacy"
    explicit = tmp_path / "explicit"
    for home in (a, b, legacy, explicit):
        home.mkdir(mode=0o700)
    assert binding(a, new_home=True) == str(a / "host-authority")
    assert binding(b, new_home=True) == str(b / "host-authority")
    assert binding(legacy, new_home=False) == str(root_path())
    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(tmp_path / "chosen"))
    assert binding(explicit, new_home=False) == str(tmp_path / "chosen")
    monkeypatch.delenv("SPL_PERSONAL_HOST_ROOT")
    assert binding(explicit, new_home=False) == str(tmp_path / "chosen")
    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(tmp_path / "other"))
    with pytest.raises(RuntimeError, match="another host authority"):
        binding(explicit, new_home=False)


def test_missing_personal_home_has_a_short_mcp_error_without_codes(tmp_path):
    import subprocess

    result = subprocess.run(
        [sys.executable, "-m", "spl.personal.registry_mcp", "--home", str(tmp_path / "not running")],
        input="",
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1 and not result.stdout
    assert (
        result.stderr.strip()
        == "splime-functions: Start Personal for the selected home, then reconnect the MCP client."
    )
    assert "Traceback" not in result.stderr
