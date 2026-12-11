"""Real Host journal; finite controlled receipts, never VM/kernel evidence."""

import copy
import hashlib
import json
import os
import pytest
from .test_qualification_attempts12 import setup as setup, create, command, head
from spl.personal.validation import digest
from spl.personal.sandbox_adapter12 import BackendError
from spl.personal.sandbox_preparation12 import PreparationDriver, STEPS, preview


class Controlled:
    evidence_kind = "CONTROLLED_TEST_ONLY"

    def __init__(self):
        self.effects = []
        self.unknown = False
        self.lost = False
        self.foreign = False
        self.reads = 0

    def receipt(self, op):
        r = dict(
            identity=op["identity"],
            step=op["step"],
            status="unknown" if self.unknown else "observed",
            output_digest="a" * 64,
            evidence_kind=self.evidence_kind,
        )
        if self.foreign:
            r["identity"] = {**op["identity"], "owner_id": "foreign"}
        return r

    def perform(self, op):
        self.effects.append(op)
        if self.lost:
            raise OSError("controlled ACK lost after effect")
        return self.receipt(op)

    def readback(self, op):
        self.reads += 1
        return self.receipt(op)

    def cleanup(self, op):
        return self.perform(op)


def prepared(setup, tmp_path, backend=None):
    s, t, doc, suite, req, p, rt = setup
    prefix = tmp_path / "private72"
    prefix.mkdir(mode=0o700)
    d = prefix / "inputs"
    d.mkdir(mode=0o700)
    f = d / "lima.yaml"
    f.write_bytes(b"private config fixture")
    f.chmod(0o600)
    l = p["limits"]
    plan = dict(
        schema_version=1,
        id="preparation72",
        owner_id=rt.owner_id,
        installation_id=rt.installation_id,
        authority_id=s.host.authority_id,
        prefix=str(prefix),
        generation=p["generation"],
        profile_digest=digest(p),
        inputs={"lima.yaml": dict(sha256=hashlib.sha256(f.read_bytes()).hexdigest(), bytes=f.stat().st_size)},
        steps=list(STEPS),
        platform="lima-2.0.3-vz-ubuntu24.04-arm64-engine27.5.1-api1.47",
        limits=dict(
            memory_bytes=l["overhead_bytes"],
            cpu_millicores=l["overhead_cpu_millicores"],
            processes=l["overhead_processes"],
            disk_bytes=l["overhead_disk_bytes"],
            control_bytes=1 << 20,
        ),
    )

    def make(value=plan, **kw):
        return PreparationDriver(
            s.host,
            rt,
            value,
            expected_digest=kw.get("expected", digest(plan)),
            owner=rt.owner_id,
            installation=rt.installation_id,
            prefix=prefix,
            rights=kw.get("rights", lambda _: True),
            backend=backend,
        )

    return plan, make, f


@pytest.mark.parametrize(
    "failure",
    [
        "missing",
        "changed",
        "foreign",
        "extra",
        "input_changed",
        "input_missing",
        "input_symlink",
        "unreserved",
        "rights",
        "production",
    ],
)
def test_no_effect_boundaries(setup, tmp_path, failure):
    b = Controlled()
    plan, make, f = prepared(setup, tmp_path, b)
    with pytest.raises((BackendError, TypeError)):
        v = copy.deepcopy(plan)
        if failure == "missing":
            v = None
        elif failure == "changed":
            v["id"] = "changed"
        elif failure == "foreign":
            v["owner_id"] = "foreign"
        elif failure == "extra":
            v["argv"] = ["not allowed"]
        elif failure == "input_changed":
            f.write_bytes(b"changed")
        elif failure == "input_missing":
            f.unlink()
        elif failure == "input_symlink":
            f.unlink()
            f.symlink_to("/etc/hosts")
        elif failure == "unreserved":
            v["limits"]["memory_bytes"] *= 2
        if failure in {"foreign", "unreserved"}:
            driver = make(v, expected=digest(v))
        else:
            driver = make(v, rights=lambda _: failure != "rights")
        if failure == "production":
            driver.backend = None
        driver.advance()
    assert b.effects == []


def test_partial_reopen_and_idempotent_no_second_creation(setup, tmp_path):
    b = Controlled()
    plan, make, _ = prepared(setup, tmp_path, b)
    d = make()
    assert d.readback()["state"] == "not_started"
    assert d.advance()["step"] == "stage_inputs"
    d = make()
    assert d.readback()["state"] == "partial"
    for step in STEPS[1:]:
        assert d.advance()["step"] == step
    assert make().advance()["state"] == "prepared_software_only" and len(b.effects) == 4
    assert make().readback()["ready"] is False and make().readback()["physical_enrolment"] is False
    assert all(op["command"]["step"] == op["step"] for op in b.effects)
    assert preview(plan)["actual_grant"] is False


@pytest.mark.parametrize("lost", [False, True])
def test_uncertain_intent_read_only_reconcile_holds_and_exact_cleanup(setup, tmp_path, lost):
    s, t, *_ = setup
    b = Controlled()
    b.lost = lost
    b.unknown = not lost
    _, make, _ = prepared(setup, tmp_path, b)
    d = make()
    if lost:
        with pytest.raises(OSError):
            d.advance()
    else:
        assert d.advance()["state"] == "unknown"
    with s.host.transaction() as c:
        rows = list(c.execute("SELECT * FROM allocations WHERE scope LIKE 'qualification12infra:%'"))
        assert all(r["state"] in {"reserved", "quarantined"} and r["uncertainty"] is not None for r in rows)
    e, _ = create(setup)
    command(s, e, "advance")
    assert not t.launches
    b.lost = False
    b.unknown = False
    assert make().advance()["state"] == "observed" and b.reads == 1 and len(b.effects) == 1
    assert make().cleanup()["status"] == "observed"
    assert make().cleanup()["status"] == "observed" and len(b.effects) == 2
    with s.host.transaction() as c:
        assert all(
            r[0] == "released"
            for r in c.execute("SELECT state FROM allocations WHERE scope LIKE 'qualification12infra:%'")
        )


def test_cleanup_foreign_and_live_child_preserved(setup, tmp_path):
    s, t, *_ = setup
    b = Controlled()
    _, make, _ = prepared(setup, tmp_path, b)
    e, _ = create(setup)
    command(s, e, "advance")
    assert head(s, e)["state"] == "active"
    with pytest.raises(BackendError, match="infrastructure_children_live"):
        make().cleanup()
    assert b.effects == []
    command(s, e, "cancel")
    b.foreign = True
    with pytest.raises(BackendError, match="preparation_receipt_foreign"):
        make().cleanup()
    with s.host.transaction() as c:
        assert all(
            r[0] != "released"
            for r in c.execute("SELECT state FROM allocations WHERE scope LIKE 'qualification12infra:%'")
        )


def test_unknown_cleanup_reopen_readback_not_second_effect(setup, tmp_path):
    s, t, *_ = setup
    b = Controlled()
    _, make, _ = prepared(setup, tmp_path, b)
    make().advance()
    b.unknown = True
    assert make().cleanup()["status"] == "unknown"
    effects = len(b.effects)
    b.unknown = False
    assert make().cleanup()["status"] == "observed" and len(b.effects) == effects and b.reads == 1


def test_cleanup_survives_commit_before_retirement(setup, tmp_path, monkeypatch):
    s, t, doc, suite, req, p, rt = setup
    b = Controlled()
    _, make, _ = prepared(setup, tmp_path, b)
    make().advance()
    end = rt.infrastructure_end
    once = []

    def fail(host, **facts):
        if not once:
            once.append(True)
            raise OSError("controlled crash after cleanup receipt")
        return end(host, **facts)

    monkeypatch.setattr(rt, "infrastructure_end", fail)
    with pytest.raises(OSError):
        make().cleanup()
    effects = len(b.effects)
    assert make().cleanup()["status"] == "observed" and len(b.effects) == effects


def test_cleanup_reopens_after_process_end_retained_disk(setup, tmp_path, monkeypatch):
    s, t, doc, suite, req, p, rt = setup
    b = Controlled()
    _, make, _ = prepared(setup, tmp_path, b)
    make().advance()
    end = rt.infrastructure_end
    once = []

    def fail(host, **facts):
        if facts.get("storage_removed") and not once:
            once.append(True)
            raise OSError("controlled crash with retained disk")
        return end(host, **facts)

    monkeypatch.setattr(rt, "infrastructure_end", fail)
    with pytest.raises(OSError):
        make().cleanup()
    with s.host.transaction() as c:
        assert (
            c.execute("SELECT state FROM allocations WHERE key=?", (rt.infrastructure["keys"]["process"],)).fetchone()[
                0
            ]
            == "released"
        )
        assert (
            c.execute("SELECT state FROM allocations WHERE key=?", (rt.infrastructure["keys"]["storage"],)).fetchone()[
                0
            ]
            != "released"
        )
    n = len(b.effects)
    assert make().cleanup()["status"] == "observed" and len(b.effects) == n


def test_closed_configuration_and_linux_lock_static():
    from pathlib import Path
    import yaml
    import sys
    import hashlib

    root = Path(__file__).resolve().parents[1] / "fixtures/personal-history/preparation"
    c = yaml.safe_load((root / "lima.yaml").read_text())
    assert c["base"] == [] and c["mounts"] == [] and c["plain"] is True and c["provision"] == [] and c["probes"] == []
    assert c["containerd"] == {"system": False, "user": False} and c["rosetta"] == {"enabled": False, "binfmt": False}
    assert (
        c["ssh"]["loadDotSSHPubKeys"] is False
        and c["ssh"]["forwardAgent"] is False
        and c["propagateProxyEnv"] is False
        and c["hostResolver"]["enabled"] is False
    )
    assert all(r["ignore"] is True for r in c["portForwards"])
    lock = json.loads((root / "GUEST_LOCK.json").read_text())
    assert (
        lock["status"] == "METADATA_LOCK_COMPLETE"
        and lock["target"]["arch"] == "aarch64"
        and lock["target"]["python"] == "3.13.15"
    )
    assert not lock["blockers"] and not lock["transfer_performed"]
    for pkg in lock["packages"]:
        assert (
            len(pkg["sha256"]) == 64
            and pkg["bytes"] > 0
            and "macos" not in pkg["filename"]
            and "x86_64" not in pkg["filename"]
            and pkg["artifact_observed"] is False
        )
    plan = json.loads((root / "PLAN.json").read_text())
    for name, item in plan["inputs"].items():
        b = (root / name).read_bytes()
        assert len(b) == item["bytes"] and hashlib.sha256(b).hexdigest() == item["sha256"]
    assert json.loads((root / "PLAN_BINDING.json").read_text())["actual_grant"] is False
