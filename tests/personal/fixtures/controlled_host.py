"""Positive controlled-process fixtures need room for their pytest controller.

The controller is genuinely measured by admission. A whole test suite can
retain more than the default 1 GiB policy; do not hide that RSS or change the
production default. Reserve 512 MiB for the synthetic work in these fixtures.
Tests of insufficient budgets still explicitly set a smaller total cap.
"""

import psutil
from spl.personal import new_id


def allow_controlled_work(host):
    policy = host.policy()
    required = psutil.Process().memory_info().rss + (512 << 20)
    if required > policy["limits"]["memory_cap_bytes"]:
        host.mutate(
            "policy",
            dict(
                schema_version=1,
                operation_id=new_id(),
                expected_revision=policy["revision"],
                limits=dict(policy["limits"], memory_cap_bytes=required),
            ),
        )
