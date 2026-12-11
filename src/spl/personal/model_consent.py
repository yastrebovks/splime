"""Explicit exact-plan production consent within one immutable lifetime envelope."""

from typing import Any

from .database import decode, encode
from .model_catalog import ModelError
from .validation import canonical, digest, integer, utc_now


def approve(models: Any, plan_id: str, hashed: str, envelope: dict[str, Any]) -> dict[str, Any]:
    if models.transport.fixture or models.catalog.fixture:
        raise ModelError("production_consent_fixture_denied")
    if (
        not isinstance(envelope, dict)
        or set(envelope)
        != {"schema_version", "authorization", "additional_limit_bytes", "historical_carry_bytes", "history_refs"}
        or type(envelope["schema_version"]) is not int
        or envelope["schema_version"] != 1
    ):
        raise ModelError("download_envelope_invalid")
    integer(envelope["additional_limit_bytes"], minimum=1, maximum=2_199_023_255_552)
    integer(envelope["historical_carry_bytes"], minimum=0, maximum=2_199_023_255_552)
    if not isinstance(envelope["authorization"], str) or not 1 <= len(envelope["authorization"]) <= 4096:
        raise ModelError("download_envelope_invalid")
    refs = envelope["history_refs"]
    if (
        not isinstance(refs, list)
        or not 1 <= len(refs) <= 16
        or any(
            not isinstance(r, dict)
            or set(r) != {"path", "sha256"}
            or not isinstance(r["path"], str)
            or len(r["path"]) > 4096
            or not isinstance(r["sha256"], str)
            or __import__("re").fullmatch("[0-9a-f]{64}", r["sha256"]) is None
            for r in refs
        )
    ):
        raise ModelError("download_envelope_invalid")
    # No arbitrary SQL/cache manipulation. Scope is the persisted exact plan,
    # not a general source permission; every nonzero plan needs its own click.
    with models.lock, models.store.transaction() as conn:
        plan = models._plan(conn, plan_id, hashed)
        old = conn.execute("SELECT * FROM model_download_consents WHERE plan_id=?", (plan_id,)).fetchone()
        if old:
            saved = decode(old["body"])
            if saved["envelope_digest"] != digest(envelope) or old["digest"] != hashed:
                raise ModelError("idempotency_conflict")
            return saved
        policy = conn.execute("SELECT * FROM model_download_policy WHERE id=1").fetchone()
        if (
            plan["fixture"]
            or plan["download_policy_revision"] != policy["revision"]
            or plan["policy_revision"] != models.host.policy()["revision"]
            or plan["catalog_digest"]
            != conn.execute(
                "SELECT c.digest FROM model_catalogs c JOIN model_catalog_current p ON p.revision=c.revision"
            ).fetchone()[0]
        ):
            raise ModelError("plan_changed")
        previous = conn.execute("SELECT body FROM model_download_envelope WHERE id=1").fetchone()
        if previous and canonical(decode(previous[0])) != canonical(envelope):
            raise ModelError("download_envelope_changed")
        if not previous:
            if policy["network_limit"] or policy["network_debited"]:
                raise ModelError("download_envelope_changed")
            conn.execute("INSERT INTO model_download_envelope VALUES(1,?)", (encode(envelope),))
            conn.execute(
                "UPDATE model_download_policy SET network_limit=?,revision=revision+1 WHERE id=1",
                (envelope["additional_limit_bytes"],),
            )
        current = conn.execute("SELECT * FROM model_download_policy WHERE id=1").fetchone()
        if plan["network_budget_bytes"] > current["network_limit"] - current["network_debited"]:
            raise ModelError("network_budget_exhausted")
        body = {
            "schema_version": 1,
            "plan_id": plan_id,
            "digest": hashed,
            "envelope_digest": digest(envelope),
            "policy_revision": current["revision"],
            "approved_at": utc_now(),
            "historical_carry_bytes": envelope["historical_carry_bytes"],
            "additional_limit_bytes": current["network_limit"],
            "lifetime_limit_bytes": current["network_limit"] + envelope["historical_carry_bytes"],
            "files": [{k: f[k] for k in ("sha256", "bytes", "sources", "upstream_revision")} for f in plan["files"]],
        }
        conn.execute(
            "INSERT INTO model_download_consents VALUES(?,?,?,?)", (plan_id, hashed, current["revision"], encode(body))
        )
        return body


def approve_attempt(
    models: Any, plan_id: str, hashed: str, sha256: str, authorization: dict[str, Any]
) -> dict[str, Any]:
    """One additional lifetime attempt, only for one explicitly approved exact plan.

    No ambient permission from URLs, retry loops or source observations. A second
    extension for the same artifact is impossible; original three remain spent.
    """
    import re

    if not isinstance(sha256, str) or re.fullmatch("[0-9a-f]{64}", sha256) is None:
        raise ModelError("attempt_grant_invalid")
    if models.transport.fixture or models.catalog.fixture or models.files.unknown_handles:
        raise ModelError("attempt_grant_denied")
    if (
        not isinstance(authorization, dict)
        or set(authorization) != {"path", "sha256", "statement"}
        or not isinstance(authorization["path"], str)
        or not 1 <= len(authorization["path"]) <= 4096
        or not isinstance(authorization["sha256"], str)
        or re.fullmatch("[0-9a-f]{64}", authorization["sha256"]) is None
        or not isinstance(authorization["statement"], str)
        or not 1 <= len(authorization["statement"]) <= 4096
    ):
        raise ModelError("attempt_grant_invalid")
    with models.lock, models.store.transaction() as conn:
        plan = models._plan(conn, plan_id, hashed)
        request_digest = digest(
            {"plan_id": plan_id, "digest": hashed, "sha256": sha256, "authorization": authorization, "limit": 4}
        )
        previous = conn.execute("SELECT body FROM model_transfer_attempt_grants WHERE sha256=?", (sha256,)).fetchone()
        if previous:
            saved = decode(previous[0])
            if saved["request_digest"] != request_digest:
                raise ModelError("attempt_grant_changed")
            return saved
        consent = conn.execute("SELECT * FROM model_download_consents WHERE plan_id=?", (plan_id,)).fetchone()
        policy = conn.execute("SELECT * FROM model_download_policy WHERE id=1").fetchone()
        envelope = conn.execute("SELECT body FROM model_download_envelope WHERE id=1").fetchone()
        transfer = conn.execute("SELECT * FROM model_transfers WHERE sha256=?", (sha256,)).fetchone()
        if (
            not consent
            or consent["digest"] != hashed
            or consent["policy_revision"] != policy["revision"]
            or not envelope
        ):
            raise ModelError("download_consent_required")
        if plan["policy_revision"] != models.host.policy()["revision"] or not any(
            f["sha256"] == sha256 and not f["cached"] for f in plan["files"]
        ):
            raise ModelError("plan_changed")
        if (
            not transfer
            or transfer["attempts"] != 3
            or transfer["state"] != "failed"
            or transfer["io_key"] is not None
            or transfer["reason"] not in {"transfer_retry_exhausted", "transfer_io", "response_truncated"}
        ):
            raise ModelError("attempt_grant_denied")
        body = {
            "schema_version": 1,
            "request_digest": request_digest,
            "plan_id": plan_id,
            "digest": hashed,
            "sha256": sha256,
            "from_attempts": 3,
            "limit": 4,
            "policy_revision": policy["revision"],
            "envelope_digest": digest(decode(envelope[0])),
            "network_debited_at_grant": policy["network_debited"],
            "authorization": authorization,
            "approved_at": utc_now(),
        }
        conn.execute(
            "INSERT INTO model_transfer_attempt_grants VALUES(?,?,?,?)", (sha256, plan_id, hashed, encode(body))
        )
        return body
