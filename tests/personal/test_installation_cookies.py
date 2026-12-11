"""One browser host can keep independent Personal installations signed in."""

import hashlib
from http.cookies import SimpleCookie
import pytest
from spl.personal.control import create_local_app
from spl.personal.local_auth import LocalAuth
from spl.personal.local_service import LocalService
from spl.personal.validation import new_id


@pytest.mark.asyncio
async def test_two_installations_share_browser_cookie_jar_without_credentials_or_logout_crossing(tmp_path):
    services = []
    entries = []
    jar = {}
    try:
        for i in range(2):
            ids = tuple(new_id() for _ in range(3))
            service = LocalService(tmp_path / str(i), ids, reserve_bytes=0)
            services.append(service)
            auth = LocalAuth(ids[0], new_id(), f"http://127.0.0.1:{18903 + i}")
            app = create_local_app(service, auth)
            client = app.test_client(use_cookies=False)
            headers = {"Host": f"127.0.0.1:{18903 + i}", "Origin": auth.origin}
            response = await client.post(
                "/personal/v1/bootstrap/exchange",
                headers=headers,
                json={"code": auth.issue_code(), "installation_id": auth.installation, "generation": auth.generation},
            )
            assert response.status_code == 200
            cookies = SimpleCookie()
            cookies.load(response.headers["Set-Cookie"])
            name = next(iter(cookies))
            jar[name] = cookies[name].value
            session = (await response.get_json())["data"]
            entries.append((client, auth, headers, session, name))
        assert len(jar) == 2
        for client, auth, headers, session, name in entries:
            response = await client.get(
                "/personal/v1/session", headers={**headers, "Cookie": "; ".join(k + "=" + v for k, v in jar.items())}
            )
            assert response.status_code == 200 and (await response.get_json())["installation_id"] == auth.installation
        client, auth, headers, session, name = entries[0]
        other_name = entries[1][-1]
        # A foreign token under the expected cookie name is still rejected.
        response = await client.get("/personal/v1/session", headers={**headers, "Cookie": name + "=" + jar[other_name]})
        assert response.status_code == 401
        # Legacy unscoped tokens are not adopted by a different installation.
        response = await client.get(
            "/personal/v1/session", headers={**headers, "Cookie": "spl_personal_session=" + jar[name]}
        )
        assert response.status_code == 401
        write = {
            **headers,
            "X-CSRF-Token": session["csrf"],
            "X-SPL-Generation": auth.generation,
            "Cookie": "; ".join(k + "=" + v for k, v in jar.items()),
        }
        response = await client.post("/personal/v1/session/rotate", headers=write)
        assert response.status_code == 200
        cookie = SimpleCookie()
        cookie.load(response.headers["Set-Cookie"])
        jar[name] = cookie[name].value
        session = (await response.get_json())["data"]
        write.update({"X-CSRF-Token": session["csrf"], "Cookie": "; ".join(k + "=" + v for k, v in jar.items())})
        response = await client.delete("/personal/v1/session", headers=write)
        assert (
            response.status_code == 200
            and name in response.headers["Set-Cookie"]
            and other_name not in response.headers["Set-Cookie"]
        )
        client, auth, headers, session, name = entries[1]
        response = await client.get(
            "/personal/v1/session", headers={**headers, "Cookie": "; ".join(k + "=" + v for k, v in jar.items())}
        )
        assert response.status_code == 200
        restart = LocalAuth(entries[0][1].installation, new_id(), entries[0][1].origin)
        response = (
            await create_local_app(services[0], restart)
            .test_client(use_cookies=False)
            .get(
                "/personal/v1/session",
                headers={**entries[0][2], "Cookie": "; ".join(k + "=" + v for k, v in jar.items())},
            )
        )
        assert response.status_code == 401 and response.headers["X-SPL-Installation"] == entries[0][1].installation
    finally:
        for service in services:
            service.close()
