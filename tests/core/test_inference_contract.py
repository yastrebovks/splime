import pytest

from spl.fleet import FleetError, validate_request
from spl.fleet.inference import PROFILE, envelope, fragment, request, terminal


def sample():
    return dict(profile=PROFILE, operation_id="step-1", authority="a"*64,
                target=dict(machine_id="B", installation_id="one", connection_id="two", connection_epoch="three"),
                model=dict(profile="profile", revision="r1", runtime="test", file_digest="b"*64),
                pool_id="p", pool_revision=1, grant_id=None, grant_revision=0, consent="single_user_message",
                limits=dict(input_tokens=128, output_tokens=32, active_ms=5000))


def test_closed_and_disjoint():
    v = sample()
    assert request(v) == v
    with pytest.raises(FleetError):
        validate_request(v)
    for delta in (dict(profile="future"), dict(code=""), dict(tools=[]), dict(grant_revision=True),
                  dict(consent=""), dict(model=dict(v["model"], file_digest="")), dict(pool_revision=0)):
        with pytest.raises(FleetError):
            request(dict(v, **delta))


def test_byte_and_receipt_bounds():
    for seq, body in ((0, "a"), (1, "\ud800"), (2, "я"*4097), (257, "b")):
        with pytest.raises(FleetError):
            fragment(dict(attempt="a", seq=seq, text=body))
    maximum = envelope(sample()["limits"])
    end = dict(attempt="a", outcome="succeeded", parts=1, usage=maximum)
    assert terminal(end, maximum) == terminal(dict(end), maximum)
    for key in maximum:
        with pytest.raises(FleetError):
            terminal(dict(end, usage={**maximum, key: maximum[key]+1}), maximum)
