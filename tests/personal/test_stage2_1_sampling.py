"""A denied process sample is a race only after positive bounded END proof."""

import importlib.util
from pathlib import Path
import pytest
import psutil


@pytest.fixture
def sampler(monkeypatch):
    directory = Path(__file__).parents[2] / "qa/golden"
    monkeypatch.syspath_prepend(str(directory))
    spec = importlib.util.spec_from_file_location("stage21_overhead", directory / "gp45_personal_overhead.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Process:
    pid = 1234
    live = True

    def cmdline(self):
        raise psutil.AccessDenied(self.pid)

    def is_running(self):
        return self.live

    def status(self):
        return psutil.STATUS_RUNNING


def test_denied_sample_is_deferred_until_the_same_process_end_is_proven(sampler):
    process = Process()
    races = []
    denied = []
    assert sampler.sample_supervisors([process], races, denied) == 0
    assert denied == [process] and not races
    process.live = False
    assert sampler.confirm_sample_end(denied, seconds=0.01) == 1


def test_a_denied_live_process_never_becomes_a_successful_measurement(sampler):
    with pytest.raises(AssertionError, match="END unproven"):
        sampler.confirm_sample_end([Process()], seconds=0.01)


def test_a_disappeared_process_is_a_positive_sample_end(sampler):
    class Gone(Process):
        def is_running(self):
            raise psutil.NoSuchProcess(self.pid)

    assert sampler.confirm_sample_end([Gone()], seconds=0.01) == 1
