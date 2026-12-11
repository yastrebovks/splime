"""Exact sandbox parent dependency inside the existing Host gate/transaction.

No new allocator/table and no physical evidence issuer. Child metadata is immutable.
"""

import json
import re
from spl.personal.errors import PersonalError, ErrorCode

LIVE = {"reserved", "preparing", "starting", "active", "quarantined", "draining"}


def consumer(value):
    if value is None:
        return {}
    if type(value) is not dict or ("kind" in value and type(value["kind"]) is not str):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    return value


def decoded(row):
    return consumer(json.loads(row["consumer"]))


def owned(row):
    return row is not None and decoded(row).get("kind", "").startswith("qualification12_infrastructure_")


def require(
    host, c, scope, value, *, allowed_uncertainty=frozenset(), allowed_states=frozenset({"reserved", "active"})
):
    meta = consumer(value)
    b = meta.get("infrastructure12")
    if b is None:
        return
    if (
        meta.get("kind") != "qualification12"
        or type(b) is not dict
        or set(b) != {"authority_id", "scope", "keys", "generation", "profile_digest", "evidence_kind", "allocations"}
    ):
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    if (
        b["authority_id"] != host.authority_id
        or not scope.startswith("qualification12:")
        or (
            b["scope"] != "qualification12infra:" + scope.split(":", 1)[1]
            and b.get("evidence_kind") != "ACTUAL_SOLUTION_RUNTIME85"
        )
        or type(b["keys"]) is not dict
        or set(b["keys"]) != {"process", "storage"}
        or type(b["allocations"]) is not dict
        or set(b["allocations"]) != {"process", "storage"}
        or type(b["generation"]) is not str
        or type(b["profile_digest"]) is not str
        or re.fullmatch("[a-f0-9]{64}", b["profile_digest"]) is None
    ):
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    if b.get("evidence_kind") == "ACTUAL_SOLUTION_RUNTIME85" and meta.get("nested81") is None:
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    if meta.get("nested81") is not None:
        from .host_nested81 import proof

        row = c.execute("SELECT * FROM allocations WHERE key=?", (meta.get("allocation_key81", ""),)).fetchone()
        if row is None:
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        proof(host, c, row)
    for kind, key in b["keys"].items():
        row = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
        if (
            row is None
            or key != "sandbox12infra:" + b["generation"] + ":" + kind
            or row["scope"] != b["scope"]
            or row["link"] != b["generation"]
            or row["digest"] != b["allocations"][kind]
            or decoded(row).get("kind") != "qualification12_infrastructure_" + kind
            or row["state"] not in allowed_states
            or row["uncertainty"] is not None
            and row["uncertainty"] not in allowed_uncertainty
        ):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)


def children(c, binding, installation):
    for row in c.execute(
        "SELECT * FROM allocations WHERE state IN ('reserved','preparing','starting','active','quarantined','draining')"
    ):
        dep = decoded(row).get("infrastructure12")
        if (
            dep is None
            or type(dep) is not dict
            or type(dep.get("keys")) is not dict
            or type(dep.get("allocations")) is not dict
        ):
            if row["scope"] == "qualification12:" + installation:
                return True
            continue
        refs = {(v, binding["allocations"].get(k)) for k, v in binding["keys"].items()}
        if refs & {(v, dep["allocations"].get(k)) for k, v in dep["keys"].items()}:
            return True
    return False
