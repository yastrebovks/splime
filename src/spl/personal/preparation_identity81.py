"""Stable exact observation of the same permission-held Popen child before GO.

No second process or payload attempt. Interpreter initialization may transiently
make OS argv unavailable; only two positively matching live observations permit
GO. Changed birth, exited child, unknown deadline or mismatched owner refuses.
"""

import os
import time
from .dispatch_process import identity, alive, boot_identity
from .dispatch_argv import same_argv
from .errors import PersonalError, ErrorCode
from .preparation_deadline75 import check


def observe(proc, nonce, *, deadline):
    if deadline is None or not isinstance(proc.args, list):
        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
    end = min(deadline, time.monotonic() + 1)
    birth = None
    last = None
    failures = []
    while True:
        check(end, "permission_wrapper_identity")
        if proc.poll() is not None:
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        try:
            w = identity(proc.pid, nonce)
        except PersonalError as e:
            if e.code != ErrorCode.PROCESS_UNCERTAIN:
                raise
            failures.append(dict(reason="identity_temporarily_unavailable"))
            last = None
        else:
            b = tuple(w[k] for k in ("pid", "ppid", "pgid", "start", "boot"))
            if (
                w["pid"] != proc.pid
                or w["ppid"] != os.getpid()
                or w["pgid"] != proc.pid
                or w["boot"] != boot_identity()
                or birth is not None
                and birth != b
            ):
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            birth = b
            if not same_argv(proc.args, w["argv"]) or not alive(w):
                failures.append(dict(reason="wrapper_argv_or_live_not_yet_confirmed"))
                last = None
            elif last is not None and same_argv(last["argv"], w["argv"]):
                check(deadline, "permission_wrapper_observed")
                return w, failures
            else:
                last = w
        # Read-only finite observation while the existing permission pipe still
        # denies payload. The absolute original command deadline always wins.
        time.sleep(min(0.025, max(0, end - time.monotonic())))
