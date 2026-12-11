"""User-triggered source build in a managed temporary directory; never system-wide."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.request
from .gpu_runtime import SOURCE_URL, verify_source_archive, SOURCE_COMMIT, SOURCE_TREE
from .local_python.environment import write_json


def main():
    job = json.loads(Path(sys.argv[1]).read_text())
    root = Path(job["directory"])
    root.mkdir(parents=True, exist_ok=True)

    def progress(phase, **kw):
        write_json(root / "progress.json", {"phase": phase, **kw})

    with tempfile.TemporaryDirectory(prefix="source-", dir=root) as temporary:
        work = Path(temporary)
        packed = work / "source.tar.gz"
        progress("Downloading pinned source", downloaded_bytes=0)
        import certifi

        context = ssl.create_default_context(cafile=certifi.where())

        class OfficialRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, request, fp, code, msg, headers, newurl):
                from urllib.parse import urlsplit

                u = urlsplit(newurl)
                if (
                    u.scheme != "https"
                    or u.hostname not in {"github.com", "codeload.github.com"}
                    or u.username
                    or u.password
                ):
                    raise ValueError("Unexpected source redirect")
                return super().redirect_request(request, fp, code, msg, headers, newurl)

        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), OfficialRedirect())
        with opener.open(SOURCE_URL, timeout=30) as response, packed.open("xb") as output:
            if not response.geturl().startswith(
                "https://codeload.github.com/ggml-org/llama.cpp/"
            ) and not response.geturl().startswith("https://github.com/ggml-org/llama.cpp/"):
                raise ValueError("Unexpected source redirect")
            count = 0
            while data := response.read(1 << 20):
                count += len(data)
                if count > 128 << 20:
                    raise ValueError("Source archive exceeds the reviewed 128 MiB limit")
                output.write(data)
                progress("Downloading pinned source", downloaded_bytes=count)
        source_sha = hashlib.file_digest(packed.open("rb"), "sha256").hexdigest()
        progress("Verifying pinned Git tree")
        source = verify_source_archive(packed, work / "source")
        build = work / "build"
        progress("Configuring CUDA runtime")
        build_env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(work)}
        subprocess.run(
            [
                "cmake",
                "-S",
                str(source),
                "-B",
                str(build),
                "-DGGML_CUDA=ON",
                "-DGGML_CPU_KLEIDIAI=OFF",
                "-DLLAMA_OPENSSL=OFF",
                "-DLLAMA_BUILD_UI=OFF",
                "-DLLAMA_USE_PREBUILT_UI=OFF",
                "-DLLAMA_CONNECT=OFF",
                "-DFETCHCONTENT_FULLY_DISCONNECTED=ON",
                "-DFETCHCONTENT_UPDATES_DISCONNECTED=ON",
                "-DCMAKE_BUILD_WITH_INSTALL_RPATH=ON",
                "-DCMAKE_INSTALL_RPATH=$ORIGIN",
                "-DCMAKE_INSTALL_RPATH_USE_LINK_PATH=ON",
                "-DLLAMA_BUILD_TESTS=OFF",
                "-DLLAMA_BUILD_EXAMPLES=OFF",
                "-DLLAMA_BUILD_SERVER=ON",
                "-DCMAKE_BUILD_TYPE=Release",
            ],
            check=True,
            env=build_env,
        )
        progress("Building CUDA runtime")
        subprocess.run(
            [
                "cmake",
                "--build",
                str(build),
                "--config",
                "Release",
                "--target",
                "llama-server",
                "-j",
                str(job["threads"]),
            ],
            check=True,
            env=build_env,
        )
        progress("Checking runtime version")
        binary = build / "bin/llama-server"
        version = subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=30, check=True)
        from .validation import digest

        files = {}
        for path in (build / "bin").iterdir():
            if path.name == "llama-server" or ".so" in path.name:
                with path.open("rb") as stream:
                    files[path.name] = hashlib.file_digest(stream, "sha256").hexdigest()
        toolchain = {}
        for name, command in {
            "cuda": ["nvcc", "--version"],
            "compiler": ["c++", "--version"],
            "cmake": ["cmake", "--version"],
        }.items():
            checked = subprocess.run(command, capture_output=True, text=True, timeout=10, check=True)
            toolchain[name] = (checked.stdout + checked.stderr)[:4096]
        fingerprint = digest(
            {
                "source_commit": SOURCE_COMMIT,
                "source_tree": SOURCE_TREE,
                "files": files,
                "toolchain": toolchain,
                "hardware": job["hardware"],
            }
        )
        target = Path(job["cache"]) / ("runtime-cuda-" + fingerprint)
        target.mkdir(mode=0o700, exist_ok=True)
        for name, expected in files.items():
            path = target / name
            if path.exists():
                if path.is_symlink() or not path.is_file():
                    raise ValueError("Managed CUDA runtime path is not a regular file")
                with path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                        raise ValueError("Managed CUDA runtime fingerprint mismatch")
            else:
                with (build / "bin" / name).open("rb") as source, path.open("xb") as output:
                    shutil.copyfileobj(source, output)
                path.chmod(0o700 if name == "llama-server" else 0o600)
        write_json(
            root / "result.json",
            {
                "binary": str(target / "llama-server"),
                "source_commit": SOURCE_COMMIT,
                "source_tree_sha1": SOURCE_TREE,
                "source_archive_sha256": source_sha,
                "version": (version.stdout + version.stderr)[:4096],
                "binary_sha256": files["llama-server"],
                "runtime_fingerprint": fingerprint,
                "files": files,
                "toolchain": toolchain,
            },
        )
        progress("Awaiting real GPU load probe")


if __name__ == "__main__":
    main()
