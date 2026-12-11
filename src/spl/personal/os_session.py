"""Qualified boot-session witness. No wall-clock comparison or inventory probe."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from uuid import UUID

from .dispatch_process import boot_identity
from .launcher_ownership15 import c_environment
from .errors import ErrorCode, PersonalError


def session_witness() -> dict[str, str]:
    def read() -> str:
        if sys.platform == "darwin":
            raw = (
                subprocess.check_output(
                    ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], timeout=2, env=c_environment()
                )
                .decode("ascii")
                .strip()
            )
        elif sys.platform.startswith("linux"):
            raw = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        else:
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
        if not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", raw):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        value = UUID(raw)
        if value.int == 0:
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        return str(value)

    try:
        # Bound the legacy compatibility sample by the stable OS UUID.
        # kern.boottime can move with the wall clock inside the same session;
        # comparing its hashes would falsely revoke a live controller.
        first = read()
        legacy = boot_identity()
        second = read()
        if first != second or not re.fullmatch(r"[0-9a-f]{64}", legacy):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        return {
            "provider": "darwin-kern.bootsessionuuid-v1" if sys.platform == "darwin" else "linux-proc-boot-id-v1",
            "session_uuid": first,
            "legacy_boot_sha256": legacy,
        }
    except (OSError, ValueError, UnicodeError, subprocess.SubprocessError) as exc:
        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN) from exc


def prior_session_ended(old: dict[str, str], current: dict[str, str]) -> bool:
    """Both witnesses must come from the trusted stable producer, not user JSON."""
    keys = {"provider", "session_uuid", "legacy_boot_sha256"}
    try:
        return bool(
            set(old) == set(current) == keys
            and old["provider"] == current["provider"]
            and old["provider"] in {"darwin-kern.bootsessionuuid-v1", "linux-proc-boot-id-v1"}
            and all(
                str(UUID(w["session_uuid"])) == w["session_uuid"]
                and UUID(w["session_uuid"]).int
                and re.fullmatch(r"[0-9a-f]{64}", w["legacy_boot_sha256"])
                for w in (old, current)
            )
            and old["session_uuid"] != current["session_uuid"]
            and old["legacy_boot_sha256"] != current["legacy_boot_sha256"]
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        return False
