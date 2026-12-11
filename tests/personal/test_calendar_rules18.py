"""Pinned tzdb/legacy boundary without scheduler or managed execution."""

from copy import deepcopy
from unittest.mock import patch
from zoneinfo import ZoneInfoNotFoundError
import pytest
from spl.personal.calendar10 import calendar, instants
from spl.personal.calendar_pin18 import current, KIND
from spl.personal.database import encode
from spl.personal.errors import PersonalError, ErrorCode
from spl.personal.validation import validate
from .test_schedule_metadata import schedule_pair


def test_calendar_ignores_ambient_resolver_and_preserves_dst():
    with patch("zoneinfo.ZoneInfo", side_effect=AssertionError("ambient tzdb must never be used")):
        gap = calendar(dict(kind="once", timezone="Europe/Athens", local_date="2026-03-29", local_time="03:30"))
        fold = calendar(dict(kind="once", timezone="Europe/Athens", local_date="2026-10-25", local_time="03:30"))
        assert list(instants(gap)) == []
        assert list(instants(fold)) == ["2026-10-25T00:30:00Z"]


def test_legacy_once_readable_unbound_and_old_occurrence_identity_wins(store):
    body, auth, _ = schedule_pair(store)
    body["calendar"] = calendar(
        dict(kind="once", timezone="Europe/Athens", local_date="2026-11-01", local_time="10:00")
    )
    store.save_schedule(body, expected_revision=0, authorization=auth)
    old = store.prepare_occurrence(body["id"], "2026-11-01T08:00:00Z", expected_revision=1)
    legacy = deepcopy(body)
    legacy.update(revision=2, fence_epoch=1)
    legacy["calendar"]["nominal_utc"] = "2026-11-01T07:00:00Z"
    with store.transaction() as c:
        # Offline legacy fixture: append an immutable old-rule version with no
        # calendar authority. Do not edit/delete immutable version or pin rows.
        c.execute("INSERT INTO schedule_versions VALUES(?,?,?)", (body["id"], 2, encode(legacy)))
        c.execute("UPDATE schedules SET revision=2,fence=1 WHERE id=?", (body["id"],))
    assert store.schedule(body["id"])["calendar"] == legacy["calendar"]
    with pytest.raises(PersonalError):
        validate("schedule", legacy)
    assert store.prepare_occurrence(body["id"], "2026-11-01T08:00:00Z", expected_revision=2) == old
    with pytest.raises(PersonalError) as err:
        store.prepare_occurrence(body["id"], "2026-11-02T08:00:00Z", expected_revision=2)
    assert err.value.code == ErrorCode.PIN_MISSING
    assert store.delete_schedule(body["id"], expected_revision=2)["deleted"]


def test_calendar_pin_and_schedule_commit_are_atomic_and_dependency_drift_blocks(store):
    body, auth, _ = schedule_pair(store)

    def fail(_):
        raise OSError("synthetic commit lost")

    with pytest.raises(PersonalError) as err:
        store.save_schedule(body, expected_revision=0, authorization=auth, _before_commit=fail)
    assert err.value.code == ErrorCode.STORAGE_IO
    with store.transaction() as c:
        assert c.execute("SELECT count(*) FROM schedule_versions").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM commands10 WHERE kind=?", (KIND,)).fetchone()[0] == 0
    store.save_schedule(body, expected_revision=0, authorization=auth)
    with store.transaction() as c:
        assert current(c, body)
    with patch("spl.personal.calendar_pin18.rules", side_effect=ZoneInfoNotFoundError("missing pinned dependency")):
        assert store.schedule(body["id"])["calendar"] == body["calendar"]
        with pytest.raises(PersonalError) as err:
            store.prepare_occurrence(body["id"], "2026-11-02T08:00:00Z", expected_revision=1)
        assert err.value.code == ErrorCode.PIN_MISSING
