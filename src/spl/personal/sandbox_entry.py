"""Container entry: standard-library runner, no owner credentials or controls."""

import atexit
import json
import os
import runpy
import stat
import subprocess
import sys
from pathlib import Path

RESULT = Path("/tmp/splime-result.json")
PREFIX = b"\x1eSPLIME_RESULT_V1 "


def emit():
    fd = None
    try:
        fd = os.open(RESULT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 262144:
            return
        with os.fdopen(fd, "rb") as source:
            fd = None
            raw = source.read(262145)
        if len(raw) > 262144:
            return
        # The host validates this closed result again. It grants no END authority.
        value = json.loads(raw)
        if type(value) is not dict or set(value) != {"state", "result", "error"}:
            return
        data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        if len(data) > 262144:
            return
        os.write(1, b"\n" + PREFIX + data + b"\n")
    except (OSError, ValueError, UnicodeError, RecursionError):
        return
    finally:
        if fd is not None:
            os.close(fd)


def fail(kind, message):
    RESULT.write_text(
        json.dumps(
            {
                "state": "failed",
                "result": None,
                "error": {"type": kind, "message": message, "frames": [], "traceback": ""},
            }
        )
    )
    raise SystemExit(1)


def main():
    atexit.register(emit)
    if sys.version_info < (3, 13):
        fail("PythonVersionUnsupported", "Docker source execution requires Python3.13 or newer.")
    job = json.loads(Path("/splime/job.json").read_text())
    if job.get("dependency_lock"):
        target = job["dependency_lock"]["python_version"].split(".")
        if tuple(map(int, target[:2])) != sys.version_info[:2]:
            fail(
                "DependencyABIMismatch",
                "Reviewed binary dependencies target Python3.13. Use a Python3.13 image, or provide dependencies in your reviewed image with an empty Dependencies list.",
            )
        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": "/tmp",
            "PIP_CONFIG_FILE": "/dev/null",
            "PIP_NO_INDEX": "1",
            "PIP_NO_INPUT": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        }
        # This is inside Docker. Only already reviewed/hash-verified binary wheels.
        try:
            subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-m",
                    "pip",
                    "install",
                    "--disable-pip-version-check",
                    "--no-cache-dir",
                    "--no-index",
                    "--no-deps",
                    "--only-binary=:all:",
                    "--require-hashes",
                    "--find-links",
                    "/splime/wheels",
                    "--target",
                    "/tmp/site",
                    "-r",
                    "/splime/requirements.lock",
                ],
                env=env,
                check=True,
                timeout=120,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            fail(
                "DependencyInstallError",
                "Reviewed binary dependencies could not be installed offline inside the container. Check the logs and memory/temporary-space limits, or use a reviewed custom image.",
            )
        sys.path.insert(0, "/tmp/site")
    runner_job = {
        "filename": job["filename"],
        "entrypoint": job["entrypoint"],
        "arguments": job["arguments"],
        "source_path": "/splime/source.py",
        "worker_result": str(RESULT),
    }
    Path("/tmp/runner-job.json").write_text(json.dumps(runner_job, ensure_ascii=False, allow_nan=False))
    sys.argv = ["/splime/runner.py", "/tmp/runner-job.json"]
    runpy.run_path("/splime/runner.py", run_name="__main__")


if __name__ == "__main__":
    main()
