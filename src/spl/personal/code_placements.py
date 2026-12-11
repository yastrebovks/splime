"""Explicit host approvals bind immutable Function versions and reviewed locks."""

from copy import deepcopy
import json
import platform
import sys
import time

from .local_python.environment import write_json
from .local_python.service import PythonFailure
from .validation import digest, new_id


class HostProposalGrant:
    def __init__(self, entity, check):
        self.entity = entity
        self.check = check

    def verify(self, saved):
        if (
            saved["id"] != self.entity
            or saved["state"] not in {"draft", "approved"}
            or not saved.get("code_placement", {}).get("one_call")
        ):
            raise PythonFailure("sandbox_proposal_changed", 409, "The one-call host code approval changed.")
        self.check()


def approve_proposal(service, entity, value):
    agents = service.agents
    required = {
        "operation_id",
        "expected_revision",
        "pending_id",
        "pending_digest",
        "review_id",
        "review_digest",
        "confirmations",
    }
    if type(value) is not dict or set(value) != required:
        raise PythonFailure("invalid_schema", 422, "Review and approve this exact proposed host call.")

    def current():
        run = agents._check(entity)
        pending = run.get("pending")
        if (
            run["state"] != "waiting_for_answer"
            or not pending
            or pending.get("kind") not in {"sandbox_code", "sandbox_dependencies"}
            or pending["id"] != value["pending_id"]
            or pending["digest"] != value["pending_digest"]
            or run["revision"] != value["expected_revision"]
            or run["pinned"]["definition"]["propose_function"]["approval"] != "ask"
        ):
            raise PythonFailure("proposal_changed", 409, "The exact Ask-each-time proposal changed.")
        return pending

    with agents.lock:
        pending = deepcopy(current())
    saved = service.code_placements.approve(
        pending["solution_id"],
        {
            "operation_id": value["operation_id"],
            "source_digest": pending["source_digest"],
            "review_id": value["review_id"],
            "review_digest": value["review_digest"],
            "confirmations": value["confirmations"],
        },
        one_call=pending["id"],
    )
    try:
        with agents.lock:
            current()
            agents._event(
                entity,
                "approval_decision",
                decision="approve_host",
                pending_id=pending["id"],
                source_digest=pending["source_digest"],
                placement="host",
                notice="Outside sandbox",
            )
            agents._update(entity, state="queued", decision="approve_host", host_function_id=saved["id"])
            agents._launch(entity)
            return agents.status(entity)
    except PythonFailure:
        service.placements.revoke(saved["code_placement"]["id"])
        raise


class CodePlacements:
    def __init__(self, service):
        self.service = service
        self.python = service.local_python
        self.root = self.python.root / "host-reviews"
        self.root.mkdir(exist_ok=True, mode=0o700)

    def review(self, entity, value):
        self.python._mutation()
        saved = self.python.functions.get(entity)
        if (
            type(value) is not dict
            or set(value) != {"source_digest", "consent_metadata_lookup"}
            or value["source_digest"] != saved["source_digest"]
            or value["consent_metadata_lookup"] is not True
        ):
            raise PythonFailure(
                "source_changed", 409, "Review this exact code before looking up host dependency metadata."
            )
        if saved["provenance"] not in {"generated", "external"}:
            raise PythonFailure("invalid_provenance", 422, "Host code consent applies to generated or external code.")
        from .sandbox_dependencies import resolve

        entity = new_id()
        directory = self.root / entity
        lock = resolve(
            saved["dependencies"],
            directory,
            machine=platform.machine(),
            python=self.python,
            operation_id=new_id(),
            host=True,
        )
        result = {
            "id": entity,
            "solution_id": saved["id"],
            "source_digest": saved["source_digest"],
            "dependencies": saved["dependencies"],
            "state": "ready",
            "lock": lock,
            "created_at": time.time(),
        }
        result["digest"] = digest(result)
        write_json(directory / "review.json", result)
        return result

    def approve(self, entity, value, *, one_call=None):
        self.python._mutation()
        saved = self.python.functions.get(entity)
        keys = {"operation_id", "source_digest", "confirmations", "review_id", "review_digest"}
        if (
            type(value) is not dict
            or not keys <= set(value)
            or set(value) - keys - {"model_access"}
            or value["source_digest"] != saved["source_digest"]
        ):
            raise PythonFailure("source_changed", 409, "Approve the exact code, host lock and risk confirmation shown.")
        from .local_python.service import operation_id

        operation_id(value["operation_id"])
        receipt_key = "host-code-approval:" + value["operation_id"]
        command_digest = digest({"entity": entity, "value": value, "one_call": one_call})
        with self.service.store.transaction() as conn:
            prior = conn.execute("SELECT body FROM task_model_settings WHERE key=?", (receipt_key,)).fetchone()
        if prior:
            prior = json.loads(prior[0])
            if prior["digest"] != command_digest:
                raise PythonFailure("idempotency_conflict", 409, "This code approval has different details.")
            return self.python.functions.get(prior["id"])
        confirmation = "host_generated_code" if saved["provenance"] == "generated" else "host_external_code"
        if saved["provenance"] not in {"generated", "external"} or value["confirmations"] != [confirmation]:
            raise PythonFailure(
                "placement_consent_required",
                403,
                "Confirm that you reviewed this code and accept its full user permissions outside the sandbox.",
            )
        from .validation import validate

        validate("personal_id", value["review_id"])
        path = self.root / value["review_id"] / "review.json"
        if not path.is_file():
            raise PythonFailure("host_review_missing", 409, "Prepare and review the exact host dependency lock first.")
        review = json.loads(path.read_text())
        if (
            review["digest"] != value["review_digest"]
            or review["solution_id"] != entity
            or review["source_digest"] != saved["source_digest"]
        ):
            raise PythonFailure("host_review_changed", 409, "The reviewed host dependency lock changed.")
        from .sandbox_dependencies import transfer

        transfer(review["lock"], self.root / value["review_id"] / "wheels")
        decision = {
            "id": new_id(),
            "placement": "host",
            "confirmations": [confirmation],
            "source_function": saved["function_ref"],
            "one_call": one_call,
            "wheel_directory": str(self.root / value["review_id"] / "wheels"),
        }
        body = {
            k: deepcopy(saved[k])
            for k in ("source", "filename", "entrypoint", "name", "dependencies", "provenance", "side_effects")
        }
        if value.get("model_access"):
            body["model_access"] = value["model_access"]
        new = self.python.save(
            {**body, "operation_id": value["operation_id"]},
            function_id=saved["function_id"],
            _reviewed_from=saved["function_ref"],
            _dependency_review=review,
            _host_decision=decision,
            _generated_by=saved.get("generated_by"),
        )
        with self.python.lock, self.service.store.transaction() as conn:
            self.service.placements._insert(
                conn,
                {
                    "id": decision["id"],
                    "engine": "python",
                    "engine_version": str(sys.version_info[:3]),
                    "scope": ("proposal_call:" + one_call) if one_call else "function_version:" + new["id"],
                    "placement": "host",
                    "risk_tier": "C",
                    "accelerator": "cpu",
                    "confirmations": [confirmation],
                    "source": "approve_code",
                },
            )
            if one_call is None:
                new.update(state="approved", approved_at=time.time())
                self.python._put("solutions", new, conn)
            from .database import encode

            conn.execute(
                "INSERT INTO task_model_settings VALUES(?,?)",
                (receipt_key, encode({"digest": command_digest, "id": new["id"]})),
            )
        self.service.placements._refresh()
        return new

    def guard(self, saved):
        decision = saved.get("code_placement", {})
        current = next((p for p in self.service.placements.list() if p["id"] == decision.get("id")), None)
        if current is None or current["revoked_at"] is not None:
            raise PythonFailure(
                "placement_consent_required",
                403,
                "The consent to run this exact Function outside the sandbox was revoked.",
            )
        if current["scope"].startswith("function_version:") and current["scope"] != "function_version:" + saved["id"]:
            raise PythonFailure(
                "placement_consent_required", 403, "Host consent does not apply to this Function version."
            )
