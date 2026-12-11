"""Minute-precision once/daily calendar shared by preview and materialization.

Local missing times have no instant; repeated times use fold=0 exactly once.
Enumeration is bounded by the supported 1970..2199 local-date domain.
"""

from datetime import UTC, date, datetime, timedelta
from .timezones18 import zone as ZoneInfo
from zoneinfo import ZoneInfoNotFoundError
from .validation import validate
from .errors import PersonalError, ErrorCode


def local_instant(day, clock, zone):
    value = datetime.fromisoformat(day + "T" + clock).replace(tzinfo=ZoneInfo(zone), fold=0)
    utc = value.astimezone(UTC)
    if utc.astimezone(value.tzinfo).replace(tzinfo=None) != value.replace(tzinfo=None):
        return None
    return utc.isoformat().replace("+00:00", "Z")


def calendar(raw):
    if not isinstance(raw, dict):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    c = dict(raw)
    for k, v in dict(lateness_seconds=300, dst_missing="skip", dst_fold="first_once").items():
        c.setdefault(k, v)
    try:
        if c.get("kind") == "once":
            c.setdefault("nominal_utc", local_instant(c["local_date"], c["local_time"], c["timezone"]))
        c = validate("schedule_calendar", c)
        dates = (
            [c["local_date"]]
            if c["kind"] == "once"
            else [c["start_date"]] + ([c["end"]["last_local_date"]] if c["end"]["kind"] == "date" else [])
        )
        if any(not "1970-01-01" <= d <= "2199-12-31" for d in dates):
            raise ValueError()
        return c
    except (KeyError, ValueError, TypeError, ZoneInfoNotFoundError):
        raise PersonalError(ErrorCode.INVALID_SCHEMA) from None


def instants(c, after=None):
    """Enumerate nominal UTC slots, not acceptance predictions. Count includes skips."""
    c = calendar(c)
    if c["kind"] == "once":
        if c["nominal_utc"] is not None and (after is None or c["nominal_utc"] > after):
            yield c["nominal_utc"]
        return
    end = c["end"]
    day = date.fromisoformat(c["start_date"])
    stop = date.fromisoformat(end["last_local_date"]) if end["kind"] == "date" else date(2199, 12, 31)
    count = 0
    maximum = end["max_occurrences"] if end["kind"] == "count" else 100000
    while day <= stop and count < maximum:
        slot = local_instant(day.isoformat(), c["local_time"], c["timezone"])
        day += timedelta(days=1)
        if slot is None:
            continue
        count += 1
        if after is None or slot > after:
            yield slot


def describe(slot, zone):
    local = datetime.fromisoformat(slot.replace("Z", "+00:00")).astimezone(ZoneInfo(zone))
    return dict(nominal_utc=slot, local=local.isoformat(timespec="minutes"), timezone=zone, offset=local.strftime("%z"))
