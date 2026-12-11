"""Private immutable Schedule-revision calendar authority; no legacy adoption."""

from .database import decode, encode
from .validation import digest, new_id
from .timezones18 import rules
from .errors import ErrorCode, PersonalError
from zoneinfo import ZoneInfoNotFoundError

KIND = "calendar_rules18"


def binding(body):
    return dict(
        schedule_id=body["id"],
        revision=body["revision"],
        calendar_digest=digest(body["calendar"]),
        pin=rules(body["calendar"]["timezone"])[1],
    )


def current(c, body):
    rows = list(
        c.execute(
            "SELECT digest,result FROM commands10 WHERE kind=? AND json_extract(result,'$.schedule_id')=? AND json_extract(result,'$.revision')=? LIMIT 2",
            (KIND, body["id"], body["revision"]),
        )
    )
    if len(rows) != 1:
        return False
    try:
        value = decode(rows[0]["result"])
        return rows[0]["digest"] == digest(value) and value == binding(body)
    except (ZoneInfoNotFoundError, ValueError, TypeError, KeyError):
        return False


def require(c, body):
    if not current(c, body):
        raise PersonalError(ErrorCode.PIN_MISSING)


def record(c, body):
    value = binding(body)
    c.execute("INSERT INTO commands10 VALUES(?,?,?,?)", (new_id(), KIND, digest(value), encode(value)))


def carry(c, previous, updated):
    # Pausing/deleting is always possible. Never invent a pin for old history.
    if previous["calendar"] == updated["calendar"] and current(c, previous):
        record(c, updated)
