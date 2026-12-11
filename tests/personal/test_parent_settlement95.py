"""Narrow caller seam only: prevalidated ParentRecovery receipt stub.

The restricted Solution END integration is tested separately; this stub does
not prove a physical Engine END or the parent's funding/receipt producer.
"""

from types import SimpleNamespace
import pytest
from spl.personal.qualification_recovery81 import ParentRecovery


@pytest.mark.parametrize(
    "state,held,expected,hook",
    [
        ("cancel_requested", True, "cancelled", True),
        ("cancel_requested", False, "cancelled", False),
        ("needs_review", True, "failed", True),
        ("running", False, "failed", False),
    ],
)
def test_parent_settlement_preserves_original_cancel_and_routes_held_task(state, held, expected, hook):
    task = dict(state=state, revision=7, effect_hold_refs=["held"] if held else [])

    class Connection:
        def execute(self, *a):
            return [dict(action_key=k, state="charged") for k in ["batch", "end1", "end2"]]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    calls = []
    store = SimpleNamespace(
        transaction=Connection,
        task=lambda tid: task,
        transition=lambda tid, **k: calls.append(("transition", k["state"])),
    )
    receipt = dict(removed=True, end=dict(state=dict(Status="created")))
    h = dict(task_id="original", cleanup_action_ids=["end1", "end2"], cleanup_receipt=receipt)
    q = SimpleNamespace(
        store=store,
        get=lambda entity: dict(observation=h),
        _admission_settle=lambda doc: None,
        _reconcile_terminal85=lambda doc, terminal: calls.append(("hook", terminal)),
    )
    recovery = ParentRecovery.__new__(ParentRecovery)
    recovery.q = q
    recovery.entity = "attempt"
    recovery.check = lambda doc: None
    recovery.proof = dict(kind="root_watchdog_closed_NO_GO81")
    recovery.settle(dict(batch_action="batch", runtime=dict(infrastructure={})), "failed")
    assert calls == [("hook" if hook else "transition", expected)]
