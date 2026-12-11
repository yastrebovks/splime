#!/usr/bin/env python3
"""Real Docker exact-host TLS proxy integration; trusted disposable upstream fixture."""

from pathlib import Path
import os
import subprocess
import sys
from support import main


def check():
    assert os.environ.get("SPL_GOLDEN_DOCKER") == "1", (
        "B8 network golden requires the explicitly authorized --with-docker gate."
    )
    sdk = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-o",
            "pythonpath=",
            str(sdk / "tests/personal/test_stage2_b8_docker_network.py"),
            "-q",
        ],
        cwd=sdk,
        check=False,
    )
    assert result.returncode == 0, "Actual Docker allowlist/SNI/Host/redirect/direct-egress scenario failed."


if __name__ == "__main__":
    main(42, check)
