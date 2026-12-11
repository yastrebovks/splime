"""Imported-profile integrations must remain usable after token rotation."""

from .test_local_python import python_service as python_service
from .test_stage2_b6_scopes import api_owner as api_owner, create
from uuid import uuid4


def test_revoked_connection_history_does_not_exhaust_new_connection_capacity(api_owner):
    p, s, api = api_owner
    for _ in range(64):
        saved = create(api)
        api.revoke(saved["id"], {"operation_id": str(uuid4())})
    fresh = create(api)
    assert fresh["revoked"] is False and len(api.list()) == 65


def test_ready_python_configuration_keeps_loopback_requests_out_of_environment_proxies(api_owner):
    p, s, api = api_owner
    saved = create(api)
    config = api.config(saved["id"], "http://127.0.0.1:12345")
    assert "trust_env=False" in config["python"] and "http_client=" in config["python"]
