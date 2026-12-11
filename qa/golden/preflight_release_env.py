#!/usr/bin/env python3
"""Bounded QA dependency/browser preflight; never downloads or starts tests."""

from pathlib import Path
import argparse
import datetime
import importlib
import importlib.metadata as metadata
import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import time
import tomllib
from packaging.requirements import Requirement

SDK = Path(__file__).resolve().parents[2]


def check(target, *, ui_only=False):
    start = time.monotonic()
    checks = []

    def record(
        name,
        ok,
        detail,
        remediation="Repair this QA environment before rerunning the preflight; do not start the full gate.",
    ):
        checks.append(
            {
                "name": name,
                "status": "PASS" if ok else "FAIL",
                "detail": detail,
                **({"remediation": remediation} if not ok else {}),
            }
        )

    def command(name, args, remediation):
        try:
            p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30)
            record(name, p.returncode == 0, p.stdout.strip()[-3000:], remediation)
        except (OSError, subprocess.TimeoutExpired) as exc:
            record(name, False, str(exc), remediation)

    def install_remedy(requirement):
        return shlex.join(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                *(
                    ["--no-index", "--find-links", "/qa-wheels"]
                    if target == "linux"
                    else ["--index-url", "https://pypi.org/simple"]
                ),
                requirement,
            ]
        )

    project = tomllib.loads((SDK / "pyproject.toml").read_text())["project"]
    requirements = (
        project["dependencies"] + project["optional-dependencies"]["test"] + project["optional-dependencies"]["context"]
    )
    for value in requirements:
        req = Requirement(value)
        if req.marker and not req.marker.evaluate():
            continue
        remedy = install_remedy(str(req))
        try:
            version = metadata.version(req.name)
            record(req.name, version in req.specifier, version + " (required " + str(req.specifier) + ")", remedy)
        except metadata.PackageNotFoundError:
            record(req.name, False, "Missing: " + str(req), remedy)
    command(
        "pip check",
        [sys.executable, "-m", "pip", "check"],
        "Install the exact requirements reported by pip check from the approved offline QA wheelhouse, then rerun preflight.",
    )
    for name in [
        "openai",
        "mcp",
        "playwright.sync_api",
        "psutil",
        "quart",
        "jsonschema",
        "pandas",
        "numpy",
        "yaml",
        "cryptography",
        "PIL",
        "openpyxl",
        "dotenv",
        "rfc8785",
        "referencing",
        "httpx2",
        "certifi",
        "keyring",
        "packaging",
        "werkzeug",
        "hypercorn",
    ]:
        try:
            importlib.import_module(name)
            record("import " + name, True, "Importable")
        except ImportError as exc:
            record("import " + name, False, str(exc))
    command("uv", [sys.executable, "-m", "uv", "--version"], install_remedy("uv==0.11.25"))
    node = shutil.which(os.environ.get("SPL_NODE") or "node")
    command("Node", [node or "node", "--version"], "Set SPL_NODE to the existing Node executable used by Console QA.")
    command(
        "Git", ["git", "--version"], "Use the existing host Git or the owner-approved Debian QA image containing Git."
    )
    chrome = Path(
        os.environ.get(
            "SPL_CHROME",
            "/usr/bin/chromium"
            if target == "linux"
            else "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        )
    )
    record(
        "Chromium executable",
        chrome.is_file(),
        str(chrome),
        "Set SPL_CHROME to the existing Chrome/Chromium executable; do not download another browser.",
    )
    axe = Path(os.environ.get("SPL_AXE_MODULE", "/private/tmp/splime-personal-ux-axe.min.js"))
    record(
        "axe-core",
        axe.is_file(),
        str(axe),
        "Set SPL_AXE_MODULE to the existing axe-core script (mount it read-only in Linux).",
    )
    try:
        from playwright.sync_api import sync_playwright, Error as BrowserError
    except ImportError as exc:
        record(
            "Browser engines", False, str(exc), "Install the declared Playwright test dependency from approved wheels."
        )
    else:
        with sync_playwright() as p:
            for engine in ("chromium", "firefox", "webkit"):
                try:
                    options = {"headless": True}
                    if engine == "chromium":
                        options.update(executable_path=str(chrome), args=["--no-sandbox"] if target == "linux" else [])
                    browser = getattr(p, engine).launch(**options)
                    try:
                        page = browser.new_page()
                        page.set_content("<title>QA preflight</title>")
                        assert page.title() == "QA preflight"
                        if axe.is_file():
                            page.add_script_tag(path=str(axe))
                            assert page.evaluate("typeof axe.run") == "function"
                        record("Browser " + engine, True, browser.version + "; headless launch and local HTML/axe")
                    finally:
                        browser.close()
                except (BrowserError, AssertionError, OSError) as exc:
                    record(
                        "Browser " + engine,
                        False,
                        str(exc),
                        "Prepare this platform’s exact Playwright browser cache before the gate: python -m playwright install firefox webkit (owner consent required for downloads); Linux: mount the preapproved Linux cache read-only and set PLAYWRIGHT_BROWSERS_PATH. Never substitute Chromium for a missing engine.",
                    )
    previous = Path(
        os.environ.get(
            "SPL_PREVIOUS_CONSOLE_ARCHIVE", SDK.parent / "Release/release-0.6.3/public/splime-console-0.6.3.tar.gz"
        )
    )
    record(
        "Previous Console archive",
        previous.is_file(),
        str(previous),
        "Prepare the immutable 0.6.3 Console archive before the gate and set SPL_PREVIOUS_CONSOLE_ARCHIVE; no test-time download.",
    )
    free = shutil.disk_usage(Path(os.environ.get("TMPDIR", "/tmp"))).free
    record(
        "Free disk",
        free >= 8 * (1 << 30),
        f"{free / (1 << 30):.1f} GiB available; at least 8 GiB required",
        "Free at least 8 GiB on the temporary-files volume; the owner chooses any deletions.",
    )
    if target == "macos" and not ui_only:
        pnpm = Path.home() / ".cache/node/corepack/v1/pnpm/11.9.0/bin/pnpm.cjs"
        record("pnpm", pnpm.is_file(), str(pnpm), "Restore the existing pnpm 11.9.0 runner at " + str(pnpm))
        command(
            "Docker daemon",
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            "Start the already installed Docker Desktop and rerun preflight.",
        )
        command(
            "Existing Linux QA image",
            ["docker", "image", "inspect", "splime-l3:debian13", "--format", "{{.Id}}"],
            "Restore splime-l3:debian13 locally; rebuilding/downloading an image requires the owner.",
        )
        from spl.personal.sandbox_profile import BASE_IMAGE

        command(
            "Pinned sandbox image",
            ["docker", "image", "inspect", BASE_IMAGE, "--format", "{{.Id}}"],
            "Prepare the pinned sandbox image " + BASE_IMAGE + " only after owner consent.",
        )
        from spl.hardware import cache_directory, hardware
        from spl.personal.gpu_runtime import official_runtime, runtime_files

        catalog = json.loads((SDK / "src/spl/personal/local-ai-catalog.json").read_text())
        cache = cache_directory()
        required = ["qwen3.5-4b", "qwen3.6-35b-a3b", "gpt-oss-20b", "qwen3-embedding-0.6b"]
        for identity in required:
            profile = next(p for p in catalog["profiles"] if p["id"] == identity)
            for artifact in profile["files"]:
                path = cache / (artifact["sha256"] + ".gguf")
                record(
                    "Model cache " + identity,
                    path.is_file() and path.stat().st_size == artifact["bytes"],
                    str(path) + " (existence/size only; goldens verify SHA256)",
                    "Restore the previously approved cached "
                    + identity
                    + " file; do not download a model in this round.",
                )
        runtime = official_runtime(hardware())
        record(
            "Pinned runtime selection",
            bool(runtime),
            "Official native runtime for this host",
            "Restore the accepted native runtime selection for this host; no CUDA/model downloads.",
        )
        for artifact in runtime_files(runtime) if runtime else []:
            path = cache / (artifact["sha256"] + ".tar.gz")
            record(
                "Runtime cache",
                path.is_file() and path.stat().st_size == artifact["bytes"],
                str(path),
                "Restore the previously approved cached runtime archive; do not download one in this round.",
            )
    return {
        "status": "PASS" if all(c["status"] == "PASS" for c in checks) else "FAIL",
        "platform": target,
        "host_platform": platform.platform(),
        "python": sys.version,
        "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "seconds": time.monotonic() - start,
        "no_downloads": True,
        "browser_engines": ["chromium", "firefox", "webkit"],
        "scope": "ui" if ui_only else "full",
        "checks": checks,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=["macos", "linux"], required=True)
    parser.add_argument("--ui-only", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = check(args.platform, ui_only=args.ui_only)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    for c in result["checks"]:
        if c["status"] == "FAIL":
            print("FAIL " + c["name"] + ": " + c["detail"] + "\nREMEDIATION: " + c["remediation"])
    print("QA preflight " + result["status"] + " (" + args.platform + ", " + str(round(result["seconds"], 2)) + "s)")
    raise SystemExit(0 if result["status"] == "PASS" else 1)
