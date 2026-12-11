"""Direct Task/Core regressions under explicitly selected SYNTHETIC native mode."""

import pytest
from spl.personal import new_id
from .test_task08 import service as base_service
from .test_task08 import (
    test_deterministic_actual_Core_file_and_restart,
    test_question_revision_and_cumulative_budget,
    test_pause_ack_fences_new_task_and_independent_bad_result,
)


@pytest.fixture
def service(base_service):
    s = base_service
    s.select_execution_profile(
        dict(
            schema_version=1,
            operation_id=new_id(),
            expected_revision=0,
            mode="native_admission_monitoring",
            decision_ref="own controlled software11 regression; synthetic capacity",
        )
    )
    yield s
