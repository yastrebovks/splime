"""Prebuilt grouped approval shapes, filled directly after ACK/positive end.

No Host, DB mutation, grant creation or dispatch. Unknown targets still need the
user's exact subsequent permission; a template has approval=None and is unusable.
"""

from typing import Any

from .core import digest, encoded, require
from .upstream_contract import (
    AUTHORIZATION_RECORD_LIMIT,
    OBSERVATION_RECORD_LIMIT,
    authorization,
    connection_credit,
    request_bytes,
    target_summary,
    url_policy,
)
from .freshness import decision


def grouped(
    plan: dict[str, Any],
    heads: list[dict[str, Any]],
    phase: str,
    *,
    continuation: str | None = None,
    fixture_nonce: str | None = None,
    now: dict[str, int] | None = None,
) -> dict[str, Any]:
    require(phase in ("headers", "body") and type(heads) is list and 1 <= len(heads) <= 6, "PROPOSAL_INPUT")
    resources = {r["id"]: r for r in plan["resources"]}
    seen = set()
    rows = []
    for item in heads:
        require(
            set(item) == {"sha256", "record"}
            and len(encoded(item["record"])) <= OBSERVATION_RECORD_LIMIT
            and digest(encoded(item["record"])) == item["sha256"],
            "PROPOSAL_OBSERVATION_SHA",
        )
        ob = item["record"]
        r = resources.get(ob["resource"])
        require(r is not None and r["id"] not in seen and ob["phase"] == "headers", "PROPOSAL_RESOURCE")
        assert r is not None
        seen.add(r["id"])
        if phase == "headers":
            require(
                ob["status"] in (301, 302, 303, 307, 308) and type(ob["location"]) is str, "PROPOSAL_REDIRECT"
            )
            target = ob["location"]
            validator = None
        else:
            from .upstream_session import UpstreamSession

            UpstreamSession.check_head(r, ob["status"], ob["headers"])
            target = ob["target"]
            validator = ob["headers"]["etag"]
        url_policy(target, fixture=plan["scope"] == "synthetic")
        fresh = decision(ob, target, now=now)
        row = dict(
            resource=r["id"],
            revision=r["revision"],
            parent_observation=item["sha256"],
            target=target,
            target_summary=target_summary(target),
            freshness=fresh,
            method="HEAD" if phase == "headers" else "GET",
            application_credit=connection_credit() + (r["bytes"] + 1 if phase == "body" else 0),
            status="DRAFT_NOT_APPROVED" if fresh["allowed"] else "NOT_READY",
            reason=None if fresh["allowed"] else fresh.get("reason", fresh["status"]),
        )
        raw = request_bytes(r, target, phase, validator=validator, fixture_nonce=fixture_nonce)
        template = authorization(
            plan,
            r,
            phase,
            target,
            observation=item["sha256"],
            approval="\U00010000" * 256,
            continuation=continuation,
        )
        row.update(
            request_bytes=len(raw),
            request_sha256=digest(raw),
            authorization_max_approval_bytes=len(encoded(template)),
            authorization_limit=AUTHORIZATION_RECORD_LIMIT,
        )
        template["approval"] = None
        row["authorization_template"] = template
        rows.append(row)
    return dict(
        version=1,
        status="DRAFT_NOT_APPROVED"
        if all(x["status"] == "DRAFT_NOT_APPROVED" for x in rows)
        else "NOT_READY",
        phase=phase,
        rows=rows,
        requests=len(rows),
        application_cap=sum(x["application_credit"] for x in rows),
        authority_now=0,
        next="AWAIT_EXACT_USER_CONSENT" if all(x["freshness"]["allowed"] for x in rows) else "STOP",
        automatic_follow=0,
        automatic_retry=0,
        signature="NOT_VERIFIED",
    )
