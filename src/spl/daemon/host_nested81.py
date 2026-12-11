"""Physical containment for exact server-enrolled guest probes, not a new allocator.

Logical demands remain nonzero/immutable. Only an active physical VM envelope
covers them; host controls and independent processes are always additive.
"""

import json
from spl.personal.validation import digest
from spl.personal.errors import PersonalError, ErrorCode

LIVE = {"reserved", "preparing", "starting", "active", "quarantined", "draining"}


def proof(host, c, row):
    m = json.loads(row["consumer"] or "{}") or {}
    n = m.get("nested81")
    if n is None:
        return None
    try:
        if (
            m.get("kind") != "qualification12"
            or set(n) != {"enrolment_digest"}
            or m.get("allocation_key81") != row["key"]
            or row["process"] is not None
            or row["prep"] is not None
        ):
            raise ValueError()
        b = m["infrastructure12"]
        parent = c.execute("SELECT * FROM allocations WHERE key=?", (b["keys"]["process"],)).fetchone()
        storage = c.execute("SELECT * FROM allocations WHERE key=?", (b["keys"]["storage"],)).fetchone()
        if parent is None or storage is None:
            raise ValueError()
        for kind, p in [("process", parent), ("storage", storage)]:
            if (
                p["digest"] != b["allocations"][kind]
                or p["state"] not in {"reserved", "active"}
                or p["uncertainty"] is not None
                or p["scope"] != b["scope"]
                or p["link"] != b["generation"]
                or p["epoch"] != host.epoch
            ):
                raise ValueError()
        events = [
            json.loads(x[0])
            for x in c.execute(
                "SELECT body FROM preparation_events WHERE allocation=?ORDER BY ordinal", (parent["key"],)
            )
        ]
        e = next(
            x["receipt"]
            for x in events
            if x.get("step") in {"bootstrap81_enrolment", "solution85_enrolment"}
            and x["state"] == "observed"
            and digest(x["receipt"]) == n["enrolment_digest"]
        )
        if (
            e["authority_id"] != host.authority_id
            or e["parents"] != b["allocations"]
            or e["generation"] != b["generation"]
            or e["profile_digest"] != b["profile_digest"]
            or e["profile"]["local_image"]["preparation_generation"] != b["generation"]
            or e["scope"] not in {"FIXED_OWNER_BACKEND_PROBES81", "SOLUTION_RUNTIME85"}
            or e["ready"] is not False
        ):
            raise ValueError()
        p = json.loads(parent["demand"])
        s = json.loads(storage["demand"])
        caps = e["guest_caps"]
        if (
            p["loading_bytes"] < 2560 << 20
            or p["cpu_millicores"] < 2000
            or p["processes"] < 32
            or s["disk_bytes"] < 24 << 30
            or caps
            != dict(
                memory_bytes=256 << 20,
                cpu_millicores=500,
                pids=16,
                tmp_bytes=16 << 20,
                output_bytes=65536,
                simultaneous=1,
                control_bytes=256 << 20,
            )
        ):
            raise ValueError()
        d = json.loads(row["demand"])
        if (
            d["tool_bytes"] > caps["memory_bytes"]
            or d["cpu_millicores"] > 500
            or d["processes"] > 16
            or d["disk_bytes"] > 33 << 20
            or d["vram_bytes"]
            or any(d[k] for k in ("resident_bytes", "scratch_bytes", "loading_bytes"))
        ):
            raise ValueError()
        if row["scope"] != "qualification12:" + e["installation_id"] or m.get("task_id") is None:
            raise ValueError()
        peers = []
        for x in c.execute(
            "SELECT * FROM allocations WHERE state IN('reserved','preparing','starting','active','quarantined','draining')AND key<>?",
            (row["key"],),
        ):
            other = json.loads(x["consumer"] or "{}") or {}
            same = other.get("nested81") == n
            if e["scope"] == "SOLUTION_RUNTIME85":
                dep = other.get("infrastructure12") or {}
                same = bool(other.get("nested81") and dep.get("keys", {}).get("process") == b["keys"]["process"])
            if same:
                peers.append(x)
        if peers:
            raise ValueError()  # one probe at a time, including unknown children
        return dict(enrolment=e, parent=parent, storage=storage)
    except (ValueError, KeyError, StopIteration, TypeError):
        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN) from None


def projection(host, c, row, demand, allocation_keys=None):
    p = proof(host, c, row)
    if p is None:
        return None
    if allocation_keys is not None and not {p["parent"]["key"], p["storage"]["key"]} <= set(allocation_keys):
        return None
    if demand != json.loads(row["demand"]):
        raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
    return {
        **demand,
        **{
            k: 0
            for k in (
                "resident_bytes",
                "scratch_bytes",
                "loading_bytes",
                "tool_bytes",
                "cpu_millicores",
                "processes",
                "disk_bytes",
            )
        },
    }


def remote_observed(c, row):
    if row["uncertainty"] is not None:
        return False
    for x in c.execute("SELECT body FROM preparation_events WHERE allocation=?ORDER BY ordinal DESC", (row["key"],)):
        e = json.loads(x[0])
        if (
            e.get("kind") == "bootstrap81_container_started"
            and e["allocation_digest"] == row["digest"]
            and e["container_id"]
            and e["watchdog"]["armed"] is True
        ):
            return True
    return bool(row["no_start_proven"])
