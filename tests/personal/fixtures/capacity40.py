import time
import pytest


def synthetic_only(monkeypatch):
    from spl.daemon import host_resources, host_telemetry
    from spl.personal import inference, model_assessment

    def sample(path):
        def r(value, unit="bytes"):
            return dict(value=value, unit=unit, source="review40 synthetic", kind="measured", confidence="high")

        return dict(
            schema_version=1,
            hardware_id="e" * 64,
            sampled_at=time.time(),
            max_age_seconds=5,
            hardware=dict(
                os="Darwin", arch="arm64", physical_memory_bytes=32 << 30, logical_cpus=8, unified_memory=True
            ),
            accelerator=dict(cpu="supported", metal="unknown", cuda="unknown", unknown="unknown"),
            readings=dict(
                physical_memory=r(32 << 30),
                available_memory=r(16 << 30),
                swap_used=r(0),
                memory_pressure=r(None, "state"),
                logical_cpus=r(8, "count"),
                cpu_load_1m=r(0, "milliload"),
                host_process_count=r(10, "count"),
                observed_managed_disk=r(0),
                disk_free=r(100 << 30),
                disk_total=r(200 << 30),
            ),
            enforcement=dict(
                native=dict(
                    memory="admission_monitoring",
                    cpu_share="admission_monitoring",
                    processes="admission_monitoring",
                    disk_aggregate="admission_monitoring",
                    per_file_bytes="rlimit_available_requires_profile_qualification",
                    cpu_time_seconds="rlimit_available_requires_profile_qualification",
                    security_sandbox="unavailable",
                ),
                docker=dict(available=False, reason="managed_backend_not_qualified"),
                metal=dict(available=False, reason="inference_stage07_not_implemented"),
            ),
        )

    constructor_defaults = host_resources.HostAuthority.__init__.__kwdefaults__
    monkeypatch.setattr(
        host_resources.HostAuthority.__init__, "__kwdefaults__", {**constructor_defaults, "sample": sample}
    )
    # These capacity/admission tests exercise an explicit synthetic 1 GiB / 2 CPU /
    # 8-process policy. Product first-run presets must not change their capacity
    # or turn the same deliberately over-cap request into an admitted request.
    # Historical producers import this same fixture with their archived API.
    if "initial_limits" in constructor_defaults:
        from spl.personal import resource_defaults

        monkeypatch.setattr(
            resource_defaults,
            "initial_limits",
            lambda _sample: dict(
                memory_cap_bytes=1 << 30,
                os_reserve_bytes=4 << 30,
                cpu_millicores=2000,
                processes=8,
                disk_reserve_bytes=1 << 30,
            ),
        )

    def forbidden(*args, **kwargs):
        raise AssertionError("actual inventory forbidden in Review40")

    monkeypatch.setattr(host_telemetry, "inventory", forbidden)

    def synthetic_command(args):
        if len(args) == 5 and args[:2] == ["/bin/ps", "-p"] and args[3:] == ["-o", "rss="]:
            return "10240"
        return forbidden(args)

    monkeypatch.setattr(host_telemetry, "command", synthetic_command)

    def hardware():
        return dict(
            schema_version=2,
            os="Darwin",
            arch="arm64",
            os_release="synthetic",
            os_build="synthetic",
            chip="synthetic",
            accelerator_identity=None,
            accelerator_probe="NOT_RUN",
            fingerprint="f" * 64,
            qualifies_model=False,
        )

    monkeypatch.setattr(model_assessment, "hardware_v2", hardware)
    monkeypatch.setattr(inference, "hardware_v2", hardware)


def install():
    synthetic_only(pytest.MonkeyPatch())
