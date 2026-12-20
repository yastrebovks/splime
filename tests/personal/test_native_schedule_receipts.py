from copy import deepcopy
import pytest

from .test_local_python import python_service
from .test_agent_automation import setup_schedule, calendar
from spl.personal.validation import new_id
from spl.personal.local_python.service import PythonFailure


def test_schedule_receipt_survives_changes_without_execution(python_service):
    s, _, _, now, body = setup_schedule(python_service)
    original = s.native_schedules.save(body)
    receipt = deepcopy(s.native_schedules.receipt(body['operation_id']))
    assert receipt['result'] == original
    command = {'operation_id': new_id(), 'revision': 1, 'action': 'edit',
               'calendar': calendar(now[0], 5), 'consent': True}
    edited = s.native_schedules.change(original['id'], command)
    assert s.native_schedules.receipt(command['operation_id'])['result'] == edited
    assert s.native_schedules.receipt(body['operation_id']) == receipt
    assert not python_service.list('tasks') and not s.studio.history()
    with pytest.raises(PythonFailure) as caught:s.native_schedules.receipt(new_id())
    assert caught.value.code == 'schedule_receipt_missing'
