# Official Linux CUDA runtime — b12722

Reviewed 2026-11-27. No CUDA archive downloaded or executed on Mac. Linux NVIDIA
execution remains **NOT_RUN** pending the owner report. This is a private native
runtime overlay; published release manifests and all version numbers are unchanged.

| Variant | llama bytes / SHA256 | cudart bytes / SHA256 | Total bytes |
| --- | --- | --- | --- |
| 12.8 x64 | 220557912 / `98bd142911d8efa1da39819e74bc9443d99c8e0d7125fde435b75e26c253fee3` | 594376843 / `0735c0748e48494694dc183a5009199eb949723e7a14968578c49f8415185c18` | 814934755 |
| 13.5 x64 | 224910033 / `bed377f46228a28637c51c57049acfcc69980660e6b610013eaf4ebdc3377710` | 444078956 / `f23133fe0739124ea5add75b520001870d2cec514d3061004ef519741d8ce8b0` | 668988989 |
| 13.5 arm64 | 219833587 / `5da054ee72a3bee48d3c7f8cb15f7756d8c6ba76508bec2b73fa3d9db960ab02` | 559873324 / `4c6b8772e1cae152f67ccf4013b6ca6375fd10821bcf92569812aca13d0e8423` | 779706911 |

Names/URLs/digests/sizes are from the [official GitHub release asset API](https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/b12722).
A compact attributed [API excerpt](../../tests/personal/fixtures/gpu/cuda-release.json)
is tested against every pin. Pair identity is SHA256 of the ordered individual
SHA256/size pairs; installation verifies both full archives before publishing a
staged directory by rename. Bundled libcudart/libcublas/libcublasLt must all exist.
Runtime file hashes are verified again at load and Rescan; ordinary status reads
use file signatures. Cancellation/failure cannot publish a partial ready runtime.
The llama code is MIT; the bundled CUDA redistributables have NVIDIA license terms.

| Variant | Driver rule | Pinned CMake targets |
| --- | --- | --- |
| 12.8 | loaded NVIDIA driver ≥525.60.13 **and** `nvidia-smi` maximum CUDA API ≥12.8 | `50-virtual 61-virtual 70-virtual 75-virtual 80-virtual 86-real 89-real 90-virtual 120a-real` |
| 13.5 | loaded NVIDIA driver ≥580.0.0 **and** maximum CUDA API ≥13.5 | `75-virtual 80-virtual 86-real 89-real 90-virtual 103-real 120a-real 121a-real` |

[release.yml at e6443bd](https://github.com/ggml-org/llama.cpp/blob/e6443bd7eb970d940b0669cd9ea0d82d91d620a1/.github/workflows/release.yml#L335-L455)
uses CUDA12.8.2/13.5.0, `GGML_NATIVE=OFF`, and no explicit architecture override.
The target sets therefore come from the [same commit's CMake defaults](https://github.com/ggml-org/llama.cpp/blob/e6443bd7eb970d940b0669cd9ea0d82d91d620a1/ggml/src/ggml-cuda/CMakeLists.txt#L21-L76).
The workflow bundles the three dereferenced CUDA libraries and `$ORIGIN` RPATH.

The family floors come from [NVIDIA minor compatibility](https://docs.nvidia.com/deploy/cuda-compatibility/latest/minor-version-compatibility.html)
and [CUDA12.8.2 release notes](https://docs.nvidia.com/cuda/archive/12.8.2/cuda-toolkit-release-notes/index.html).
These floors alone do **not** guarantee newer-toolkit PTX JIT. Requiring the
advertised API avoids assuming that restricted minor compatibility suffices:
12.8.2's corresponding driver is ≥570.211.01; CUDA13.5's corresponding branch is
R620 in the [current release notes](https://docs.nvidia.com/cuda/cuda-toolkit-release-notes/).
Thus driver580 advertising13.0 chooses12.8, while620 advertising13.5 can choose13.5.

[PTX forward compatibility and cubin rules](https://docs.nvidia.com/cuda/ampere-compatibility-guide/index.html#application-compatibility-on-the-nvidia-ampere-gpu-architecture)
allow the compiled virtual targets on later compatible SM versions. Ordinary
real targets cover their SM major at the same/higher minor. Architecture-specific
`120a`/`121a` require their exact SM and are not treated as generic PTX; unknown
future architectures remain unproven. SM6.1 or5.2 can therefore use12.8 x64,
not13.5; there is no12.8 arm64 asset. Missing driver/API/compute facts produce a
specific reason instead of a guess. The newest eligible **installed** variant is
used; a newer offer never grants consent or disables an older compatible pair.

Auto order is consented installed official CUDA → Vulkan → explicitly built CUDA
→ CPU. Before CUDA consent Vulkan stays selected. Advanced source compilation is
an explicit override. Failed official CUDA startup is recorded, waits for positive
owned process END, then tries prepared Vulkan and CPU before dispatch. A missing
prepared fallback gives an explicit setup-required reason (and tries cached CPU
if Vulkan is unprepared); fallback never downloads files. No replay after dispatch
or with unknown END. Setup/Models/generation and agent traces retain the reason.
Rescan changes the next load only; loaded process/backend/variant remain unchanged.
Qualification identity includes runtime pair, CUDA version, backend and driver.

Driver instructions were reviewed against [Ubuntu](https://documentation.ubuntu.com/server/how-to/graphics/install-nvidia-drivers/),
[Debian NVIDIA](https://packages.debian.org/trixie/nvidia-driver),
[Debian Vulkan ICD](https://packages.debian.org/trixie/nvidia-vulkan-icd),
[Debian Mesa](https://packages.debian.org/trixie/mesa-vulkan-drivers),
[Fedora Mesa](https://packages.fedoraproject.org/pkgs/mesa/mesa-vulkan-drivers/),
[RPM Fusion package index](https://download1.rpmfusion.org/nonfree/fedora/updates/43/aarch64/repoview/),
[Fedora MOK explanation](https://fedoraproject.org/wiki/Changes/NvidiaInstallationWithSecureboot),
[Arch NVIDIA](https://archlinux.org/packages/extra/x86_64/nvidia-open/),
[Arch AMD](https://archlinux.org/packages/extra/x86_64/vulkan-radeon/) and
[Arch Intel](https://archlinux.org/packages/extra/x86_64/vulkan-intel/).
RPM Fusion and Arch wiki pages blocked automated access (Anubis); package
identities and Secure Boot behavior were cross-checked on the primary pages above,
not claimed as read through that block. Ubuntu's Mesa package page timed out;
Debian/Fedora Mesa and upstream vendor package identities confirm the vendor split.
Fedora NVIDIA requires enabled RPM Fusion, `akmod-nvidia` and
`xorg-x11-drv-nvidia-cuda`; Secure Boot needs signing-key enrollment and reboot.
Arch `nvidia-open` is explicitly scoped to supported Turing/newer hardware/kernel;
old GPUs need a compatible legacy branch. No instruction is executed by splime.
