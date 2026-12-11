"""Cooperative deadline for one existing reserved preparation action.

No worker, hard syscall preemption, new budget or launch authority. A blocking
call may return late; its next check must refuse success and further payload.
"""

import time
from .sandbox_adapter12 import BackendError


def check(deadline, phase, **details):
    if deadline is None:
        return None  # legacy pure helpers outside an action
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        error = BackendError("preparation_deadline_exceeded", unknown=True)
        error.diagnostics = (dict(phase=phase, reason="absolute_action_deadline", **details),)
        raise error
    return remaining
