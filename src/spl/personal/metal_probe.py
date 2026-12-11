"""Cached, short-lived Metal detection without resident driver state in Personal."""

from functools import lru_cache
from pathlib import Path
import platform
import subprocess
import sys


@lru_cache(maxsize=1)
def _status():
    if platform.system() != "Darwin":
        return False, "Unsupported", "Metal is supplied by macOS."
    try:
        # subprocess.run kills and waits for the child if the deadline expires.
        # The isolated child imports only the standard library and exits after
        # one real device check; its Metal driver state never enters this process.
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--check"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, "Unknown", "Metal detection timed out. Retry hardware detection."
    except OSError:
        return None, "Unknown", "Metal detection could not start. Retry hardware detection."
    if result.returncode == 0 and result.stdout == "available\n":
        return True, "Ready", None
    if result.returncode == 0 and result.stdout == "unavailable\n":
        return False, "Unsupported", "Metal is not available."
    return None, "Unknown", "Metal detection did not complete successfully. Retry hardware detection."


def metal_available():
    """Compatibility boolean; use metal_status for absence versus detection error."""
    return _status()[0] is True


metal_available.cache_clear = _status.cache_clear


def metal_status():
    available, state, reason = _status()
    return {"available": available, "state": state, "reason": reason}


def _check():
    import ctypes

    try:
        metal = ctypes.CDLL("/System/Library/Frameworks/Metal.framework/Metal")
        metal.MTLCreateSystemDefaultDevice.restype = ctypes.c_void_p
        available = bool(metal.MTLCreateSystemDefaultDevice())
    except (OSError, AttributeError):
        return 2
    print("available" if available else "unavailable")
    return 0


if __name__ == "__main__":
    raise SystemExit(_check() if sys.argv[1:] == ["--check"] and platform.system() == "Darwin" else 2)
