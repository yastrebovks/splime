"""Exercise production download validation without any network or model work."""

from copy import deepcopy

import pytest

from spl.daemon.host_resources import HostAuthority
from spl.personal import new_id
from spl.personal.model_catalog import ModelError
from spl.personal.model_downloads import ModelManager


def test_history_file_pin_requires_wire_projection_before_plan_lookup(store):
    host = HostAuthority.open(store.home)
    manager = ModelManager(store, host)
    plan_id, plan_digest = new_id(), "a" * 64
    envelope = {
        "schema_version": 1,
        "authorization": "Local validation only; no download is requested.",
        "additional_limit_bytes": 1024,
        "historical_carry_bytes": 0,
        "history_refs": [{"path": "/synthetic/history.json", "sha256": "b" * 64, "bytes": 12}],
    }
    try:
        with pytest.raises(ModelError, match="^download_envelope_invalid$"):
            manager.approve_plan(plan_id, plan_digest, envelope)
        projected = deepcopy(envelope)
        projected["history_refs"] = [
            {key: ref[key] for key in ("path", "sha256")} for ref in envelope["history_refs"]
        ]
        # The valid wire envelope reaches plan lookup; the synthetic plan does
        # not exist. No persisted consent, transfer, or transport is created.
        with pytest.raises(ModelError, match="^plan_missing$"):
            manager.approve_plan(plan_id, plan_digest, projected)
        with store.transaction() as conn:
            for table in ("model_download_envelope", "model_download_consents", "model_transfers"):
                assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    finally:
        manager.close()
        host.close()
