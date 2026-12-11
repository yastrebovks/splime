"""Owner-approved defaults and bounded diagnostic text; no execution preparation."""

from types import SimpleNamespace
import pytest
from spl.personal.resource_defaults import performance_cores, presets, GIB
from .test_local_control import local as local, login


def sample(physical=16 * GIB, available=12 * GIB):
    return dict(
        hardware=dict(physical_memory_bytes=physical, logical_cpus=16),
        readings=dict(available_memory=dict(value=available)),
    )


def test_performance_cores_includes_super_and_performance_but_not_efficiency(monkeypatch):
    monkeypatch.setattr("spl.personal.resource_defaults.platform.system", lambda: "Darwin")
    monkeypatch.setattr("spl.personal.resource_defaults.os.cpu_count", lambda: 16)

    def run(argv, **kw):
        return SimpleNamespace(
            stdout="3\n"
            if "-n" in argv
            else "hw.perflevel0.name: Super\nhw.perflevel0.physicalcpu: 4\n"
            "hw.perflevel1.name: Performance\nhw.perflevel1.physicalcpu: 8\n"
            "hw.perflevel2.name: Efficiency\nhw.perflevel2.physicalcpu: 4\n"
        )

    monkeypatch.setattr("spl.personal.resource_defaults.subprocess.run", run)
    assert performance_cores() == 12


def test_balanced_fits_catalog_allowance_and_does_not_claim_unavailable_ram():
    from spl.personal.resource_defaults import catalog_memory

    p = presets(sample(), cores=8)["balanced"]
    assert p["model_cpu_threads"] == 8
    assert p["memory_cap_bytes"] >= catalog_memory()
    assert p["memory_cap_bytes"] <= 8 * GIB
    scarce = presets(sample(8 * GIB, 3 * GIB), cores=4)["balanced"]
    # Current availability already excludes occupied RAM; reserve is applied only to total capacity.
    assert scarce["memory_cap_bytes"] == 3 * GIB
    assert scarce["memory_cap_bytes"] + scarce["os_reserve_bytes"] <= 8 * GIB
    assert presets(sample(available=None), cores=4)["balanced"]["memory_cap_bytes"] == GIB


@pytest.mark.asyncio
async def test_public_resources_exposes_presets_without_enabling_execution(local):
    service, auth, _, app = local
    client, headers = await login(app, auth)
    r = await client.get("/personal/v1/resources", headers=headers)
    assert r.status_code == 200
    data = (await r.get_json())["data"]
    assert set(data["resource_presets"]) == {"low", "balanced", "high"}
    assert data["resource_presets"]["balanced"]["model_cpu_threads"] >= 1
    assert service.host.lifecycle()["execution_enabled"] is False
    assert service.registry.store.list_runs() == []


def test_exception_message_retained_but_source_paths_controls_and_unbounded_logs_are_not():
    from spl.personal.solution_guest85 import bounded_traceback

    raw = (
        b'Traceback (most recent call last):\n  File "<Object divide>", line 2, in divide\n    return SECRET\nValueError: bad value at /Users/private/secret.txt '
        + b"x" * 800
        + b"\x1b[31m\x00\n"
    )
    value = bounded_traceback(raw, "divide")
    assert "<Object divide>" in value and "ValueError: bad value at <path>" in value
    assert "/Users" not in value and "SECRET" not in value and "\x1b" not in value and "\x00" not in value
    assert len(value.splitlines()[-1]) <= len("ValueError: ") + 512
    assert bounded_traceback(b"ValueError: no object frame", "divide") is None
    for path in [
        "/mnt/customer/private.key",
        "/usr/local/share/company/passwords.json",
        "/Volumes/CustomerSSD/private/secret.csv",
        r"C:\customer\private.key",
        r"\\server\customer\private.key",
    ]:
        raw = ('  File "<Object divide>", line 2, in divide\nOSError: cannot read ' + path).encode()
        assert bounded_traceback(raw, "divide").endswith("OSError: cannot read <path>")


def test_initial_preset_is_never_reapplied_to_an_existing_host_policy(tmp_path):
    from spl.daemon.host_resources import HostAuthority

    root, home = tmp_path / "host", tmp_path / "home"
    home.mkdir()
    calls = []

    def initial(_):
        calls.append("initial")
        return presets(sample(), cores=8)["balanced"]

    host = HostAuthority(root, home, initial_limits=initial)
    try:
        original = host.policy()
        assert original["limits"]["model_cpu_threads"] == 8
    finally:
        host.close()

    def forbidden(_):
        raise AssertionError("Existing settings must not be replaced by a new default")

    host = HostAuthority(root, home, initial_limits=forbidden)
    try:
        assert host.policy() == original
        assert calls == ["initial"]
    finally:
        host.close()


def test_default_threads_and_staging_can_be_admitted_together(tmp_path):
    from spl.daemon.host_resources import HostAuthority, tool_demand
    from spl.daemon.host_telemetry import inventory
    from spl.daemon import host_file_io as io

    def observed(root):
        value = inventory(root)
        value["hardware"].update(physical_memory_bytes=16 * GIB, logical_cpus=8)
        value["readings"]["available_memory"]["value"] = 12 * GIB
        return value

    home = tmp_path / "home"
    home.mkdir()
    host = HostAuthority(
        tmp_path / "host", home, sample=observed, initial_limits=lambda s: presets(s, cores=8)["balanced"]
    )
    guard = io.IOGuard(tmp_path / "control")
    assert guard.acquire()
    try:
        io.begin(host, guard, "model-staging", 4096)
        demand = tool_demand()
        demand["cpu_millicores"] = 8000
        # Exercise real Host accounting with the live default I/O owner.
        with host.transaction() as conn:
            assert host._availability(conn, demand, observed(host.root)) is None
    finally:
        io.finish(host, guard, "model-staging", handles_closed=True)
        guard.close()
        host.close()


@pytest.mark.parametrize("logical", [1, 8, 256])
def test_balanced_can_be_saved_at_the_public_policy_boundary(tmp_path, logical):
    from spl.daemon.host_resources import HostAuthority
    from spl.daemon.host_telemetry import inventory
    from spl.personal.validation import new_id
    from spl.personal.errors import PersonalError, ErrorCode

    def observed(root):
        value = inventory(root)
        value["hardware"].update(physical_memory_bytes=16 * GIB, logical_cpus=logical)
        value["readings"]["available_memory"]["value"] = 12 * GIB
        return value

    home = tmp_path / "home"
    home.mkdir()
    host = HostAuthority(
        tmp_path / "host", home, sample=observed, initial_limits=lambda s: presets(s, cores=logical)["balanced"]
    )
    try:
        p = host.policy()
        body = dict(schema_version=1, operation_id=new_id(), expected_revision=p["revision"], limits=p["limits"])
        saved = host.mutate("policy", body)["result"]
        assert saved["limits"] == p["limits"] and saved["revision"] == p["revision"] + 1
        for changed in [dict(cpu_millicores=logical * 1000 + 101), dict(model_cpu_threads=logical + 1)]:
            with pytest.raises(PersonalError) as e:
                host.mutate(
                    "policy",
                    {
                        **body,
                        "operation_id": new_id(),
                        "expected_revision": saved["revision"],
                        "limits": {**p["limits"], **changed},
                    },
                )
            assert e.value.code == ErrorCode.INVALID_SCHEMA
        legacy = {k: v for k, v in p["limits"].items() if k != "model_cpu_threads"}
        with pytest.raises(PersonalError) as e:
            host.mutate(
                "policy", {**body, "operation_id": new_id(), "expected_revision": saved["revision"], "limits": legacy}
            )
        assert e.value.code == ErrorCode.INVALID_SCHEMA
        assert host.policy() == saved
        lowered = host.mutate(
            "policy",
            {
                **body,
                "operation_id": new_id(),
                "expected_revision": saved["revision"],
                "limits": {**saved["limits"], "model_cpu_threads": 1},
            },
        )["result"]
        assert lowered["limits"]["model_cpu_threads"] == 1
        assert lowered["limits"]["cpu_millicores"] == saved["limits"]["cpu_millicores"]
    finally:
        host.close()


def test_resource_defaults_is_inside_the_closed_mcp_component():
    from spl.personal.mcp_wrapper14 import COMPONENT_FILES, verify_component

    assert "personal/resource_defaults.py" in COMPONENT_FILES
    from importlib.metadata import version

    assert verify_component()["sdk_version"] == version("splime")
