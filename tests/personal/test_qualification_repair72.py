"""Review71 regressions: own SQLite/Host + stdlib HTTP bytes, no payload/network."""

import copy
import io
import json
import http.client
import struct
import stat
import os
import types
from pathlib import Path
from unittest.mock import patch
import pytest
from .test_qualification_attempts12 import (
    setup as setup,
    create,
    command,
    head,
    qualification_clock as qualification_clock,
)
from spl.personal import new_id, PersonalError
from spl.personal.sandbox_adapter12 import OwnedUnixTransport, BackendError


def test_R71_01_retirement_wins_before_child_acquisition(setup, monkeypatch):
    s, t, doc, suite, req, p, rt = setup
    request = s.host.request
    seen = []

    def retire(scope, key, *a, **kw):
        if key.startswith("sandbox12:") and not seen:
            rt.infrastructure_end(s.host, process_end=True, storage_removed=True)
            seen.append(True)
        return request(scope, key, *a, **kw)

    monkeypatch.setattr(s.host, "request", retire)
    e, _ = create(setup)
    command(s, e, "advance")
    assert seen and t.launches == 0 and not any(path.endswith("/start") for _, path, _ in t.calls)
    assert head(s, e)["state"] == "failed"


@pytest.mark.parametrize(
    "operation", ["release", "cancel_wait", "cancel_unstarted_fence", "start_fence", "result_recovery_fence"]
)
@pytest.mark.parametrize("metadata", ["omitted", "null", "empty", "ordinary", "infrastructure"])
def test_R71_02_optional_consumer_compatibility(setup, operation, metadata):
    s, t, *_ = setup
    key = "repair72:" + new_id()
    scope = "repair72"
    action = "owned72"
    d = dict(
        schema_version=1,
        resource_class="tool",
        resident_bytes=0,
        scratch_bytes=0,
        loading_bytes=1 << 20,
        tool_bytes=0,
        vram_bytes=0,
        cpu_millicores=1,
        processes=1,
        disk_bytes=0,
        required_enforcement="admission_monitoring",
    )
    args = (
        {}
        if metadata == "omitted"
        else dict(
            consumer={
                "null": None,
                "empty": {},
                "ordinary": {"kind": "ordinary"},
                "infrastructure": {"kind": "qualification12_infrastructure_process"},
            }[metadata]
        )
    )
    row = s.host.request(scope, key, d, **args)
    s.host.link(key, action)
    assert row["state"] == "reserved"
    host = s.host
    body = row["consumer"]
    identity = row["digest"]
    infra = metadata == "infrastructure"
    if metadata == "null":
        from spl.daemon.host_resources import HostAccess

        # New access to persisted legacy JSON null, no row migration or rewrite.
        host = HostAccess(host.root, host.authority_id, host.epoch, sample=host.sample)
    if operation == "release":
        assert host.release(key) is (not infra)
    elif operation == "cancel_wait":
        host.cancel_wait(key)
        with host.transaction() as c:
            assert c.execute("SELECT state FROM allocations WHERE key=?", (key,)).fetchone()[0] == (
                "reserved" if infra else "cancelled"
            )
    elif operation == "cancel_unstarted_fence":
        with host.cancel_unstarted_fence(key, action, scope) as yes:
            assert yes is (not infra)
    elif operation == "start_fence":
        if infra:
            with pytest.raises(PersonalError):
                with host.start_fence(key):
                    pytest.fail("infrastructure cannot execute")
        else:
            with host.start_fence(key):
                pass  # real fence, no process or GO
    else:
        with host.result_recovery_fence(key, action, scope) as proof:
            assert proof is None
    with host.transaction() as c:
        after = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
        assert after["consumer"] == body and after["digest"] == identity


class Sock:
    def __init__(self, raw=None):
        self.raw = raw

    def makefile(self, *a, **kw):
        return io.BytesIO(self.raw)

    def settimeout(self, *a):
        pass

    def connect(self, *a):
        pass

    def close(self):
        pass


class Conn:
    def __init__(self, raw):
        self.raw = raw
        self.sock = None

    def request(self, *a, **kw):
        pass

    def getresponse(self):
        r = http.client.HTTPResponse(Sock(self.raw))
        r.begin()
        return r

    def close(self):
        pass


PREFIX = Path("/controlled/repair72")
ENDPOINT = PREFIX / "docker.sock"


def lstat(self):
    return types.SimpleNamespace(
        st_mode=(stat.S_IFSOCK if self == ENDPOINT else stat.S_IFDIR) | 0o700, st_uid=os.getuid(), st_dev=1, st_ino=2
    )


def frame(data):
    return b"\x01\0\0\0" + struct.pack(">I", len(data)) + data


def http_request(raw, method, path, body, limit):
    with (
        patch.object(Path, "lstat", lstat),
        patch("spl.personal.sandbox_adapter12.socket.socket", return_value=Sock()),
        patch("spl.personal.sandbox_adapter12.http.client.HTTPConnection", return_value=Conn(raw)),
    ):
        return OwnedUnixTransport(PREFIX).request(method, path, body or b"", limit)


def records(t):
    call = json.loads(t.spec["Cmd"][1])
    c = call["cases"][0]
    return [
        dict(
            protocol=2,
            binding=call["binding"],
            seq=1,
            event="case_started",
            case_id=c["id"],
            status="started",
            value=None,
        ),
        dict(
            protocol=2,
            binding=call["binding"],
            seq=2,
            event="case_result",
            case_id=c["id"],
            status="ok",
            value={"text": "expected"},
        ),
    ]


def raw_http(rs, tail):
    data = frame(b"".join(json.dumps(r).encode() + b"\n" for r in rs))
    return (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + f"{len(data):x}\r\n".encode() + data + b"\r\n" + tail
    )


@pytest.mark.parametrize("tail", [b"0\r\n\r\n", b"10\r\nabc"])
def test_R71_03_http_parser_prefix_reaches_durable_oracle(setup, tail):
    s, t, *_ = setup
    e, _ = create(setup)
    command(s, e, "advance")
    assert head(s, e)["state"] == "active"
    rs = records(t)
    raw = raw_http(rs, tail)
    old = t.request

    def wire(method, path, body, limit):
        return http_request(raw, method, path, body, limit) if "/logs?" in path else old(method, path, body, limit)

    t.request = wire
    t.status = "exited"
    command(s, e, "reconcile")
    command(s, e, "finalize")
    h = head(s, e)
    assert h["state"] == "failed" and len(h.get("case_receipts", [])) == 2
    if tail != b"0\r\n\r\n":
        assert h["first_error"]["code"] == "backend_transport_unknown"
    assert next(v for v in h["outcomes"] if v["id"] == rs[0]["case_id"])["status"] == "PASS"


def test_R71_01_child_wins_two_sequential_and_exact_end(setup):
    s, t, doc, suite, req, p, rt = setup
    b = copy.deepcopy(rt.infrastructure)
    for i in range(2):
        e, _ = create(setup)
        command(s, e, "advance")
        assert head(s, e)["state"] == "active"
        with pytest.raises(BackendError, match="infrastructure_children_live"):
            rt.infrastructure_end(s.host, process_end=True)
        t.status = "exited"
        command(s, e, "reconcile")
        command(s, e, "finalize")
        assert head(s, e)["state"] == "completed"
        with s.host.transaction() as c:
            assert all(
                c.execute("SELECT state FROM allocations WHERE key=?", (key,)).fetchone()[0] == "reserved"
                for key in b["keys"].values()
            )
    rt.infrastructure_end(s.host, process_end=True)
    with s.host.transaction() as c:
        assert (
            c.execute("SELECT state FROM allocations WHERE key=?", (b["keys"]["storage"],)).fetchone()[0] == "reserved"
        )
    rt.infrastructure_end(s.host, storage_removed=True)
    rt.infrastructure_end(s.host, process_end=True, storage_removed=True)
    with s.host.transaction() as c:
        assert (
            c.execute(
                "SELECT count(*) FROM physical_reconciliations WHERE allocation IN (?,?)", tuple(b["keys"].values())
            ).fetchone()[0]
            == 2
        )


@pytest.mark.parametrize("change", ["unknown", "cap"])
def test_R71_01_parent_current_state_before_GO_cleanup_no_start(setup, monkeypatch, change):
    s, t, doc, suite, req, p, rt = setup
    arm = s.qualification_attempts._arm

    def changed(doc, cid):
        arm(doc, cid)
        if change == "unknown":
            rt.infrastructure_end(s.host, unknown=True)
        else:
            policy = s.host.policy()
            s.host.mutate(
                "policy",
                dict(
                    schema_version=1,
                    operation_id=new_id(),
                    expected_revision=policy["revision"],
                    limits=dict(policy["limits"], memory_cap_bytes=64 << 20),
                ),
            )

    monkeypatch.setattr(s.qualification_attempts, "_arm", changed)
    e, _ = create(setup)
    command(s, e, "advance")
    assert t.launches == 1 and not any(p.endswith("/start") for _, p, _ in t.calls) and t.deletes == 1
    assert head(s, e)["state"] == "failed" and s.host.linked(e)["state"] == "released"
    with s.host.transaction() as c:
        assert all(
            r[0] != "released"
            for r in c.execute("SELECT state FROM allocations WHERE scope LIKE 'qualification12infra:%'")
        )


@pytest.mark.parametrize("value", [False, 1, [], "wrong", {"kind": None}])
def test_R71_02_wrong_consumer_type_still_refuses_without_insert(setup, value):
    s, t, doc, suite, req, p, rt = setup
    with s.host.transaction() as c:
        d = json.loads(
            c.execute("SELECT demand FROM allocations WHERE key=?", (rt.infrastructure["keys"]["process"],)).fetchone()[
                0
            ]
        )
    key = "bad72:" + new_id()
    with pytest.raises(PersonalError):
        s.host.request("bad72", key, d, consumer=value)
    with s.host.transaction() as c:
        assert c.execute("SELECT 1 FROM allocations WHERE key=?", (key,)).fetchone() is None


@pytest.mark.parametrize(
    "raw",
    [
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n10\r\nabc",
        b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nabc",
    ],
)
def test_R71_03_http_framing_failure_is_not_complete(raw):
    with pytest.raises(BackendError) as exc:
        http_request(raw, "GET", "/v1.47/containers/owned/logs?x=1", None, 65536)
    assert exc.value.code == "backend_transport_unknown" and exc.value.partial in (b"abc", b"")


def test_R71_03_late_IO_and_close_preserve_first_error_and_prefix():
    raw = raw_http([dict(complete="first")], b"0\r\n\r\n")
    con = Conn(raw)
    response = con.getresponse()
    read = response.read1
    seen = []

    def fail(n):
        if seen:
            raise OSError("controlled late read")
        seen.append(True)
        return read(n)

    response.read1 = fail
    con.getresponse = lambda: response

    def close():
        raise OSError("controlled close")

    con.close = close
    with (
        patch.object(Path, "lstat", lstat),
        patch("spl.personal.sandbox_adapter12.socket.socket", return_value=Sock()),
        patch("spl.personal.sandbox_adapter12.http.client.HTTPConnection", return_value=con),
    ):
        with pytest.raises(BackendError) as exc:
            OwnedUnixTransport(PREFIX).request("GET", "/v1.47/containers/owned/logs?x=1", b"", 65536)
    assert exc.value.code == "backend_transport_unknown" and exc.value.partial == frame(b'{"complete": "first"}\n')
    assert exc.value.cleanup_errors == ("backend_close_unknown",)


def test_R71_03_cut_prefix_survives_service_reopen(setup, qualification_clock):
    s, t, doc, suite, req, p, rt = setup
    e, _ = create(setup)
    command(s, e, "advance")
    rs = records(t)
    raw = raw_http(rs, b"10\r\nabc")
    old = t.request
    t.request = lambda m, path, b, l: http_request(raw, m, path, b, l) if "/logs?" in path else old(m, path, b, l)
    t.status = "exited"
    command(s, e, "reconcile")
    command(s, e, "finalize")
    before = copy.deepcopy(head(s, e))
    assert before["state"] == "failed" and len(before["case_receipts"]) == 2
    from spl.personal.local_service import LocalService

    home = s.store.home
    ids = (s.store.installation_id, s.store.project_id, s.store.owner_id)
    s.close()
    again = LocalService(home, ids, reserve_bytes=0, task_executor=False, qualification_test_runtime=rt)
    try:
        command(again, e, "reconcile")
        after = head(again, e)
        assert (
            after["case_receipts"] == before["case_receipts"]
            and after["outcomes"] == before["outcomes"]
            and after["first_error"] == before["first_error"]
        )
    finally:
        again.close()


def test_R71_03_no_prefix_stays_unobserved_and_both_close_errors_durable(setup):
    s, t, *_ = setup
    e, _ = create(setup)
    command(s, e, "advance")
    old = t.request

    def failed(method, path, body, limit):
        if "/logs?" in path:
            raise BackendError(
                "backend_transport_unknown",
                partial=b"",
                cleanup_errors=("backend_response_close_unknown", "backend_close_unknown"),
            )
        return old(method, path, body, limit)

    t.request = failed
    t.status = "exited"
    command(s, e, "reconcile")
    command(s, e, "finalize")
    h = head(s, e)
    assert h["state"] == "failed" and h["first_error"]["code"] == "backend_transport_unknown"
    assert {r["code"] for r in h["cleanup_errors"]} >= {"backend_response_close_unknown", "backend_close_unknown"}
    assert all(
        o["payload_executed"] is None for o in h["outcomes"] if o["status"] == "RESULT_NOT_OBSERVED"
    ) and not h.get("case_receipts", [])


def test_R71_01_mutated_descriptor_cannot_hide_child(setup):
    s, t, doc, suite, req, p, rt = setup
    e, _ = create(setup)
    command(s, e, "advance")
    original = copy.deepcopy(rt.infrastructure)
    rt.infrastructure["evidence_kind"] = "foreign"
    with pytest.raises(BackendError, match="infrastructure_identity"):
        rt.infrastructure_end(s.host, process_end=True, storage_removed=True)
    rt.infrastructure = original
    with pytest.raises(BackendError, match="infrastructure_children_live"):
        rt.infrastructure_end(s.host, process_end=True)
    command(s, e, "cancel")


@pytest.mark.parametrize(
    "bad", ["malformed", "foreign", "changed", "duplicate", "oversized", "truncated_record", "truncated_frame"]
)
def test_R71_03_real_HTTP_prefix_keeps_strict_validation(setup, bad):
    s, t, *_ = setup
    e, _ = create(setup)
    command(s, e, "advance")
    rs = records(t)
    data = frame(b"".join(json.dumps(r).encode() + b"\n" for r in rs))
    next_record = copy.deepcopy(rs[0])
    next_record["seq"] = 3
    if bad == "malformed":
        data += frame(b"broken\n")
    elif bad == "truncated_frame":
        data += b"\x01\0"
    elif bad == "truncated_record":
        data += frame(b'{"protocol":2')
    elif bad == "oversized":
        data += frame(b"x" * 70000 + b"\n")
    else:
        if bad == "foreign":
            next_record["binding"]["nonce"] = new_id()
        elif bad in {"duplicate", "changed"}:
            next_record = copy.deepcopy(rs[1])
            if bad == "changed":
                next_record["value"] = {"text": "changed"}
        data += frame(json.dumps(next_record).encode() + b"\n")
    raw = (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        + f"{len(data):x}\r\n".encode()
        + data
        + b"\r\n0\r\n\r\n"
    )
    old = t.request
    t.request = lambda m, path, b, l: http_request(raw, m, path, b, l) if "/logs?" in path else old(m, path, b, l)
    t.status = "exited"
    command(s, e, "reconcile")
    command(s, e, "finalize")
    h = head(s, e)
    assert (
        h["state"] == "failed"
        and next(o for o in h["outcomes"] if o["id"] == rs[0]["case_id"])["status"] == "PASS"
        and len(h["case_receipts"]) == 2
    )
    assert sum(path.endswith("/start") for _, path, _ in t.calls) == 1
