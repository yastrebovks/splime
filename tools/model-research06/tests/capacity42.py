"""Constructed readings before every Host; no actual inventory/capacity qualification."""

import time


def sample(_):
    def reading(value, unit="bytes"):
        return dict(value=value, unit=unit, source="COMPAT42_SYNTHETIC", kind="measured", confidence="high")

    return dict(
        schema_version=1,
        hardware_id="compat42-synthetic",
        sampled_at=time.time(),
        max_age_seconds=5,
        hardware=dict(
            os="Darwin", arch="arm64", physical_memory_bytes=32 << 30, logical_cpus=8, unified_memory=True
        ),
        readings=dict(
            available_memory=reading(16 << 30),
            physical_memory=reading(32 << 30),
            disk_free=reading(64 << 30),
            disk_total=reading(128 << 30),
            logical_cpus=reading(8, "count"),
            host_process_count=reading(8, "count"),
            cpu_load_1m=reading(0, "milliload"),
        ),
    )


def install():
    from spl.daemon import host_resources, host_telemetry

    host_resources.HostAuthority.__init__.__kwdefaults__ = {"sample": sample}

    def forbidden(*args, **kwargs):
        raise AssertionError("actual inventory forbidden in compatibility42")

    host_telemetry.inventory = forbidden

    def command(argv):
        if len(argv) == 5 and argv[:2] == ["/bin/ps", "-p"] and argv[3:] == ["-o", "rss="]:
            return "10240"
        return forbidden(argv)

    host_telemetry.command = command
