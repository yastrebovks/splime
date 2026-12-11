"""Native runtime contract failures; actual downloads and execution are golden paths."""

import io
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from spl.personal.local_python.mcp import serve, tools
from spl.personal.local_python.service import PythonFailure
from spl.personal.local_service import LocalService
from spl.personal.validation import new_id


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(tmp_path / "host"))
    service = LocalService(tmp_path / "personal", tuple(new_id() for _ in range(3)), reserve_bytes=0)
    yield service
    service.close()


def test_download_requires_consent_for_current_catalog(local):
    native = local.native_models
    model = native.catalog()[0]
    for value, code in [
        ({**model, "consent": False}, "consent_required"),
        ({"profile_id": model["id"], "catalog_digest": "0" * 64, "consent": True}, "catalog_changed"),
    ]:
        with pytest.raises(PythonFailure) as error:
            native.download(value)
        assert error.value.code == code
    assert native.download_thread is None


@pytest.mark.parametrize("ended", [True, False])
def test_final_stream_is_not_success_without_confirmed_process_end(local, monkeypatch, tmp_path, ended):
    native = local.native_models
    entity = new_id()
    native.data.update(runtime_path="/unused", model_path="/unused")
    native.generations[entity] = dict(
        id=entity, state="loading", gpu_layers=0, threads=2, memory_bytes=0, exit_confirmed=False
    )

    class Process:
        def __init__(self, directory, command, timeout):
            self.directory = tmp_path
            self.process = SimpleNamespace(poll=lambda: None)

        def status(self):
            return {"memory_bytes": 100}

        def close(self):
            return ended

    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, method, path, **kwargs):
            self.path = path

        def getresponse(self):
            return SimpleNamespace(
                status=200,
                read=lambda size: b"{}",
                getheader=lambda name, default=None: "text/event-stream",
                readline=lambda size: b'data: {"content":"hello", "stop":true, "timings":{"predicted_per_second":2}}\n',
            )

        def close(self):
            pass

    monkeypatch.setattr("spl.personal.native_inference.OwnedProcess", Process)
    monkeypatch.setattr("spl.personal.native_inference.http.client.HTTPConnection", Connection)
    native._generate(entity, {"prompt": "hello", "max_tokens": 1})
    result = native.generation(entity)
    assert result["state"] == ("succeeded" if ended else "unknown")
    assert result["exit_confirmed"] is ended
    assert result["metal"] is False  # Never infer offload from requested flags.


def test_mcp_only_approved_owner_tools_and_unique_names(local):
    python = local.local_python
    for provenance, approve in [("owner", True), ("owner", True), ("owner", False), ("generated", False)]:
        saved = python.save(
            dict(
                operation_id=str(uuid4()),
                source="def square(n: int) -> int:\n    return n*n\n",
                filename="square.py",
                entrypoint=None,
                name=None,
                dependencies=[],
                provenance=provenance,
            )
        )
        if approve:
            python.approve(saved["id"], {"operation_id": str(uuid4()), "source_digest": saved["source_digest"]})
    exposed = tools(python)
    assert len(exposed) == 2 and len({t["name"] for t in exposed}) == 2
    assert all(t["inputSchema"]["properties"]["n"]["type"] == "integer" for t in exposed)


def test_mcp_malformed_requests_never_reach_execution():
    class NoCalls:
        def call(self, *args):
            raise AssertionError("No HTTP call expected")

    incoming = io.BytesIO(b'not json\n{"jsonrpc":"2.0","id":NaN}\n[]\n{"jsonrpc":"2.0","id":1,"method":"tools/call"}\n')
    outgoing = io.StringIO()
    serve(NoCalls(), incoming, outgoing)
    replies = [json.loads(line) for line in outgoing.getvalue().splitlines()]
    assert [reply.get("error", {}).get("code") for reply in replies[:3]] == [-32700, -32700, -32600]
    # Shared MCP lifecycle reports a protocol error before initialize; the
    # NoCalls oracle still forbids any HTTP request or execution.
    assert replies[3]["error"]["code"] == -32002
    assert replies[3]["error"]["message"] == "Server not initialized"


@pytest.mark.parametrize(
    "system,arch,expected",
    [("Darwin", "arm64", True), ("Linux", "aarch64", True), ("Linux", "x86_64", True), ("Linux", "riscv64", False)],
)
def test_catalog_native_availability_matches_runtime_platform_fields(local, monkeypatch, system, arch, expected):
    monkeypatch.setattr("spl.personal.native_inference.platform.system", lambda: system)
    monkeypatch.setattr("spl.personal.native_inference.platform.machine", lambda: arch)
    model = local.native_models.catalog()[0]
    assert model["downloadable"] is expected
    if expected:
        assert local.native_models._entry(model["id"])["id"] == model["id"]
    else:
        with pytest.raises(PythonFailure) as error:
            local.native_models._entry(model["id"])
        assert error.value.code == "runtime_unavailable"
