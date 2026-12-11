"""Review15: corrupt witnesses refuse; legacy groups and static identity agree."""

import hashlib
from importlib.resources import files
import json
import subprocess
import sys

import pytest

from spl.daemon.host_resources import HostAuthority, ended, tool_demand
from spl.personal.control import create_local_app
from spl.personal.dispatch_process import identity, process_argv
from spl.personal.dispatch_recovery import same_process
from spl.personal.errors import ErrorCode, PersonalError
from spl.personal.local_auth import LocalAuth
from spl.personal.local_service import LocalService
from spl.personal.validation import new_id


def witness():
    return {
        "pid": 123,
        "pgid": 123,
        "ppid": 99,
        "start": "known-start",
        "nonce": "own-nonce",
        "boot": "known-boot",
        "command": f"{sys.executable} -m owned.worker own-nonce",
    }


@pytest.mark.parametrize("bad", [None, [], 42, True, "process", {}, {"pid": 123}])
def test_malformed_process_operands_refuse_without_raw_exception(bad):
    valid = witness()
    assert same_process(valid, valid)
    assert not same_process(bad, valid)
    assert not same_process(valid, bad)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("pid", True),
        ("pgid", -1),
        ("ppid", 2**32),
        ("start", []),
        ("boot", None),
        ("nonce", 42),
        ("command", 42),
        ("command", "'unclosed"),
        ("command", "relative own-nonce"),
        ("command", "/bin/python foreign"),
        ("command", "x" * 16385),
        ("state", []),
        ("extra", "value"),
    ],
)
def test_malformed_nested_process_fields_refuse_both_sides(field, bad):
    valid = witness()
    changed = {**valid, field: bad}
    assert not same_process(changed, valid)
    assert not same_process(valid, changed)


def test_legacy_import_holds_both_owned_groups_and_complete_end_releases(tmp_path):
    host = HostAuthority.open(tmp_path / "home")
    children = []
    try:
        for role in ("supervisor", "core"):
            nonce = new_id()
            child = subprocess.Popen(
                [sys.executable, "-I", "-B", "-c", "import sys;sys.stdin.buffer.read()", nonce],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            children.append(child)
        # Identity is taken from each exact command created above, never from PID alone.
        prep = identity(children[0].pid, children[0].args[-1])
        core = identity(children[1].pid, children[1].args[-1])
        imported = host.import_quarantine("personal:legacy", "upgrade04:attempt", "attempt", core, prep)
        children[1].stdin.close()
        children[1].wait(timeout=3)
        assert ended(core)
        host.reconcile()
        assert host.lookup(imported["key"])["state"] == "quarantined"
        assert not host.release(imported["key"])
        with pytest.raises(PersonalError) as conflict:
            host.import_quarantine("personal:other", imported["key"], "attempt", core, prep)
        assert conflict.value.code == ErrorCode.SCOPE_DENIED
        children[0].stdin.close()
        children[0].wait(timeout=3)
        host.reconcile()
        assert host.lookup(imported["key"])["state"] == "released"
        assert host.import_quarantine("personal:legacy", imported["key"], "attempt", core, prep)["state"] == "released"
        host.close()
        host = HostAuthority.open(tmp_path / "home")
        assert host.lookup(imported["key"])["state"] == "released"
    finally:
        for child in children:
            if child.poll() is None:
                child.stdin.close()
                child.wait(timeout=3)
        host.close()


def test_missing_legacy_witness_is_not_positive_no_start(tmp_path):
    host = HostAuthority.open(tmp_path / "home")
    try:
        imported = host.import_quarantine("personal:legacy", "upgrade04:attempt", "attempt", None)
        assert imported["uncertainty"] == "legacy04_start_unknown"
        assert imported["no_start_proven"] == 0
        for _ in range(3):
            host.reconcile()
            assert not host.release(imported["key"])
        assert host.request("control", "next", tool_demand())["state"] == "queued"
    finally:
        host.close()


@pytest.mark.asyncio
async def test_static_build_matches_actual_authenticated_assets(tmp_path):
    public = files("spl.personal").joinpath("console")
    manifest = json.loads(public.joinpath("manifest.json").read_bytes())
    calculated = hashlib.sha256(
        json.dumps(manifest["files"], sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert manifest["build_sha256"] == calculated
    service = LocalService(tmp_path / "service", tuple(new_id() for _ in range(3)), reserve_bytes=0)
    auth = LocalAuth(service.store.installation_id, new_id(), "http://127.0.0.1:18996")
    client = create_local_app(service, auth).test_client()
    headers = {"Host": "127.0.0.1:18996", "Origin": auth.origin}
    try:
        exchange = await client.post(
            "/personal/v1/bootstrap/exchange",
            headers=headers,
            json={"code": auth.issue_code(), "installation_id": auth.installation, "generation": auth.generation},
        )
        assert exchange.status_code == 200
        headers.update(
            {"X-CSRF-Token": (await exchange.get_json())["data"]["csrf"], "X-SPL-Generation": auth.generation}
        )
        caps = await client.get("/personal/v1/capabilities", headers=headers)
        assert caps.status_code == 200
        assert (await caps.get_json())["data"]["static_build"] == calculated
        for name, expected in manifest["files"].items():
            asset = await client.get("/" if name == "local.html" else "/assets/" + name, headers=headers)
            assert asset.status_code == 200, name
            assert hashlib.sha256(await asset.get_data()).hexdigest() == expected, name
            assert hashlib.sha256(public.joinpath(name).read_bytes()).hexdigest() == expected, name
        assert (await client.delete("/personal/v1/session", headers=headers)).status_code == 200
    finally:
        service.close()


def test_accepted_managed_legacy_path_binding_is_not_personal_nonce_proof(tmp_path):
    run_id = "a" * 32
    directory = tmp_path / "runs" / run_id
    command = f"{sys.executable} {directory}/spl_free_runner.py --input {directory}/input.json --result {directory}/result.json --artifacts-dir {directory}/artifacts"
    legacy = {**witness(), "nonce": run_id, "command": command}
    assert process_argv(legacy, legacy_run_path=True) is not None
    assert process_argv(legacy) is None
    assert not same_process(legacy, legacy)
    for wrong in (command.replace("/input.json", "/foreign.json"), command.replace("spl_free_runner.py", "foreign.py")):
        assert process_argv({**legacy, "command": wrong}, legacy_run_path=True) is None
