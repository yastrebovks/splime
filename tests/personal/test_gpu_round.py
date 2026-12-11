"""GPU round RED cases: fail closed output, device budget and live rescan."""

import pytest
from spl.personal.model_catalog import ModelError


def test_empty_final_is_failed_but_empty_tool_content_is_valid():
    from spl.personal.local_ai import validate_final_answer

    with pytest.raises(ModelError, match="empty_model_answer"):
        validate_final_answer("  ", [])
    validate_final_answer("", [{"name": "add", "arguments": {}}])
    validate_final_answer("42", [])


def test_discrete_offload_counts_ram_and_vram_separately():
    from spl.personal.gpu import offload_plan

    gpu = {"id": "0", "backend": "Vulkan", "available": True, "unified_memory": False, "memory_bytes": 8 << 30}
    p = offload_plan(
        {"bytes": 12 << 30, "layers": 40},
        {"terms": {"resident_bytes": 15 << 30, "kv_bytes": 1 << 30, "workspace_bytes": 1 << 29, "recurrent_bytes": 0}},
        gpu,
        "auto",
        -1,
        0,
    )
    assert 0 < p["layers"] < 40 and 0 < p["vram_bytes"] <= 8 << 30
    assert p["ram_bytes"] + p["vram_bytes"] == 15 << 30
    q = offload_plan(
        {"bytes": 12 << 30, "layers": 40},
        {"terms": {"resident_bytes": 15 << 30, "kv_bytes": 1 << 30, "workspace_bytes": 1 << 29, "recurrent_bytes": 0}},
        gpu,
        "auto",
        -1,
        8 << 30,
    )
    assert q["layers"] == 0 and q["backend"] == "CPU"


def test_unified_memory_is_not_reserved_twice():
    from spl.personal.gpu import offload_plan

    p = offload_plan(
        {"bytes": 3 << 30, "layers": 32},
        {"terms": {"resident_bytes": 5 << 30}},
        {"id": "metal", "backend": "Metal", "available": True, "unified_memory": True},
        "auto",
        -1,
        0,
    )
    assert p["ram_bytes"] == 5 << 30 and p["vram_bytes"] == 0 and p["layers"] == -1


def test_partial_offload_keeps_projector_as_fixed_gpu_memory():
    from spl.personal.gpu import offload_plan

    profile = {"bytes": 1400, "projector_bytes": 400, "layers": 10}
    fit = {"terms": {"resident_bytes": 2000, "workspace_bytes": 100}}
    gpu = {"id": "0", "backend": "CUDA", "available": True, "memory_bytes": 1000}
    plan = offload_plan(profile, fit, gpu, "auto", -1)
    assert plan["layers"] == 5 and plan["vram_bytes"] == 1000 and plan["ram_bytes"] == 1000
    assert offload_plan(profile, fit, {**gpu, "memory_bytes": 499}, "auto", -1)["layers"] == 0


def test_no_toolkit_refuses_cuda_before_any_transfer(tmp_path):
    from spl.personal.gpu_runtime import check_cuda_build

    with pytest.raises(ModelError, match="CUDA toolkit"):
        check_cuda_build({"os": "Linux", "cuda": {"toolkit": None}}, tmp_path)


def test_hybrid_default_does_not_silently_select_integrated_gpu(monkeypatch):
    from spl.personal.gpu import selected_gpu, runtime_environment

    integrated = {"id": "card0", "discrete": False, "available": True, "backend": "Vulkan"}
    discrete = {"id": "card1", "discrete": True, "available": False}
    assert selected_gpu({"gpus": [integrated, discrete]}) is discrete
    discrete.update(available=True, backend="Vulkan", vendor="NVIDIA", hybrid=True, vulkan={"device": {"index": 1}})
    import json
    from types import SimpleNamespace

    monkeypatch.setattr("spl.personal.gpu.platform.system", lambda: "Linux")
    discrete.update(vendor_id=0x10DE, device_id=123, pci_bus="0000:01:00.0")
    monkeypatch.setattr(
        "spl.personal.gpu.subprocess.run",
        lambda *a, **kw: SimpleNamespace(stdout=json.dumps({"devices": [{**discrete, "index": 1}]})),
    )
    env = runtime_environment(discrete)
    assert env["GGML_VK_VISIBLE_DEVICES"] == "1" and env["__NV_PRIME_RENDER_OFFLOAD"] == "1"


def test_unrelated_vram_use_and_existing_reservations_are_not_double_subtracted():
    from spl.personal.gpu import offload_plan

    gpu = {
        "id": "x",
        "backend": "Vulkan",
        "available": True,
        "memory_bytes": 16 << 30,
        "available_memory_bytes": 7 << 30,
    }
    fit = {"terms": {"resident_bytes": 15 << 30, "kv_bytes": 1 << 30}}
    p = offload_plan({"bytes": 12 << 30, "layers": 40}, fit, gpu, "auto", -1, 4 << 30)
    assert p["vram_bytes"] <= 7 << 30 and p["vram_bytes"] > 3 << 30


def test_driver_change_invalidates_qualification_identity():
    from spl.personal.model_qualification import stable_hardware, digest
    from copy import deepcopy

    h = {
        "os": "Linux",
        "arch": "x86_64",
        "cpu": {},
        "memory": {"total_bytes": 64 << 30},
        "gpus": [
            {"id": "card0", "backend": "Vulkan", "driver": {"version": "580.1"}, "available_memory_bytes": 4 << 30}
        ],
    }
    old = digest(stable_hardware(h))
    changed = deepcopy(h)
    changed["gpus"][0]["available_memory_bytes"] = 1 << 30
    assert digest(stable_hardware(changed)) == old
    changed["gpus"][0]["driver"]["version"] = "590.1"
    assert digest(stable_hardware(changed)) != old


def test_source_archive_verification_fails_before_extraction(tmp_path):
    import tarfile
    import io
    from spl.personal.gpu_runtime import verify_source_archive

    packed = tmp_path / "source.tar.gz"
    with tarfile.open(packed, "w:gz") as tar:
        info = tarfile.TarInfo("root/CMakeLists.txt")
        info.size = 3
        tar.addfile(info, io.BytesIO(b"bad"))
    with pytest.raises(ModelError, match="source_tree_mismatch"):
        verify_source_archive(packed, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_parsers_on_attributed_real_linux_samples():
    from pathlib import Path
    from spl.gpu_hardware import parse_nvidia_xml, parse_driver, parse_rocm, parse_vulkan_summary

    root = Path(__file__).parent / "fixtures/gpu"
    n = parse_nvidia_xml((root / "nvidia-smi.xml").read_text())
    assert n and n[0]["name"] == "NVIDIA GeForce RTX 3060" and n[0]["memory_bytes"] > 0
    assert parse_driver((root / "nvidia-version.txt").read_text()) == "580.105.08"
    assert parse_rocm((root / "rocminfo.txt").read_text())[0]["isa"] == "gfx900"
    v = parse_vulkan_summary((root / "vulkan-summary.txt").read_text())
    assert v["loader"] and "RX 7600" in v["devices"][0]["name"]


@pytest.mark.parametrize(
    "distro", [{"ID": "ubuntu"}, {"ID": "debian"}, {"ID": "fedora"}, {"ID": "arch"}, {"ID": "unknown"}]
)
def test_install_instructions_are_copyable_text_never_executed(distro):
    from spl.gpu_hardware import install_steps

    steps = install_steps({"vendor": "NVIDIA", "driver": {"installed": True, "loaded": False}, "hybrid": True}, distro)
    assert any("Secure Boot" in s for s in steps["steps"])
    assert any("PRIME" in s for s in steps["steps"])
    assert all(l["url"].startswith("https://") for l in steps["links"])
    assert "never executes" in steps["commands_notice"]


def test_identical_vulkan_devices_require_exact_pci_identity():
    from spl.gpu_hardware import classify

    gpu = {
        "vendor": "NVIDIA",
        "vendor_id": 0x10DE,
        "device_id": 123,
        "pci_bus": "0000:02:00.0",
        "name": "GPU",
        "driver": {"installed": True, "loaded": True},
    }
    devices = [
        {
            "vendor_id": 0x10DE,
            "device_id": 123,
            "name": "GPU",
            "device_type": 2,
            "pci_bus": f"0000:0{i + 1}:00.0",
            "index": i,
        }
        for i in range(2)
    ]
    assert classify(dict(gpu), {"loader": True, "devices": devices}, [])["vulkan"]["device"]["index"] == 1
    for d in devices:
        d.pop("pci_bus")
    assert classify(dict(gpu), {"loader": True, "devices": devices}, [])["state"] == "Needs software"


@pytest.mark.parametrize(
    "installed,loaded,loader,icd,reason",
    [
        (False, False, False, False, "Install a driver"),
        (True, False, True, True, "not loaded"),
        (True, True, False, False, "Vulkan loader"),
        (True, True, True, False, "device ICD"),
    ],
)
def test_software_absence_is_separate_from_detected_hardware(installed, loaded, loader, icd, reason):
    from spl.gpu_hardware import classify

    g = {
        "vendor": "NVIDIA",
        "vendor_id": 0x10DE,
        "device_id": 1,
        "name": "GPU",
        "driver": {"installed": installed, "loaded": loaded},
    }
    v = {
        "loader": loader,
        "devices": [{"index": 0, "vendor_id": 0x10DE, "device_id": 1, "device_type": 2, "name": "GPU"}] if icd else [],
    }
    result = classify(g, v, [])
    assert result["state"] == "Needs software" and reason in result["reason"] and result["backend"] is None


def test_off_selects_official_cpu_archive_on_linux_only():
    from spl.personal.gpu_runtime import official_runtime

    h = {"os": "Linux", "arch": "x86_64", "gpus": [{"backend": "Vulkan", "available": True, "discrete": True}]}
    assert official_runtime(h, use="off")["backend"] == "CPU"
    assert official_runtime(h, use="auto")["backend"] == "Vulkan"
    h.update(os="Darwin", arch="arm64", gpus=[{"backend": "Metal", "available": True, "unified_memory": True}])
    assert official_runtime(h, use="off")["backend"] == "Metal"


def test_compatibility_uses_separate_ram_and_vram_capacity():
    from spl.personal.local_ai import estimate

    host = {
        "memory": {"total_bytes": 16 << 30, "available_bytes": 12 << 30},
        "gpus": [
            {
                "id": "nvidia",
                "backend": "Vulkan",
                "available": True,
                "discrete": True,
                "memory_bytes": 24 << 30,
                "available_memory_bytes": 24 << 30,
            }
        ],
    }
    p = {"bytes": 18 << 30, "kv_bytes_per_token": 32768, "layers": 40, "quantization": "Q4"}
    gpu = estimate(p, host)
    cpu = estimate(p, host, gpu_use="off")
    assert cpu["capacity"]["status"] == "Won't fit on this computer"
    assert gpu["capacity"]["status"] == "Fits on this computer"
    assert gpu["gpu"]["vram_bytes"] > 0 and gpu["gpu"]["ram_bytes"] < 12 << 30


def test_rescan_marks_other_process_profiles_for_read_time_refresh(tmp_path, monkeypatch):
    from spl.hardware import hardware

    monkeypatch.setenv("SPL_MODEL_CACHE", str(tmp_path / "cache"))
    hardware(rescan=True)
    path = tmp_path / "cache/hardware-rescan.json"
    first = path.read_text()
    hardware(rescan=True)
    assert path.read_text() != first


@pytest.mark.parametrize("kind", ["traversal", "symlink", "duplicate"])
def test_source_archive_rejects_unsafe_members_before_writing(tmp_path, kind):
    import io
    import tarfile
    from spl.personal.gpu_runtime import verify_source_archive

    p = tmp_path / "source.tar.gz"
    with tarfile.open(p, "w:gz") as tar:
        m = tarfile.TarInfo("root/../../escape" if kind == "traversal" else "root/file")
        m.size = 1
        if kind == "symlink":
            m.type = tarfile.SYMTYPE
            m.linkname = "../../escape"
            tar.addfile(m)
        else:
            tar.addfile(m, io.BytesIO(b"a"))
            if kind == "duplicate":
                tar.addfile(m, io.BytesIO(b"a"))
    with pytest.raises(ModelError, match="source_archive_invalid"):
        verify_source_archive(p, tmp_path / "out")
    assert not (tmp_path / "out").exists() and not (tmp_path / "escape").exists()


def test_build_cancel_releases_hold_only_after_owned_process_end(tmp_path):
    import sys
    from types import SimpleNamespace
    from threading import RLock
    from spl.personal.cuda_build import CudaBuild
    from spl.personal.local_python.supervisor import OwnedProcess

    owner = SimpleNamespace(root=tmp_path, lock=RLock())
    build = CudaBuild(owner)
    process = OwnedProcess(tmp_path / "process", [sys.executable, "-I", "-c", "import time;time.sleep(30)"], timeout=60)
    build.process = process
    build.demand = {"memory_bytes": 4 << 30, "cpu_millicores": 1000, "processes": 2}
    build.state.update(state="building", end_confirmed=False)
    assert build.cancel()["state"] == "cancelling" and build.reservation()["memory_bytes"] == 4 << 30
    build.close()
    assert (
        build.state["end_confirmed"] and process.process.poll() is not None and build.reservation()["memory_bytes"] == 0
    )


def test_rocm_requires_pinned_runtime_gpu_target_and_falls_back_to_vulkan(monkeypatch):
    from spl.gpu_hardware import classify

    monkeypatch.setattr("spl.gpu_hardware.text", lambda _: "10.0.0")
    g = {
        "vendor": "AMD",
        "vendor_id": 0x1002,
        "device_id": 0x6868,
        "name": "Device 6868",
        "driver": {"installed": True, "loaded": True},
    }
    v = {
        "loader": True,
        "devices": [{"vendor_id": 0x1002, "device_id": 0x6868, "index": 0, "name": "Device 6868", "device_type": 2}],
    }
    old = classify(dict(g), v, [{"isa": "gfx900", "name": "Device 6868", "device_id": 0x6868}])
    assert old["backend"] == "Vulkan" and not old["rocm"]["supported"]
    current = classify(dict(g), v, [{"isa": "gfx1100", "name": "Device 6868", "device_id": 0x6868}])
    assert current["backend"] == "ROCm" and current["rocm"]["supported"]
    assert (
        classify(dict(g), v, [{"isa": "gfx1100", "name": "Device 6868", "device_id": 0x6868}], arch="aarch64")[
            "backend"
        ]
        == "Vulkan"
    )


def test_prime_reordering_rebinds_the_same_physical_gpu():
    from spl.personal.gpu import vulkan_index

    gpu = {"vendor_id": 0x10DE, "device_id": 123, "pci_bus": "0000:02:00.0"}
    devices = [
        {"vendor_id": 0x10DE, "device_id": 123, "pci_bus": "0000:02:00.0", "index": 0},
        {"vendor_id": 0x8086, "device_id": 456, "pci_bus": "0000:00:02.0", "index": 1},
    ]
    assert vulkan_index(gpu, devices) == 0
    with pytest.raises(ModelError, match="identity_unproven"):
        vulkan_index(gpu, devices[1:])


def test_cuda_pins_uuid_instead_of_an_ambiguous_ordinal():
    from spl.personal.gpu import runtime_environment

    gpu = {"backend": "CUDA", "cuda_uuid": "GPU-11111111-2222-3333-4444-555555555555"}
    assert runtime_environment(gpu)["CUDA_VISIBLE_DEVICES"] == gpu["cuda_uuid"]
    with pytest.raises(ModelError, match="uuid_unavailable"):
        runtime_environment({"backend": "CUDA", "nvidia_index": 0})


def test_hybrid_launch_probe_failure_is_actionable_without_fallback(monkeypatch):
    import subprocess
    from spl.personal.gpu import runtime_environment
    from spl.personal.local_python.service import PythonFailure

    monkeypatch.setattr("spl.personal.gpu.platform.system", lambda: "Linux")

    def timeout(*a, **kw):
        raise subprocess.TimeoutExpired("isolated probe", 5)

    monkeypatch.setattr("spl.personal.gpu.subprocess.run", timeout)
    with pytest.raises(PythonFailure) as error:
        runtime_environment(
            {"backend": "Vulkan", "vendor": "NVIDIA", "hybrid": True, "vulkan": {"device": {"index": 1}}}
        )
    assert error.value.code == "gpu_device_identity_unproven" and "no integrated GPU" in error.value.public_message


def test_pci_gpu_is_detected_before_driver_creates_drm_nodes(tmp_path, monkeypatch):
    from pathlib import Path
    import spl.gpu_hardware as h

    device = tmp_path / "sys/bus/pci/devices/0000:01:00.0"
    device.mkdir(parents=True)
    for key, value in {"vendor": "0x10de", "device": "0x2484", "class": "0x030200"}.items():
        (device / key).write_text(value)

    def mapped(value):
        p = Path(value)
        return tmp_path / str(p).lstrip("/") if str(p).startswith(("/sys", "/proc", "/etc", "/opt")) else p

    monkeypatch.setattr(h, "Path", mapped)
    monkeypatch.setattr(h, "read", lambda command: "")
    monkeypatch.setattr(h.shutil, "which", lambda _: None)
    h.linux_gpus.cache_clear()
    try:
        g = h.linux_gpus("before-driver")[0]
        assert g["vendor"] == "NVIDIA" and g["pci_bus"] == "0000:01:00.0" and g["state"] == "Needs software"
        assert not g["driver"]["installed"] and "Install a driver" in g["reason"]
    finally:
        h.linux_gpus.cache_clear()


def test_nvidia_smi_hardware_survives_hidden_drm_and_pci_sysfs(tmp_path, monkeypatch):
    from pathlib import Path
    import spl.gpu_hardware as h

    sample = (Path(__file__).parent / "fixtures/gpu/nvidia-smi.xml").read_text()

    def mapped(value):
        p = Path(value)
        return tmp_path / str(p).lstrip("/") if str(p).startswith(("/sys", "/proc", "/etc", "/opt")) else p

    monkeypatch.setattr(h, "Path", mapped)
    monkeypatch.setattr(h, "read", lambda command: sample if command == ["nvidia-smi", "-q", "-x"] else "")
    monkeypatch.setattr(h.shutil, "which", lambda name: "/usr/bin/nvidia-smi" if name == "nvidia-smi" else None)
    h.linux_gpus.cache_clear()
    try:
        g = h.linux_gpus("hidden-sysfs")[0]
        assert g["name"] == "NVIDIA GeForce RTX 3060" and g["driver"]["installed"] and g["driver"]["loaded"]
        assert g["memory_bytes"] > 0 and g["state"] == "Needs software" and "Vulkan loader" in g["reason"]
    finally:
        h.linux_gpus.cache_clear()


def test_verified_cuda_can_run_without_a_vulkan_icd(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from threading import RLock
    from spl.personal.cuda_build import CudaBuild
    from spl.personal.local_python.environment import write_json
    from spl.personal.local_ai import LocalAI

    host = {
        "os": "Linux",
        "arch": "x86_64",
        "gpus": [
            {
                "id": "card0",
                "vendor": "NVIDIA",
                "backend": None,
                "available": False,
                "state": "Needs software",
                "discrete": True,
                "driver": {"loaded": True, "version": "580"},
                "cuda": {"driver_max_version": "13.0"},
                "vulkan": {"icd_visible": False},
            }
        ],
    }
    owner = object.__new__(LocalAI)
    owner.root = tmp_path
    owner.lock = RLock()
    owner.model_owner = None
    owner.runtimes = {}
    owner.embedding = None
    owner.download_thread = None
    owner.service = SimpleNamespace(
        host=SimpleNamespace(policy=lambda: {"limits": {"gpu_device": -1, "gpu_use": "auto"}})
    )
    owner.snapshot = {"runtime": {"backend": "CPU"}}
    owner.cuda_build = CudaBuild(owner)
    binary = tmp_path / "checked-server"
    binary.write_bytes(b"not executed")
    runtime = {"backend": "CUDA", "built": True, "sha256": "f" * 64, "binary": str(binary)}
    record = {"gpu_id": "card0", "driver": host["gpus"][0]["driver"], "binary": str(binary), "runtime": runtime}
    write_json(owner.cuda_build.root / "ready.json", record)
    assert owner.cuda_build.runtime(host) is None, "Unproven cached CUDA was marked ready"
    record["proof"] = {"backend": "CUDA", "gpu_verified": True, "offloaded_layers": 25}
    write_json(owner.cuda_build.root / "ready.json", record)
    assert owner.cuda_build.runtime(host) == runtime
    monkeypatch.setattr("spl.personal.local_ai.hardware", lambda **kw: host)
    view = owner.hardware_view()
    assert view["gpus"][0]["state"] == "Ready" and view["gpus"][0]["backend"] == "CUDA"
    assert view["gpus"][0]["vulkan"]["icd_visible"] is False
    assert view["selected_runtime"]["fingerprint"] == "f" * 64


def test_build_api_explains_missing_toolkit_before_model_or_network_access(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from threading import RLock
    from spl.personal.cuda_build import CudaBuild
    from spl.personal.local_python.service import PythonFailure

    def no_model(_):
        raise AssertionError("Model must not be touched before prerequisites")

    build = CudaBuild(SimpleNamespace(root=tmp_path, lock=RLock(), profile=no_model))
    monkeypatch.setattr("spl.personal.cuda_build.hardware", lambda: {"os": "Linux", "cuda": {"toolkit": None}})
    with pytest.raises(PythonFailure) as error:
        build.start({"consent": True, "profile_id": "qwen3.5-0.8b"})
    assert error.value.code == "cuda_build_prerequisites" and "CUDA toolkit" in error.value.public_message
    assert build.thread is None and build.state["state"] == "not_built" and build.state["end_confirmed"]


def test_positive_zero_layer_fallback_is_refused_but_missing_proof_stays_unverified():
    from spl.personal.gpu import validate_gpu_offload

    with pytest.raises(ModelError, match="gpu_offload_refused"):
        validate_gpu_offload({"offloaded_layers": 0}, -1)
    validate_gpu_offload({"offloaded_layers": None}, -1)
    validate_gpu_offload({"offloaded_layers": 0}, 0)
    validate_gpu_offload({"offloaded_layers": 25}, -1)


def test_amd_integrated_observation_includes_shared_gpu_memory(tmp_path):
    from spl.personal.gpu import memory_observation

    (tmp_path / "mem_info_vram_used").write_text("0")
    (tmp_path / "mem_info_gtt_used").write_text(str(1 << 30))
    observed = memory_observation(
        {"vendor": "AMD", "backend": "Vulkan", "unified_memory": True, "sysfs_device": str(tmp_path)}, None
    )
    assert observed["bytes"] == 1 << 30 and "shared GTT" in observed["source"] and "whole device" in observed["scope"]


@pytest.mark.parametrize("case", ["reordered", "missing", "ambiguous", "wrong-pci", "duplicate-pci"])
def test_linux_prime_probe_rebinds_or_refuses_unproven_identity(monkeypatch, case):
    import json
    from types import SimpleNamespace
    from spl.personal.gpu import runtime_environment
    from spl.personal.local_python.service import PythonFailure

    monkeypatch.setattr("spl.personal.gpu.platform.system", lambda: "Linux")
    gpu = {
        "vendor": "NVIDIA",
        "backend": "Vulkan",
        "hybrid": True,
        "vendor_id": 0x10DE,
        "device_id": 123,
        "pci_bus": "0000:02:00.0",
        "vulkan": {"device": {"index": 1}},
    }
    device = {"vendor_id": 0x10DE, "device_id": 123, "pci_bus": "0000:02:00.0", "index": 0}
    devices = {
        "reordered": [device, {"vendor_id": 0x8086, "device_id": 456, "index": 1}],
        "missing": [],
        "ambiguous": [{**device, "pci_bus": None}, {**device, "pci_bus": None, "index": 1}],
        "wrong-pci": [{**device, "pci_bus": "0000:03:00.0"}],
        "duplicate-pci": [device, {**device, "index": 1}],
    }[case]
    calls = []

    def probe(command, **kw):
        calls.append(command)
        assert kw["env"]["__NV_PRIME_RENDER_OFFLOAD"] == "1"
        return SimpleNamespace(stdout=json.dumps({"devices": devices}))

    monkeypatch.setattr("spl.personal.gpu.subprocess.run", probe)
    if case == "reordered":
        assert runtime_environment(gpu)["GGML_VK_VISIBLE_DEVICES"] == "0"
    else:
        with pytest.raises(PythonFailure) as error:
            runtime_environment(gpu)
        assert error.value.code == "gpu_device_identity_unproven"
    assert len(calls) == 1 and calls[0][-1] == "spl.gpu_probe"
