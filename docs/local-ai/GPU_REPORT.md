# Official CUDA correction round — 2026-11-27

Complete; locally integrated into SDK `main` and Console `developing`; server `main` unchanged.
No CUDA archive downloaded/run on Mac, push, version/public-manifest/XERJ change.

| Check | Result / command |
| --- | --- |
| RED→GREEN | Variant/consent, instructions, PRIME identity, UI, teardown and stale-driver fallback |
| GPU/client L1 | PASS113 macOS; PASS90 Linux Docker; installed-wheel ru_RU PASS110 |
| Preparation/restart L1 | PASS106; controlled clocks, original deadlines/guards/CAS retained; no retries or new skips |
| GP47 unchanged / GP48 | PASS; `python qa/golden/gp47_gpu_metal.py` / `python qa/golden/gp48_cuda_consent.py` |
| Changed-screen browser | PASS; `python qa/golden/browser_gpu.py`; 1440 dark/375, axe critical/serious0, no overflow |
| Full macOS + Docker | **PASS63.47min**; `python -B qa/golden/run_macos_full.py --with-docker`:47 golden, SDK4685 PASS/33 existing SKIP/5 warnings, server1188 PASS, Console1087 PASS |

| Official variant | Driver / architecture rule | Exact pair size; SHA256 |
| --- | --- | --- |
| 12.8 x64 | loaded≥525.60.13, advertised API≥12.8; SM50 PTX upwards, exact120a | 814934755 bytes; [both SHA256](CUDA_RUNTIME.md) |
| 13.5 x64 | loaded≥580, advertised API≥13.5; SM75 PTX upwards, exact120a/121a | 668988989 bytes; [both SHA256](CUDA_RUNTIME.md) |
| 13.5 arm64 | same13.5 rule; no12.8 arm64 archive | 779706911 bytes; [both SHA256](CUDA_RUNTIME.md) |

[Sources, exact targets, driver/PTX rules, licenses and six full pins](CUDA_RUNTIME.md).
Setup/CLI/SDK require separate exact-pair consent; both archives verify before atomic publication.
Auto retains Vulkan until consent. CUDA→Vulkan→CPU fallback records reasons, requires positive END
and prepared pins; missing files need explicit setup. CUDA proof needs layers plus owned compute-app
VRAM. Rescan preserves loaded backends, invalidates changed qualification identities, and confirms
with live timed status. Fedora NVIDIA/MOK guidance fixed; Unsupported GPUs get no commands.

Linux L1: existing `splime-l3:debian13` (Python3.13/ps), project read-only, evidence writable;
ephemeral venv with wheel dependencies + pytest/pytest-asyncio; no GPU/model/CUDA/system packages
installed. Minimal python:3.13-slim lacked ps. Containers removed; no persistent test volumes.
**Real Linux NVIDIA CPU/Vulkan/CUDA measurements: NOT_RUN**; [owner command/consent flags](../../qa/golden/README.md#linux-nvidia-owner-acceptance).

First full gate completed uninterrupted: GP31 branch, invalid-policy teardown, synthetic 1s deadline
and watchdog/CAS race failed. Fixed before the complete repeat; [first logs](../../../qa/evidence/cuda-official/failed-gate-1/)
retained. The green repeat was uninterrupted, with no subsequent test subsets.

Time: implementation07:56–08:37 and09:53–10:00 UTC (L1 interleaved); verification: final targeted
batch128s, GPU113/90≈7s, GP4751s, browser smoke; full L2 **75.47min FAIL +63.47min PASS**.
[Evidence](../../../qa/evidence/cuda-official/):7 PNG (6 after +1 before), gzip logs, <2MiB; prior report retained.
