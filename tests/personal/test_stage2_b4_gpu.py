"""Bounded native diagnostic fact, not a simulated hardware qualification."""

import json
import sys
import time
from spl.personal.local_python.supervisor import OwnedProcess


def test_native_offload_proof_survives_truncated_stderr_without_copying_other_text(tmp_path):
    command = [
        sys.executable,
        "-I",
        "-c",
        'import sys,time;sys.stderr.write("x"*70000+"\\nllm_load_tensors: offloaded 25/25 layers to GPU\\nprivate-fake-key-do-not-copy\\n");sys.stderr.flush();time.sleep(5)',
    ]
    process = OwnedProcess(tmp_path / "runtime", command, timeout=10)
    try:
        deadline = time.monotonic() + 3
        path = process.directory / "runtime-gpu.json"
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert path.exists(), "Native offload proof was discarded after the 64KB stderr cap"
        assert json.loads(path.read_text()) == {"offloaded_layers": 25, "total_layers": 25}
        assert (process.directory / "stderr.log").stat().st_size == 65536
        assert process.status()["logs_truncated"]
        assert "private-fake-key" not in path.read_text()
    finally:
        assert process.close()


def test_missing_offload_proof_is_unverified_instead_of_off(tmp_path):
    from spl.personal.local_ai import observed_gpu

    (tmp_path / "stderr.log").write_text("bounded log with no GPU summary")
    unknown = observed_gpu(tmp_path, -1)
    assert unknown["metal"] is None and unknown["offloaded_layers"] is None
    assert "unverified" in unknown["gpu_observation"].lower()
    disabled = observed_gpu(tmp_path, 0)
    assert disabled["metal"] is False and disabled["offloaded_layers"] == 0
    (tmp_path / "runtime-gpu.json").write_text('{"offloaded_layers":25,"total_layers":25}')
    assert observed_gpu(tmp_path, -1)["metal"] is True


def test_real_b12722_mtl_device_buffer_allocations_survive_log_cap(tmp_path, monkeypatch):
    """Numeric lines captured from GP47's actual M5 Max runtime, 2026-11-27."""
    lines = "load_tensors: offloaded 33/33 layers to GPU\nload_tensors: MTL0_Mapped model buffer size = 2603.50 MiB\nllama_kv_cache: MTL0 KV buffer size = 128.00 MiB\n"
    command = [
        sys.executable,
        "-I",
        "-c",
        'import sys,time;sys.stderr.write("x"*70000+"\\n"+' + repr(lines) + ");sys.stderr.flush();time.sleep(5)",
    ]
    process = OwnedProcess(tmp_path / "runtime", command, timeout=10)
    try:
        path = process.directory / "runtime-gpu-memory.json"
        deadline = time.monotonic() + 3
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        fact = json.loads(path.read_text())
        assert fact["buffers_bytes"]["MTL0_Mapped model"] == int(2603.5 * (1 << 20))
        assert fact["buffers_bytes"]["MTL0 KV"] == 128 << 20
        from spl.personal.gpu import memory_observation

        monkeypatch.setattr(
            "spl.personal.gpu.metal_system_memory", lambda: {"allocated_bytes": 3 << 30, "in_use_bytes": 2 << 30}
        )
        assert memory_observation({"backend": "Metal"}, process)["bytes"] > 2 << 30
    finally:
        assert process.close()
