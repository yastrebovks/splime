"""End one request alias while its exact server remains owned and charged.

Only supervisor invokes this narrow path after final validated completion,
positive transport closure and an addressed idle-slot observation. It is not
generic release-by-receipt and has no untrusted API route.
"""

import json
from .host_resources import controller_identity
from spl.personal.validation import digest
from spl.personal.errors import PersonalError, ErrorCode
from .qualification11 import same_controller


def complete(host, key, parent_key, witness, proof):
    with host.transaction() as c:
        row = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
        parent = c.execute("SELECT * FROM allocations WHERE key=?", (parent_key,)).fetchone()
        if row is None or parent is None:
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        old = c.execute("SELECT body FROM physical_reconciliations WHERE allocation=?", (key,)).fetchone()
        if old:
            result = json.loads(old[0])
            if (
                row["state"] != "released"
                or result["kind"] != "owned_runtime_request_end11"
                or result["request_digest"] != row["digest"]
                or result["parent_digest"] != parent["digest"]
                or result["proof"] != proof
            ):
                raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
            return result
        from spl.personal.dispatch_process import alive

        request = json.loads(row["consumer"])
        resident = json.loads(parent["consumer"])
        if (
            row["epoch"] != host.epoch
            or parent["epoch"] != host.epoch
            or row["state"] != "active"
            or parent["state"] != "active"
            or row["uncertainty"] is not None
            or parent["uncertainty"] is not None
            or row["prep"]
            or parent["prep"]
            or not same_controller(json.loads(row["controller"]), json.loads(parent["controller"]))
            or not same_controller(json.loads(row["controller"]), controller_identity())
            or row["scope"] != parent["scope"]
            or request.get("kind") != "inference07"
            or resident.get("kind") != "model07"
            or request.get("resident") != resident.get("operation_id")
            or row["process"] != parent["process"]
            or json.loads(row["process"]) != witness
            or not alive(witness)
        ):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        if (
            set(proof)
            != {
                "kind",
                "load_operation_id",
                "generation",
                "request_operation_id",
                "transport_closed",
                "completion_validated",
                "slot",
                "witness_digest",
            }
            or proof["kind"] != "exact_idle_slot_after_validated_completion11"
            or proof["load_operation_id"] != resident["operation_id"]
            or proof["request_operation_id"] != request.get("operation_id")
            or proof["generation"] != request.get("generation")
            or proof["witness_digest"] != digest(witness)
            or proof["transport_closed"] is not True
            or proof["completion_validated"] is not True
            or proof["slot"].get("id") != 0
            or proof["slot"].get("is_processing") is not False
        ):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        result = dict(
            kind="owned_runtime_request_end11",
            authority_id=host.authority_id,
            epoch=host.epoch,
            allocation=key,
            request_digest=row["digest"],
            parent_allocation=parent_key,
            parent_digest=parent["digest"],
            proof=proof,
            resident_retained=True,
            process_end=False,
        )
        c.execute("INSERT INTO physical_reconciliations VALUES(?,?)", (key, json.dumps(result)))
        c.execute(
            "UPDATE allocations SET state='released',reason='owned_request_ended_resident_retained' WHERE key=?", (key,)
        )
        return result
