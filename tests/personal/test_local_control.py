"""Stage03 actual registry/storage/HTTP, synthetic text and accelerated clock."""

import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from spl.daemon.store import RegistryStore
from spl.personal import new_id
from spl.personal.control import create_local_app
from spl.personal.local_auth import LocalAuth, LocalFailure
from spl.personal.local_service import LocalService


@pytest.fixture
def local(tmp_path):
    home = tmp_path / "local"
    with RegistryStore(home / "core") as reg:
        reg.register_env("test", sys.executable)
        version = reg.register_object(
            "local_constant",
            "local_constant",
            "test",
            yaml_text="- !DFunction\n  name: local_constant\n  inputs: []\n  outputs:\n  - name: default\n    type: int\n  body: return 17\n",
        )
        core = version["version_id"]
        assert reg.list_runs() == []
    ids = tuple(new_id() for _ in range(3))
    service = LocalService(home, ids, reserve_bytes=0)
    auth = LocalAuth(ids[0], new_id(), "http://127.0.0.1:18903")
    yield service, auth, core, create_local_app(service, auth)
    service.close()


@pytest.mark.parametrize("duration,probe_each", [(1800, False), (43200, True)])
def test_local_session_has_no_time_expiry(duration, probe_each):
    now = [0.0]
    auth = LocalAuth(new_id(), new_id(), "http://127.0.0.1:18903", clock=lambda: now[0])
    token, _ = auth.exchange(auth.issue_code(), auth.installation, auth.generation)
    if probe_each:
        for step in range(1, duration, 1000):
            now[0] = step
            auth.session(token)
    now[0] = duration
    assert auth.session(token)
    auth.revoke(token)
    with pytest.raises(LocalFailure) as error:
        auth.session(token)
    assert error.value.code == "session_expired"


def test_code_parallel_single_use_and_binding():
    auth = LocalAuth(new_id(), new_id(), "http://127.0.0.1:18903")
    code = auth.issue_code()

    def exchange(_):
        try:
            auth.exchange(code, auth.installation, auth.generation)
            return "accepted"
        except LocalFailure:
            return "refused"

    with ThreadPoolExecutor(4) as pool:
        out = list(pool.map(exchange, range(4)))
    assert out.count("accepted") == 1


async def login(app, auth):
    client = app.test_client()
    response = await client.post(
        "/personal/v1/bootstrap/exchange",
        headers={"Host": "127.0.0.1:18903", "Origin": auth.origin},
        json={"code": auth.issue_code(), "installation_id": auth.installation, "generation": auth.generation},
    )
    assert response.status_code == 200
    headers = response.headers.getlist("Set-Cookie")
    assert "HttpOnly" in headers[0] and "SameSite=Strict" in headers[0] and "Path=/personal/v1" in headers[0]
    session = (await response.get_json())["data"]
    return client, {
        "Host": "127.0.0.1:18903",
        "Origin": auth.origin,
        "X-CSRF-Token": session["csrf"],
        "X-SPL-Generation": auth.generation,
    }


@pytest.mark.asyncio
async def test_real_registry_http_admission_reopen_matching_settlement(local):
    service, auth, core, app = local
    client, headers = await login(app, auth)
    value = await client.post(
        "/personal/v1/drafts",
        headers=headers,
        json={"id": None, "expected_revision": 0, "text": "SYNTHETIC queued request", "core_version_id": core},
    )
    assert value.status_code == 200
    saved = (await value.get_json())["data"]
    body = {
        "request_key": new_id(),
        "request_digest": saved["request_digest"],
        "draft_id": saved["draft"]["id"],
        "draft_revision": 1,
        "core_version_id": core,
        "summary_digest": saved["summary"]["summary_digest"],
    }
    posted = await client.post("/personal/v1/intents", headers=headers, json=body)
    assert posted.status_code == 200
    out = (await posted.get_json())["data"]["outcome"]
    accepted = await client.post(
        f"/personal/v1/operations/{out['operation_key']}/admit", headers=headers, json={"digest": out["request_digest"]}
    )
    assert accepted.status_code == 200
    actual = (await accepted.get_json())["data"]
    assert actual["settled"] and actual["task"]["state"] == "queued"
    assert service.store.pending_intent(service.store.owner_id, "admit") is None
    assert service.registry.store.list_runs() == []
    with service.store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM outbox").fetchone()[0] == 1
    replay = await client.post("/personal/v1/intents", headers=headers, json=body)
    assert (await replay.get_json())["data"]["outcome"] == actual["outcome"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:18904"},
        {"Host": "127.0.0.1"},
        {"X-CSRF-Token": "wrong"},
        {"X-Forwarded-Host": "127.0.0.1:18903"},
        {"X-SPL-Generation": "old"},
    ],
)
async def test_http_boundary_no_mutation(local, changes):
    service, auth, _, app = local
    client, headers = await login(app, auth)
    response = await client.post(
        "/personal/v1/drafts",
        headers={**headers, **changes},
        json={"id": None, "expected_revision": 0, "text": "SYNTHETIC denied", "core_version_id": None},
    )
    assert response.status_code == 403
    assert service.drafts() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw", [b'{"id":null,"id":null}', b'{"id":NaN}', b'{"id":Infinity}', b'{"owner_id":"foreign"}', b"[]"]
)
async def test_closed_json_no_echo_no_mutation(local, raw):
    service, auth, _, app = local
    client, headers = await login(app, auth)
    response = await client.post(
        "/personal/v1/drafts", headers={**headers, "Content-Type": "application/json"}, data=raw
    )
    assert response.status_code == 400
    assert service.drafts() == []
    value = await response.get_json()
    assert set(value["error"]) == {"schema_version", "code", "message", "retryable", "correlation_id"}


@pytest.mark.asyncio
async def test_static_private_no_bypass_and_no_cloud(local):
    _, auth, _, app = local
    client = app.test_client()
    headers = {"Host": "127.0.0.1:18903"}
    html = await client.get("/", headers=headers)
    assert html.status_code == 200
    text = (await html.get_data()).decode()
    assert "gstatic" not in text and "firebase" not in text
    assert "default-src 'none'" in html.headers["Content-Security-Policy"]
    for path in [
        "/personal/v1/tasks",
        "/personal/v1/artifacts/x",
        "/personal/v1/transition",
        "/assets/../installation.json",
        "/assets/personal.sqlite3",
    ]:
        response = await client.get(path, headers=headers)
        assert response.status_code in {401, 404}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Origin", "Host", "X-CSRF-Token", "X-SPL-Generation"])
async def test_ambiguous_auth_headers_refused(local, name):
    from werkzeug.datastructures import Headers

    service, auth, _, app = local
    client, values = await login(app, auth)
    headers = Headers(values)
    headers.add(name, values.get(name, "foreign"))
    response = await client.post(
        "/personal/v1/drafts",
        headers=headers,
        json={"id": None, "expected_revision": 0, "text": "SYNTHETIC forbidden duplicate", "core_version_id": None},
    )
    assert response.status_code == 403
    assert service.drafts() == []


def test_rotation_preserves_local_session_and_late_logout_family():
    now = [0.0]
    auth = LocalAuth(new_id(), new_id(), "http://127.0.0.1:18903", clock=lambda: now[0])
    original, _ = auth.exchange(auth.issue_code(), auth.installation, auth.generation)
    token = original
    for moment in range(1000, 43001, 1000):
        now[0] = moment
        token, _ = auth.rotate(token)
    now[0] = 43200
    assert auth.session(token)
    now[0] = 50000
    old, _ = auth.exchange(auth.issue_code(), auth.installation, auth.generation)
    rotated, _ = auth.rotate(old)
    fresh, _ = auth.exchange(auth.issue_code(), auth.installation, auth.generation)
    with pytest.raises(LocalFailure):
        auth.session(old)
    auth.logout(old)
    with pytest.raises(LocalFailure):
        auth.session(rotated)
    assert auth.session(fresh)

@pytest.mark.asyncio
async def test_local_session_survives_long_idle_over_http_and_logout_still_revokes(local):
    service, auth, core, app = local
    now = [0.0]
    auth.clock = lambda: now[0]
    client, headers = await login(app, auth)
    now[0] = 31 * 24 * 3600
    response = await client.get('/personal/v1/session', headers=headers)
    assert response.status_code == 200
    data = (await response.get_json())['data']
    assert data['idle_seconds'] is None and data['absolute_seconds'] is None
    assert (await client.delete('/personal/v1/session', headers=headers)).status_code == 200
    assert (await client.get('/personal/v1/session', headers=headers)).status_code == 401
