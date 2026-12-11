"""Software protocol oracles. Real installed subprocess evidence is separate."""

import copy
import pytest
from spl.personal import new_id
from spl.personal.mcp_stdio14 import Protocol
from spl.personal.mcp_resources14 import control_permitted, DEMAND
from .test_mcp14 import mcp as mcp, setup as setup, connect, call


class RemoteFixture:
    def __init__(self, s, token):
        self.s = s
        self.token = token

    def call(self, method, params):
        m = self.s.mcp
        if method == "handshake":
            return m.handshake(self.token, params["client"])
        if method == "catalog":
            active = m.session(self.token)
            exports = []
            with m.store.transaction() as c:
                for item in active["connection"]["exports"]:
                    m.service.solution_lifecycle.resolve(c, item["solution_ref"])
                    exports.append(item)
            return dict(exports=exports)
        if method == "invoke":
            return m.invoke(self.token, params)
        if method == "operation":
            return m.operation(m.session(self.token)["connection_id"], params["operation_key"])
        return getattr(m, method)(self.token, **params)


def ready(mcp):
    s, w, b = mcp
    _, token = connect(s, b)
    p = Protocol(RemoteFixture(s, token), "SOFTWARE_ONLY14")

    def request(method, params={}):
        return p.handle(dict(jsonrpc="2.0", id=3, method=method, params=params))

    assert request("tools/list")["error"]["code"] == -32002
    init = request(
        "initialize",
        dict(protocolVersion="2025-11-25", capabilities={}, clientInfo=dict(name="software fixture", version="1")),
    )["result"]
    assert init["capabilities"] == {"tools": {"listChanged": False}}
    p.handle(dict(jsonrpc="2.0", method="notifications/initialized"))
    return s, w, b, p, request


def test_bounded_discovery_no_optional_tasks_start_status_cancel(mcp):
    s, w, b, p, r = ready(mcp)
    page = r("tools/list")["result"]
    assert len(page["tools"]) == 4
    page2 = r("tools/list", dict(cursor=page["nextCursor"]))["result"]
    tools = page["tools"] + page2["tools"]
    assert len(tools) == 7 and not s.tasks() and not w.calls
    assert r("tools/list", dict(cursor="forged"))["error"]["code"] == -32602
    assert r("tasks/get", dict(taskId="anything"))["error"]["code"] == -32601
    assert r("tools/call", dict(name="splime_status", arguments={}, task={}))["error"]["code"] == -32602
    tool = next(t for t in tools if t["name"].startswith("solution_"))
    v = call(b)
    result = r("tools/call", dict(name=tool["name"], arguments={k: v[k] for k in ("operation_key", "arguments")}))[
        "result"
    ]
    assert result["isError"] is False
    handle = result["structuredContent"]["handle"]
    state = r("tools/call", dict(name="splime_status", arguments=dict(handle=handle)))["result"]["structuredContent"]
    assert state["state"] == "queued"
    assert r("tools/call", dict(name="splime_result", arguments=dict(handle=handle)))["result"]["isError"] is True
    assert (
        r("tools/call", dict(name="splime_artifact", arguments=dict(handle=handle, artifact_id="../../etc/passwd")))[
            "result"
        ]["isError"]
        is True
    )
    p.handle(dict(jsonrpc="2.0", method="notifications/cancelled", params=dict(requestId=3, reason="disconnect")))
    assert s.store.task(result["structuredContent"]["task_id"])["state"] == "queued"
    end = r(
        "tools/call", dict(name="splime_cancel", arguments=dict(handle=handle, expected_revision=state["revision"]))
    )["result"]["structuredContent"]
    assert end["state"] == "cancelled" and not w.calls


def test_raw_tools_and_authority_fields_fail_closed(mcp):
    s, w, b, p, r = ready(mcp)
    for name in ("python", "shell", "admin", "resource_policy", "publish", "get_secret"):
        assert r("tools/call", dict(name=name, arguments={}))["result"]["isError"] is True
    assert p.handle([])["error"]["code"] == -32600
    assert p.handle(dict(jsonrpc="2.0", id=True, method="ping"))["error"]["code"] == -32600
    assert not s.tasks() and not w.calls


@pytest.mark.parametrize(
    "client", [{}, dict(name="missing-version"), dict(name="fixture", version=True), dict(name="", version="1")]
)
def test_initialize_requires_bounded_client_implementation_identity(mcp, client):
    s, w, b = mcp
    _, token = connect(s, b)
    p = Protocol(RemoteFixture(s, token), "SOFTWARE_ONLY14")
    response = p.handle(
        dict(
            jsonrpc="2.0",
            id=1,
            method="initialize",
            params=dict(protocolVersion="2025-11-25", capabilities={}, clientInfo=client),
        )
    )
    assert (
        response["error"]["code"] == -32602
        and not p.initialized
        and s.mcp.get(b["id"])["last_handshake"] is None
        and not s.tasks()
    )


@pytest.mark.parametrize("token", [True, {}, "permit", None])
def test_control_bypass_cannot_be_supplied_in_DTO(mcp, token):
    s, w, b = mcp
    assert control_permitted(s.host, token, "anything", "anything", DEMAND, {}) is False
    if token is not None:
        with pytest.raises(Exception):
            s.host.request(
                "personal:" + s.store.installation_id, "fake", copy.deepcopy(DEMAND), consumer={}, _control14=token
            )
    assert not s.tasks() and not w.calls
