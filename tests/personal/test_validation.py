from __future__ import annotations

import json
import math
from typing import Any
from uuid import UUID

import pytest

from spl.personal import ErrorCode, PersonalError, canonical, digest, loads, new_id, validate
from spl.personal.validation import MESSAGE_BYTES, nominal_seconds
from .conftest import context, snapshot


@pytest.mark.parametrize(
    "raw",
    [
        b'{"a":1,"a":2}',
        b'{"a":NaN}',
        b'{"a":Infinity}',
        b'{"a":1e999}',
        b'"\xff"',
        b'"\\ud800"',
        b"9007199254740992",
        b"[] trailing",
    ],
)
def test_strict_json(raw: bytes):
    with pytest.raises(PersonalError):
        loads(raw)


def test_size_depth_no_unicode_normalization():
    with pytest.raises(PersonalError) as exc:
        loads(b'"' + b"x" * 1048576 + b'"')
    assert exc.value.code == ErrorCode.INPUT_TOO_LARGE
    nested: Any = 1
    for _ in range(34):
        nested = [nested]
    with pytest.raises(PersonalError):
        canonical(nested)
    assert canonical("е\u0308") != canonical("ё")
    assert loads(b'{"a":-9007199254740991}')["a"] == -9007199254740991


def test_jcs_rfc8785_section_3_2_2_and_sorting():
    # Literal expected strings from RFC8785 section3.2.2; independent of encoder.
    value = {
        "numbers": [333333333.33333329, 1e30, 4.50, 2e-3, 1e-27],
        "string": '€$\x0f\nA\'B"\\"/',
        "literals": [None, True, False],
    }
    assert (
        canonical(value)
        == b'{"literals":[null,true,false],"numbers":[333333333.3333333,1e+30,4.5,0.002,1e-27],"string":"\xe2\x82\xac$\\u000f\\nA\'B\\"\\\\\\"/"}'
    )
    assert canonical({"\ufb33": 1, "😀": 2}) == '{"😀":2,"דּ":1}'.encode()
    assert canonical(-0.0) == b"0"
    for value in (math.inf, math.nan, -math.inf):
        with pytest.raises(PersonalError):
            canonical(value)


@pytest.mark.parametrize(
    "field,value",
    [
        ("revision", True),
        ("revision", -1),
        ("object_version_ids", [new_id()]),
        ("model_pin", {"id": "latest"}),
        ("extra", "forbidden"),
    ],
)
def test_closed_context_and_legacy_ids(field: str, value: Any):
    candidate = context()
    candidate[field] = value
    with pytest.raises(PersonalError):
        validate("execution_context", candidate)


def test_uuid7_and_utc():
    for _ in range(100):
        value = new_id()
        assert UUID(value).version == 7
        validate("personal_id", value)
    assert nominal_seconds("2026-11-02T12:00:00.000Z") == nominal_seconds("2026-11-02T12:00:00Z")
    for value in ("2026-11-02T12:00:01Z", "2026-11-02T12:00:00+02:00", "not-a-date"):
        with pytest.raises(PersonalError):
            nominal_seconds(value)


def test_byte_bounds_and_snapshot_linkage(store):
    draft, accepted = snapshot(store)
    draft["payload"]["text"] = "я" * 16385
    with pytest.raises(PersonalError) as exc:
        validate("draft", draft)
    assert exc.value.code == ErrorCode.INPUT_TOO_LARGE
    draft, accepted = snapshot(store)
    accepted["summary_digest"] = "b" * 64
    with pytest.raises(PersonalError) as exc:
        validate("acceptance_snapshot", accepted)
    assert exc.value.code == ErrorCode.SUMMARY_CHANGED
    msg = {
        "id": new_id(),
        "task_id": new_id(),
        "operation_key": new_id(),
        "role": "user",
        "text": "я" * (MESSAGE_BYTES // 2),
        "question_id": None,
        "question_revision": 0,
        "accepted_event_seq": 1,
    }
    validate("message", msg)
    msg["text"] += "я"
    with pytest.raises(PersonalError):
        validate("message", msg)


def test_typed_secret_free_error(store, caplog):
    canary = "SYNTHETIC_SECRET_CANARY_NEVER_REAL"
    draft, _ = snapshot(store)
    draft["credential"] = canary
    with pytest.raises(PersonalError) as exc:
        store.save_draft(draft, expected_revision=0)
    serialized = json.dumps(exc.value.to_dict(new_id()))
    assert canary not in serialized + str(exc.value) + caplog.text
    assert exc.value.code == ErrorCode.INVALID_SCHEMA


def test_schema_boundary_numbers_and_arguments():
    for value in [True, 0, 65]:
        with pytest.raises(PersonalError):
            validate(
                "budget_limits", {"max_actions": value, "max_tokens": 1, "max_active_ms": 1000, "wall_seconds": 60}
            )
    validate("typed_arguments", {"x": {"type": "integer", "value": 9007199254740991}})
    with pytest.raises(PersonalError):
        validate("typed_arguments", {"x": {"type": "integer", "value": True}})
    with pytest.raises(PersonalError):
        validate("typed_arguments", {"x": {"type": "number", "value": math.nan}})
    assert digest({"b": 1.0, "a": 2}) == digest({"a": 2, "b": 1})


def test_all_official_appendix_b_vectors():
    import struct
    from pathlib import Path

    vectors = json.loads((Path(__file__).parent / "fixtures/rfc8785-appendix-b.json").read_text())
    for case in vectors["vectors"]:
        value = struct.unpack(">d", bytes.fromhex(case["ieee754_hex"]))[0]
        if case["expected_reject"]:
            with pytest.raises(PersonalError):
                canonical(value)
        else:
            assert canonical(value).decode() == case["expected_utf8"], case["ieee754_hex"]
