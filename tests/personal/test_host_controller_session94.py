"""Controller continuity uses a stable OS session, never wall-clock boot time."""

import json

import pytest

from spl.daemon import host_resources as hr
from spl.personal import os_session


@pytest.fixture
def session(monkeypatch):
    state = {"boot": "a" * 64, "uuid": "055f8330-5b26-4bb8-a9c5-81bebfc7191c"}
    monkeypatch.setattr(hr, "boot_identity", lambda: state["boot"])
    monkeypatch.setattr(
        os_session,
        "session_witness",
        lambda: {
            "provider": "darwin-kern.bootsessionuuid-v1",
            "session_uuid": state["uuid"],
            "legacy_boot_sha256": state["boot"],
        },
    )
    return state


def test_controller_survives_legacy_clock_drift(session):
    owner = hr.controller_identity()
    session["boot"] = "b" * 64
    assert hr.controller_live(owner)


def test_native_session_producer_brackets_clock_drift_with_stable_uuid(monkeypatch):
    state = {"clock": "a" * 64, "reads": 0}
    session_id = "055f8330-5b26-4bb8-a9c5-81bebfc7191c"
    monkeypatch.setattr(os_session.sys, "platform", "darwin")
    monkeypatch.setattr(os_session, "boot_identity", lambda: state["clock"])

    def read_uuid(*args, **kwargs):
        state["reads"] += 1
        state["clock"] = ("b" if state["reads"] == 1 else "c") * 64
        return session_id.encode()

    monkeypatch.setattr(os_session.subprocess, "check_output", read_uuid)
    value = os_session.session_witness()
    assert value == {
        "provider": "darwin-kern.bootsessionuuid-v1",
        "session_uuid": session_id,
        "legacy_boot_sha256": "b" * 64,
    }
    assert state["reads"] == 2


def test_native_session_producer_rejects_session_change_during_clock_sample(monkeypatch):
    from spl.personal.errors import PersonalError

    values = iter(["055f8330-5b26-4bb8-a9c5-81bebfc7191c", "155f8330-5b26-4bb8-a9c5-81bebfc7191c"])
    monkeypatch.setattr(os_session.sys, "platform", "darwin")
    monkeypatch.setattr(os_session, "boot_identity", lambda: "a" * 64)
    monkeypatch.setattr(os_session.subprocess, "check_output", lambda *args, **kwargs: next(values).encode())
    with pytest.raises(PersonalError):
        os_session.session_witness()


def test_host_readback_after_drift_keeps_owner_and_lifecycle(tmp_path, session):
    root = tmp_path / "host"
    home = tmp_path / "home"
    home.mkdir()
    host = hr.HostAuthority(root, home)
    try:
        before = host.lifecycle()
        with host.transaction() as c:
            owner = c.execute("SELECT owner FROM authority").fetchone()[0]
        session["boot"] = "b" * 64
        assert host.reconcile() == []
        assert host.lifecycle() == before
        with host.transaction() as c:
            assert c.execute("SELECT owner FROM authority").fetchone()[0] == owner
            assert c.execute("SELECT count(*) FROM allocations").fetchone()[0] == 0
    finally:
        host.close()


def test_new_session_never_adopts_same_process(session):
    owner = hr.controller_identity()
    session["uuid"] = "155f8330-5b26-4bb8-a9c5-81bebfc7191c"
    assert not hr.controller_live(owner)


def test_legacy_owner_keeps_conservative_boot_check(session):
    owner = hr.controller_identity()
    owner.pop("os_session", None)
    assert hr.controller_live(owner)
    session["boot"] = "b" * 64
    assert not hr.controller_live(owner)


@pytest.mark.parametrize(
    "broken", [None, {}, {"provider": "user", "session_uuid": "x", "legacy_boot_sha256": "a" * 64}]
)
def test_malformed_session_never_falls_back_to_legacy(session, broken):
    owner = hr.controller_identity()
    owner["os_session"] = broken
    assert not hr.controller_live(owner)


def test_live_process_witness_still_required(session, monkeypatch):
    owner = hr.controller_identity()
    monkeypatch.setattr(hr, "snapshot", lambda _: None)
    assert not hr.controller_live(owner)


def test_native_legacy_boot_mismatch_is_not_end(tmp_path, monkeypatch):
    from spl.personal import launcher_ownership15 as native

    witness = {"pid": 71, "start": "birth", "boot": "a" * 64}
    owner = {"witness": witness}
    monkeypatch.setattr(native, "boot_identity", lambda: "b" * 64)
    monkeypatch.setattr(native, "snapshot", lambda _: {"pid": 71, "start": "birth", "state": "S"})
    assert native.observe_one(tmp_path, owner) == (owner, False)


def test_file_io_legacy_boot_mismatch_retains_unknown(monkeypatch):
    from spl.daemon import host_file_io as file_io

    witness = {
        "version": 1,
        "argv_version": 2,
        "pid": 71,
        "start": "birth",
        "boot": "a" * 64,
        "argv": ["/usr/bin/python", "owned"],
    }
    monkeypatch.setattr(file_io, "boot_identity", lambda: "b" * 64)
    assert file_io.valid_controller(witness)
    assert file_io.observation(witness) == "unknown"


def test_context_controller_binding_survives_drift_without_adopting_new_session(session):
    from spl.daemon.host_context import _same_controller

    before = hr.controller_identity()
    session["boot"] = "b" * 64
    after = hr.controller_identity()
    assert _same_controller(before, after)
    session["uuid"] = "155f8330-5b26-4bb8-a9c5-81bebfc7191c"
    assert not _same_controller(before, hr.controller_identity())
    legacy = {k: v for k, v in before.items() if k != "os_session"}
    assert not _same_controller(legacy, after)


def test_file_io_controller_survives_legacy_clock_drift(session):
    from spl.daemon import host_file_io as io

    owner = io.controller()
    saved = json.dumps(owner, sort_keys=True)
    assert owner["version"] == 2 and io.valid_controller(owner)
    session["boot"] = "b" * 64
    current = io.controller()
    assert owner["boot"] != current["boot"]
    assert io._same_controller(owner, current)
    assert io.observation(owner) == "live"
    assert json.dumps(owner, sort_keys=True) == saved


def test_file_io_new_session_never_adopts_same_process(session):
    from spl.daemon import host_file_io as io

    owner = io.controller()
    session["uuid"] = "155f8330-5b26-4bb8-a9c5-81bebfc7191c"
    assert not io._same_controller(owner, io.controller())
    assert io.observation(owner) == "unknown"


@pytest.mark.parametrize("field", ["pid", "start", "argv"])
def test_file_io_stable_session_still_requires_exact_process(session, field):
    from copy import deepcopy
    from spl.daemon import host_file_io as io

    owner = io.controller()
    current = deepcopy(owner)
    current[field] = {
        "pid": owner["pid"] + 1,
        "start": "different birth",
        "argv": ["/usr/bin/python", "another-controller"],
    }[field]
    assert io.valid_controller(current)
    assert not io._same_controller(owner, current)


@pytest.mark.parametrize(
    "broken",
    [
        None,
        {},
        {"provider": "user", "session_uuid": "055f8330-5b26-4bb8-a9c5-81bebfc7191c", "legacy_boot_sha256": "a" * 64},
        {
            "provider": "darwin-kern.bootsessionuuid-v1",
            "session_uuid": "055f8330-5b26-4bb8-a9c5-81bebfc7191c",
            "legacy_boot_sha256": "b" * 64,
        },
    ],
)
def test_file_io_malformed_new_session_never_falls_back(session, broken):
    from spl.daemon import host_file_io as io

    owner = io.controller()
    owner["os_session"] = broken
    assert not io.valid_controller(owner)
    assert not io._same_controller(owner, io.controller())
    assert io.observation(owner) == "unknown"


def test_file_io_new_controller_shape_is_closed(session):
    from spl.daemon import host_file_io as io

    owner = io.controller()
    owner["extra"] = True
    assert not io.valid_controller(owner)
    owner.pop("extra")
    owner["version"] = 1
    assert not io.valid_controller(owner)  # a typed record cannot claim legacy shape
    assert not io.valid_controller({})


def test_file_io_unavailable_process_remains_unknown(session, monkeypatch):
    from spl.daemon import host_file_io as io
    from spl.personal.errors import PersonalError

    owner = io.controller()
    monkeypatch.setattr(io, "snapshot", lambda _: None)
    assert io.observation(owner) == "unknown"  # the real controller is still alive
    with pytest.raises(PersonalError):
        io.controller()


def test_file_io_controller_rejects_session_change_during_capture(session, monkeypatch):
    from spl.daemon import host_file_io as io
    from spl.personal.errors import PersonalError

    values = iter(
        [
            {
                "provider": "darwin-kern.bootsessionuuid-v1",
                "session_uuid": "055f8330-5b26-4bb8-a9c5-81bebfc7191c",
                "legacy_boot_sha256": "a" * 64,
            },
            {
                "provider": "darwin-kern.bootsessionuuid-v1",
                "session_uuid": "155f8330-5b26-4bb8-a9c5-81bebfc7191c",
                "legacy_boot_sha256": "a" * 64,
            },
        ]
    )
    monkeypatch.setattr(os_session, "session_witness", lambda: next(values))
    with pytest.raises(PersonalError):
        io.controller()
