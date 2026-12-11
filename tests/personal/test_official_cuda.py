"""Official CUDA: pinned pairs, independent consent and conservative selection."""

from copy import deepcopy
import io
import tarfile
import hashlib
from pathlib import Path
import pytest
from spl.personal.model_catalog import ModelError
from .test_local_python import python_service as python_service


def host(driver="620.73.04", maximum="13.5", capability="8.6", arch="x86_64"):
    return {
        "os": "Linux",
        "arch": arch,
        "gpus": [
            {
                "id": "card1",
                "vendor": "NVIDIA",
                "name": "Laptop GPU",
                "discrete": True,
                "compute_capability": capability,
                "driver": {"installed": True, "loaded": True, "version": driver},
                "cuda": {"driver_max_version": maximum, "toolkit": None},
                "available": True,
                "backend": "Vulkan",
                "vulkan": {"loader": True, "icd_visible": True, "device": {"index": 0}},
            }
        ],
    }


@pytest.mark.parametrize(
    "driver,maximum,capability,arch,expected",
    [
        ("620.73.04", "13.5", "8.6", "x86_64", "13.5"),
        ("580.196.07", "13.0", "8.6", "x86_64", "12.8"),
        ("620.73.04", "13.5", "6.1", "x86_64", "12.8"),
        ("620.73.04", "13.5", "5.2", "x86_64", "12.8"),  # compiled compute_50 PTX
        ("620.73.04", "13.5", "9.0", "aarch64", "13.5"),
        ("550.54.14", "12.4", "8.6", "x86_64", None),
        ("620.73.04", "13.5", "3.5", "x86_64", None),
        ("620.73.04", "13.5", "6.1", "aarch64", None),
    ],
)
def test_official_variant_uses_driver_api_and_compiled_architectures(driver, maximum, capability, arch, expected):
    from spl.personal.gpu_runtime import cuda_offer

    value = cuda_offer(host(driver, maximum, capability, arch))
    assert (value["runtime"]["cuda_version"] if value["runtime"] else None) == expected
    assert value["reason"] and value["variants"]
    if expected:
        runtime = value["runtime"]
        assert len(runtime["artifacts"]) == 2
        assert runtime["bytes"] == sum(f["bytes"] for f in runtime["artifacts"])
        assert all(
            len(f["sha256"]) == 64 and f["sources"][0].startswith("https://github.com/ggml-org/llama.cpp/")
            for f in runtime["artifacts"]
        )


def test_unconsented_cuda_does_not_displace_vulkan_and_does_not_need_toolkit():
    from spl.personal.gpu_runtime import runtime_choice, cuda_offer

    h = host()
    offer = cuda_offer(h)
    assert offer["runtime"] and h["gpus"][0]["cuda"]["toolkit"] is None
    runtime, reason = runtime_choice(h)
    assert runtime["backend"] == "Vulkan" and "consent" in reason.lower()
    runtime, reason = runtime_choice(h, installed_cuda=offer["runtime"])
    assert runtime["backend"] == "CUDA"


def test_loaded_driver_is_mandatory_and_missing_facts_are_explained():
    from spl.personal.gpu_runtime import cuda_offer

    for key in ("version", "loaded"):
        h = host()
        h["gpus"][0]["driver"].pop(key)
        result = cuda_offer(h)
        assert result["runtime"] is None and "driver" in result["reason"].lower()
    h = host()
    h["gpus"][0]["compute_capability"] = None
    assert "compute capability" in cuda_offer(h)["reason"].lower()


def test_unknown_gpu_has_no_unhelpful_install_commands():
    from spl.gpu_hardware import install_steps, classify

    gpu = classify(
        {
            "vendor": "Unknown",
            "vendor_id": 0x1AF4,
            "device_id": 0x1050,
            "name": "Virtio GPU",
            "driver": {"installed": False, "loaded": False},
        },
        {"loader": False, "devices": []},
        [],
    )
    assert (
        gpu["state"] == "Unsupported"
        and gpu["reason"] == "This GPU has no supported llama.cpp backend. Models run on CPU"
    )
    result = install_steps(gpu, {"ID": "fedora"})
    assert result["steps"] == ["This GPU has no supported llama.cpp backend. Models run on CPU"]
    assert result["commands"] == []


@pytest.mark.parametrize("distro", ["ubuntu", "debian", "fedora", "arch"])
@pytest.mark.parametrize("vendor", ["NVIDIA", "AMD", "Intel"])
def test_install_commands_and_links_match_vendor(distro, vendor):
    from spl.gpu_hardware import install_steps

    value = install_steps({"vendor": vendor, "state": "Needs software", "driver": {"installed": False}}, {"ID": distro})
    assert value["links"] and all(link["url"].startswith("https://") for link in value["links"])
    commands = " ".join(value["commands"])
    if vendor == "NVIDIA":
        assert "nvidia" in commands or "ubuntu-drivers" in commands
        assert any("toolkit is not needed" in step.lower() for step in value["steps"])
        if distro == "fedora":
            assert "akmod-nvidia" in commands and "xorg-x11-drv-nvidia-cuda" in commands
            assert any("Secure Boot" in step for step in value["steps"])
    else:
        assert "nvidia" not in commands
    assert all("overclocking" not in link["url"] for link in value["links"])


def pair(tmp_path, *, missing=False, collision=False):
    from spl.personal.gpu_runtime import cuda_spec

    runtime = cuda_spec("13.5", "x86_64")
    archives = []
    for i, files in enumerate(
        (
            {"llama-server": b"never executed", **({"libcudart.so.13": b"collision"} if collision else {})},
            {
                n: b"library"
                for n in ("libcudart.so.13", "libcublas.so.13", "libcublasLt.so.13")
                if not (missing and n == "libcublasLt.so.13")
            },
        )
    ):
        path = tmp_path / str(i)
        with tarfile.open(path, "w:gz") as tar:
            for name, data in files.items():
                m = tarfile.TarInfo("bin/" + name)
                m.size = len(data)
                tar.addfile(m, io.BytesIO(data))
        runtime["artifacts"][i].update(bytes=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        archives.append(path)
    runtime["sha256"] = hashlib.sha256(str(runtime["artifacts"]).encode()).hexdigest()
    runtime["bytes"] = sum(f["bytes"] for f in runtime["artifacts"])
    return runtime, archives


def test_pair_publishes_only_complete_verified_runtime_and_can_be_reused(tmp_path):
    from spl.personal.official_cuda import install_pair

    runtime, archives = pair(tmp_path)
    cache = tmp_path / "cache"
    cache.mkdir()
    binary = install_pair(runtime, archives, cache)
    assert binary.read_bytes() == b"never executed"
    assert (binary.parent / "libcublasLt.so.13").is_file()
    assert install_pair(runtime, archives, cache) == binary
    assert len(list(cache.iterdir())) == 1


@pytest.mark.parametrize("defect", ["hash", "missing", "collision", "cancel"])
def test_pair_failure_never_publishes_half_runtime(tmp_path, defect):
    from spl.personal.official_cuda import install_pair

    runtime, archives = pair(tmp_path, missing=defect == "missing", collision=defect == "collision")
    cache = tmp_path / "cache"
    cache.mkdir()
    if defect == "hash":
        runtime["artifacts"][1]["sha256"] = "0" * 64
    calls = []

    def cancelled():
        calls.append(1)
        return defect == "cancel" and len(calls) > 4

    with pytest.raises(ModelError):
        install_pair(runtime, archives, cache, cancelled=cancelled)
    assert not list(cache.iterdir())


def test_cuda_pair_cache_is_invalidated_by_driver_variant_and_file_changes(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from threading import RLock
    from spl.personal.official_cuda import OfficialCuda, install_pair

    runtime, archives = pair(tmp_path)
    cache = tmp_path / "cache"
    cache.mkdir()
    owner = SimpleNamespace(
        root=tmp_path,
        cache=cache,
        lock=RLock(),
        service=SimpleNamespace(host=SimpleNamespace(policy=lambda: {"limits": {}})),
    )
    cuda = OfficialCuda(owner)
    monkeypatch.setattr(
        "spl.personal.official_cuda.cuda_offer",
        lambda h, d: {
            "variants": [{"eligible": h["gpus"][0]["driver"]["version"] == "620.73.04", "cuda_version": "13.5"}]
        },
    )
    monkeypatch.setattr("spl.personal.official_cuda.cuda_spec", lambda *a: runtime)
    for f, p in zip(runtime["artifacts"], archives):
        p.rename(cuda._artifact(f))
    archives = [cuda._artifact(f) for f in runtime["artifacts"]]
    binary = install_pair(runtime, archives, cache)
    assert cuda.installed(host())["sha256"] == runtime["sha256"]
    assert cuda.installed(host("580.196.07", "13.0")) is None
    (binary.parent / "libcublas.so.13").write_bytes(b"changed")
    assert cuda.installed(host(), verify=True) is None


@pytest.mark.parametrize(
    "value,code",
    [
        (None, "consent_required"),
        ({"consent": False, "runtime_digest": "x"}, "consent_required"),
        ({"consent": True, "runtime_digest": "old"}, "cuda_runtime_changed"),
    ],
)
def test_exact_pair_consent_precedes_any_transfer(tmp_path, monkeypatch, value, code):
    from types import SimpleNamespace
    from threading import RLock
    from spl.personal.official_cuda import OfficialCuda
    from spl.personal.local_python.service import PythonFailure

    owner = SimpleNamespace(
        root=tmp_path,
        cache=tmp_path,
        lock=RLock(),
        service=SimpleNamespace(
            local_python=SimpleNamespace(_mutation=lambda: None), host=SimpleNamespace(policy=lambda: {"limits": {}})
        ),
    )
    cuda = OfficialCuda(owner)
    monkeypatch.setattr(cuda, "_host", host)
    monkeypatch.setattr(cuda, "_fetch", lambda *_: pytest.fail("Consent must precede transfer"))
    with pytest.raises(PythonFailure) as error:
        cuda.start(value)
    assert error.value.code == code and cuda.thread is None


def test_mac_refuses_official_cuda_before_thread_or_transfer(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from threading import RLock
    from spl.personal.official_cuda import OfficialCuda
    from spl.personal.local_python.service import PythonFailure

    owner = SimpleNamespace(
        root=tmp_path,
        cache=tmp_path,
        lock=RLock(),
        service=SimpleNamespace(
            local_python=SimpleNamespace(_mutation=lambda: None), host=SimpleNamespace(policy=lambda: {"limits": {}})
        ),
    )
    cuda = OfficialCuda(owner)
    monkeypatch.setattr(cuda, "_host", lambda: {**host(), "os": "Darwin"})
    with pytest.raises(PythonFailure) as error:
        cuda.start({"consent": True, "runtime_digest": "x"})
    assert error.value.code == "cuda_runtime_unavailable" and cuda.thread is None


def test_fallback_order_is_visible_and_excludes_failed_pins():
    from spl.personal.gpu_runtime import cuda_offer, runtime_choice

    h = host()
    official = cuda_offer(h)["runtime"]
    vulkan = runtime_choice(h)[0]
    assert runtime_choice(h, installed_cuda=official, rejected=[official["sha256"]])[0] == vulkan
    assert (
        runtime_choice(h, installed_cuda=official, rejected=[official["sha256"], vulkan["sha256"]])[0]["backend"]
        == "CPU"
    )


@pytest.mark.parametrize("ended", [True, False])
def test_load_retries_before_dispatch_only_after_positive_end(monkeypatch, ended):
    from spl.personal.local_ai import LocalAI
    from spl.personal.local_python.service import PythonFailure
    from threading import Event, Lock
    from types import SimpleNamespace

    runtime = object.__new__(LocalAI)
    runtime.model_owner = SimpleNamespace()
    runtime.stopping = Event()
    runtime.request_lock = Lock()
    runtime.loaded = None
    runtime.snapshot = {"runtime": {"backend": "CUDA", "official_cuda": True, "sha256": "cuda"}}
    runtime.last_runtime = {"exit_confirmed": ended}
    events = []
    cuda = SimpleNamespace(selection={"failures": []}, failed=lambda *a: events.append("record reason"))
    runtime.model_owner.official_cuda = cuda

    def load(*a, **kw):
        events.append(runtime.snapshot["runtime"]["backend"])
        if runtime.snapshot["runtime"]["backend"] == "CUDA":
            raise PythonFailure("gpu_initialization_failed", 409, "CUDA startup refused")
        return {"state": "loaded"}

    def refresh():
        runtime.snapshot["runtime"] = {"backend": "Vulkan", "sha256": "vk"}

    monkeypatch.setattr(runtime, "_load", load)
    monkeypatch.setattr(runtime, "refresh_backend", refresh)
    monkeypatch.setattr(runtime, "_cached_fallback", lambda *a: events.append("prepared fallback"))
    monkeypatch.setattr("spl.personal.local_ai.hardware", host)
    if ended:
        assert runtime.load({"profile_id": "m"}) == {"state": "loaded"}
        assert events == ["CUDA", "record reason", "prepared fallback", "Vulkan"]
    else:
        with pytest.raises(PythonFailure, match="gpu_initialization_failed"):
            runtime.load({"profile_id": "m"})
        assert events == ["CUDA"]


def test_cuda_verification_uses_only_owned_compute_app_vram(monkeypatch):
    from types import SimpleNamespace
    from spl.personal.gpu import confirmed_observation

    calls = []
    monkeypatch.setattr(
        "spl.personal.gpu.psutil.Process", lambda _: SimpleNamespace(children=lambda **kw: [SimpleNamespace(pid=42)])
    )

    def run(command, **kw):
        calls.append(command)
        return SimpleNamespace(
            stdout="99, 2000\n42, 16\n" if "--query-compute-apps=pid,used_gpu_memory" in command else ""
        )

    monkeypatch.setattr("spl.personal.gpu.subprocess.run", run)
    fact = {"offloaded_layers": 25, "gpu_observation": "Layers observed."}
    gpu = {"backend": "CUDA", "vendor": "NVIDIA"}
    server = SimpleNamespace(identity={"pid": 1})
    r = confirmed_observation(fact, gpu, server, 25)
    assert r["gpu_verified"] and r["gpu_memory"]["bytes"] == 16 << 20
    monkeypatch.setattr("spl.personal.gpu.subprocess.run", lambda command, **kw: SimpleNamespace(stdout="99, 2000\n"))
    assert not confirmed_observation(fact, gpu, server, 25)["gpu_verified"]
    assert not any("pmon" in call for call in calls)


def test_every_pair_pin_matches_official_release_api_excerpt():
    import json
    from spl.personal.gpu_runtime import CUDA_ASSETS, cuda_spec

    upstream = json.loads((Path(__file__).parent / "fixtures/gpu/cuda-release.json").read_text())
    assets = {a["name"]: a for a in upstream["assets"]}
    assert len(assets) == 6
    for cuda, arch in CUDA_ASSETS:
        for file in cuda_spec(cuda, arch)["artifacts"]:
            assert file["bytes"] == assets[file["name"]]["size"]
            assert "sha256:" + file["sha256"] == assets[file["name"]]["digest"]
            assert file["sources"] == [assets[file["name"]]["browser_download_url"]]


def test_cuda_variant_change_marks_a_successful_qualification_stale(python_service, tmp_path):
    from spl.personal.model_qualification import Qualifications
    from spl.personal.gpu_runtime import cuda_spec
    from spl.personal.validation import new_id
    import time

    ai = python_service.service.local_ai
    ai.cache = tmp_path / "qual-cache"
    ai.cache.mkdir()
    q = Qualifications(ai)
    h = {**host(), "cpu": {}, "memory": {"total_bytes": 64 << 30}}
    ai.snapshot["runtime"] = cuda_spec("12.8", "x86_64")
    key, _ = q.identity("qwen3.5-4b", h)
    entity = new_id()
    q.jobs[entity] = {
        "id": entity,
        "profile_id": "qwen3.5-4b",
        "created_at": time.time(),
        "state": "succeeded",
        "end_confirmed": True,
        "status": "Runs well",
        "identity_digest": key,
    }
    assert not q.summary("qwen3.5-4b", h)["stale"]
    ai.snapshot["runtime"] = cuda_spec("13.5", "x86_64")
    assert q.summary("qwen3.5-4b", h)["stale"]


def test_metal_setup_reason_never_offers_linux_cuda():
    from spl.personal.gpu_runtime import runtime_choice

    runtime, reason = runtime_choice(
        {"os": "Darwin", "arch": "arm64", "gpus": [{"backend": "Metal", "available": True, "unified_memory": True}]}
    )
    assert runtime["backend"] == "Metal" and "CUDA" not in reason


def test_cuda_close_does_not_read_hardware_or_policy_that_is_being_torn_down(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from threading import RLock
    from spl.personal.official_cuda import OfficialCuda

    cuda = OfficialCuda(SimpleNamespace(root=tmp_path, cache=tmp_path, lock=RLock()))
    monkeypatch.setattr(cuda, "view", lambda: pytest.fail("Closing must not read hardware or policy"))
    cuda.close()
    assert cuda.cancel_download.is_set() and cuda.reservation()["memory_bytes"] == 0


def test_old_driver_failure_cannot_silently_override_gpu_on(python_service, tmp_path, monkeypatch):
    from spl.personal.gpu_runtime import cuda_spec
    from spl.personal.local_python.service import PythonFailure

    ai = python_service.service.local_ai
    ai.service.placements.choose(
        "llama.cpp",
        {"placement": "host", "risk_tier": "A", "confirmations": ["host_not_isolated"], "engine_version": "b12722"},
    )
    h = {**host(), "memory": {"total_bytes": 64 << 30, "available_bytes": 32 << 30}}
    h["gpus"][0].update(available=False, backend=None)
    old = deepcopy(h)
    old["gpus"][0]["driver"]["version"] = "550.54.14"
    ai.official_cuda.failed(cuda_spec("12.8", "x86_64"), "Previous driver initialization failed", old)
    assert ai.official_cuda.rejected(h) == []
    profile = {**ai.profile("qwen3.5-4b"), "layers": 2, "bytes": 1, "files": [{"bytes": 1, "sha256": "f" * 64}]}
    weights = tmp_path / "weights"
    weights.write_bytes(b"x")
    policy = ai.service.host.policy()
    policy["limits"]["gpu_use"] = "on"
    monkeypatch.setattr(ai.service.host, "policy", lambda: policy)
    monkeypatch.setattr(ai.service.local_python, "_mutation", lambda: None)
    monkeypatch.setattr(ai, "profile", lambda _: profile)
    monkeypatch.setattr(ai, "model", lambda _: {"state": "ready", "hash_verified": True})
    monkeypatch.setattr(ai, "_artifact", lambda _: weights)
    monkeypatch.setattr(ai, "request_runtime", lambda **kw: (deepcopy(ai.snapshot["runtime"]), "CPU runtime fixture"))
    monkeypatch.setattr(ai, "hardware_view", lambda: h)
    monkeypatch.setattr("spl.personal.local_ai.hardware", lambda: h)
    monkeypatch.setattr(ai, "_make_room", lambda *a: pytest.fail("Stale failure permitted CPU admission with GPU On"))
    ai.snapshot["runtime"] = {**ai.snapshot["runtime"], "backend": "CPU"}
    with pytest.raises(PythonFailure) as error:
        ai._load({"profile_id": profile["id"]})
    assert error.value.code == "gpu_unavailable"
