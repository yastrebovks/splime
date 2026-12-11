from types import SimpleNamespace
import pytest
from spl.personal.experience import Experience
from spl.daemon.remote_client import ServerClientError


def test_starter_recommendation_prefers_cached_fast_and_quality_models():
    from spl.personal.experience import starter_models

    fit = {"capacity": {"status": "Fits on this computer"}, "availability": {"status": "Enough free memory now"}}

    def row(id, size, state):
        return dict(id=id, title=id, bytes=size, kind="chat", downloadable=True, state=state, fit=fit)

    models = [row("tiny", 1, "not_downloaded"), row("fast", 3, "ready"), row("quality", 22, "in_cache")]
    result = starter_models(models)
    assert [r["id"] for r in result] == ["fast", "quality"]
    assert all(r["recommendation_reason"] for r in result)


@pytest.mark.parametrize(
    "code,status,stage,expected",
    [
        ("unreachable", 502, "version", "server_unreachable"),
        ("tls", 502, "version", "server_tls_error"),
        ("unauthorized", 401, "account", "account_token_rejected"),
        ("unauthorized", 401, "worker", "worker_token_rejected"),
        ("server_version_unsupported", 409, "version", "server_version_mismatch"),
    ],
)
def test_server_failure_classes_never_echo_credentials(code, status, stage, expected):
    from spl.personal.experience import server_failure
    import ssl
    import socket

    error = ServerClientError(status, "unsafe TOKEN must never echo", code=code, transport_failure=status == 502)
    if code == "tls":
        error.__cause__ = ssl.SSLError("bad peer")
    if code == "unreachable":
        error.__cause__ = socket.gaierror("DNS lookup failed")
    value = server_failure(error, stage)
    assert value["code"] == expected and not value["ok"] and "TOKEN" not in value["message"]


def test_wrapped_url_tls_error_remains_a_tls_error():
    import ssl
    import urllib.error
    from spl.personal.experience import server_failure

    error = ServerClientError(502, "redacted", transport_failure=True)
    error.__cause__ = urllib.error.URLError(ssl.SSLCertVerificationError("fixture cert"))
    assert server_failure(error, "version")["code"] == "server_tls_error"
