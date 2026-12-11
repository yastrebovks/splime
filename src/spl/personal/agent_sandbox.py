"""Versioned built-in code proposals; approvals bind one exact call, never exports."""

from copy import deepcopy
from uuid import uuid4
from .local_python.service import PythonFailure
from .validation import digest, new_id
from .sandbox import ProposalGrant
from . import sandbox_profile as policy

PROPOSE_TOOL = {
    "type": "function",
    "function": {
        "name": "propose_function",
        "description": "Propose a Python function to run in the owner-approved Docker profile. Code and new dependencies require human review unless this exact Agent version explicitly permits automatic sandbox execution. You cannot change the sandbox profile.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["source", "dependencies"],
            "properties": {
                "source": {"type": "string", "minLength": 1, "maxLength": 16384},
                "dependencies": {"type": "array", "maxItems": 32, "items": {"type": "string", "maxLength": 200}},
                "arguments": {"type": "object", "additionalProperties": True},
            },
        },
    },
}


def checked(manager, value):
    required = {"approval", "profile", "auto_confirmed", "confirmations"}
    if (
        type(value) is not dict
        or not required <= set(value)
        or set(value) - required - {"digest", "weakenings", "warnings", "warning_details"}
        or not isinstance(value["approval"], str)
        or value["approval"] not in {"ask", "auto"}
        or type(value["auto_confirmed"]) is not bool
    ):
        policy.error(
            "invalid_sandbox_agent",
            "Choose Ask or explicitly confirmed automatic sandbox execution and one owner-reviewed profile.",
        )
    if value["approval"] == "auto" and value["auto_confirmed"] is not True:
        policy.error(
            "sandbox_auto_confirmation_required",
            "Separately confirm automatic execution of proposed code in this exact Agent version.",
            403,
        )
    profile = value["profile"]
    if type(profile) is dict and any("identity" in m for m in profile.get("mounts", []) if isinstance(m, dict)):
        policy.checked(profile, manager.limits(), captured=True)
        profile = manager.editable(profile)
    binding = manager.binding(profile)
    policy.confirmations(binding["sandbox_weakenings"], value["confirmations"])
    return {
        "approval": value["approval"],
        "auto_confirmed": value["auto_confirmed"],
        "profile": binding["sandbox_profile"],
        "confirmations": binding["sandbox_weakenings"],
        "digest": binding["sandbox_digest"],
        "weakenings": binding["sandbox_weakenings"],
        "warnings": binding["sandbox_warnings"],
        "warning_details": binding["sandbox_warning_details"],
    }


def proposal(self, entity, call):
    """Invoked by Agents._tools and dispatches only through Agents._execute."""
    r = self._check(entity)
    config = r["pinned"]["definition"]["propose_function"]
    manager = self.service.local_python.sandbox
    p = r.get("pending")
    if not p or p.get("kind") not in {"sandbox_code", "sandbox_dependencies"}:
        self._reserve(entity, tool_calls=1)
        r = self._check(entity)
        try:
            from .sandbox_dependencies import dependency_preview
            from packaging.requirements import InvalidRequirement

            try:
                dependencies = dependency_preview(call["arguments"]["dependencies"])["install"]
            except InvalidRequirement:
                return {
                    "is_error": True,
                    "code": "invalid_dependencies",
                    "content": "Use valid PyPI package names and version constraints.",
                }
            previous = next(
                (
                    t["proposal"]
                    for t in r["trace"]
                    if t["type"] == "sandbox_proposed"
                    and t["proposal"]["source"] == call["arguments"]["source"]
                    and t["proposal"]["dependencies"] == dependencies
                    and t["proposal"]["sandbox_digest"] == config["digest"]
                ),
                None,
            )
            same_proposals = {
                t["proposal"]["id"]
                for t in r["trace"]
                if t["type"] in {"sandbox_proposed", "sandbox_dependencies_review"}
                and previous
                and t["proposal"]["source_digest"] == previous["source_digest"]
            }
            if previous and any(
                t["type"] == "approval_decision"
                and t["decision"] == "deny"
                and (t.get("source_digest") == previous["source_digest"] or t.get("pending_id") in same_proposals)
                for t in r["trace"]
            ):
                message = "The owner already denied this exact code"
                self._event(entity, "proposal_denied", source_digest=previous["source_digest"], message=message)
                return {"is_error": True, "code": "owner_already_denied", "content": message}
            f = (
                self.service.local_python.functions.get(previous["solution_id"])
                if previous
                else self.service.local_python.save(
                    {
                        "operation_id": str(uuid4()),
                        "source": call["arguments"]["source"],
                        "filename": "proposed_function.py",
                        "entrypoint": None,
                        "name": None,
                        "dependencies": call["arguments"]["dependencies"],
                        "provenance": "generated",
                        "sandbox_profile": manager.editable(config["profile"]),
                    },
                    _generated_by={
                        "agent_id": r["pinned"]["id"],
                        "agent_name": r["name"],
                        "agent_version": r["pinned"]["version"],
                        "run_id": r["id"],
                        "root_run_id": r["root_run_id"],
                    },
                )
            )
        except PythonFailure as exc:
            return {"is_error": True, "code": exc.code, "content": exc.public_message}
        # Bind defaults and validate the exact signature before any approval.
        from .function_inputs import arguments_for

        try:
            arguments = arguments_for(f["input_schema"], call["arguments"].get("arguments", {}))
        except PythonFailure as exc:
            current = self._check(entity)
            if current["repairs"] >= current["pinned"]["definition"]["repair_attempts"]:
                from .agents import StopAgent

                raise StopAgent(
                    "failed",
                    "Invalid Function arguments; the approved repair budget is exhausted. " + exc.public_message,
                ) from exc
            current["repairs"] += 1
            self._save(current)
            self._event(entity, "invalid_call", code=exc.code, message=exc.public_message, repair=current["repairs"])
            return {
                "is_error": True,
                "code": exc.code,
                "content": exc.public_message,
                "input_schema": f["input_schema"],
            }
        p = {
            "kind": "sandbox_code",
            "id": new_id(),
            "name": "propose_function",
            "solution_id": f["id"],
            "function_ref": f["function_ref"],
            "source": f["source"],
            "source_digest": f["source_digest"],
            "dependencies": f["dependencies"],
            "dependency_preview": f.get("dependency_preview", {}),
            "arguments": arguments,
            "sandbox_profile": f["sandbox_profile"],
            "sandbox_digest": f["sandbox_digest"],
            "sandbox_weakenings": f["sandbox_weakenings"],
            "sandbox_warnings": f["sandbox_warnings"],
            "sandbox_warning_details": f.get("sandbox_warning_details", {}),
            "caller": r["caller"],
            "root_run_id": r["root_run_id"],
            "call_index": r["tool_index"],
            "call_digest": digest(call),
        }
        p["digest"] = digest(p)
        self._event(entity, "sandbox_proposed", proposal=p)
        automatic = config["approval"] == "auto" and config["auto_confirmed"] and not f["dependencies"]
        self._update(
            entity,
            pending=p,
            decision="sandbox_auto" if automatic else None,
            state="running" if automatic else "waiting_for_answer",
        )
        if not automatic:
            self._event(entity, "approval_requested", proposal=p)
            return None
    r = self._check(entity)

    def right():
        now = self._check(entity)
        pending = now.get("pending")
        definition = now["pinned"]["definition"]["propose_function"]
        original = self.service.local_python.functions.get(p["solution_id"])
        if original["state"] == "revoked" or original["source_digest"] != p["source_digest"]:
            policy.error("sandbox_proposal_changed", "The exact proposed Function was revoked or changed.", 403)
        if (
            not pending
            or pending["id"] != p["id"]
            or pending["digest"] != p["digest"]
            or now["tool_index"] != p["call_index"]
            or digest(now["calls"][now["tool_index"]]) != p["call_digest"]
            or definition["digest"] != p["sandbox_digest"]
            or now.get("decision") not in {"approve", "sandbox_auto", "approve_host"}
            or now.get("decision") == "sandbox_auto"
            and (definition["approval"] != "auto" or not definition["auto_confirmed"] or p["dependencies"])
        ):
            policy.error("sandbox_proposal_changed", "The exact code proposal or owner decision changed.", 403)

    right()
    if r.get("decision") == "approve_host":
        from .code_placements import HostProposalGrant

        f = self.service.local_python.functions.get(r["host_function_id"])

        def host_right():
            right()
            now = self._check(entity)
            if (
                now.get("decision") != "approve_host"
                or now.get("host_function_id") != f["id"]
                or f["code_placement"]["one_call"] != p["id"]
            ):
                policy.error("sandbox_proposal_changed", "The exact one-call host approval changed.", 403)
            self.service.code_placements.guard(f)

        grant = HostProposalGrant(f["id"], host_right)
        try:
            return self._execute(
                entity,
                {
                    "name": "propose_function",
                    "engine": "native",
                    "function_ref": f["function_ref"],
                    "solution_id": f["id"],
                    "approval": "ask",
                },
                {**call, "arguments": p["arguments"]},
                proposal_grant=grant,
                already_charged=True,
            )
        finally:
            self.service.placements.revoke(f["code_placement"]["id"])
    if p["kind"] == "sandbox_code" and p["dependencies"]:
        import time

        while True:
            right()
            try:
                review = manager.review_dependencies(
                    p["solution_id"],
                    {
                        "source_digest": p["source_digest"],
                        "consent_metadata_lookup": True,
                        "confirm_suspicious_names": bool(p.get("dependency_preview", {}).get("suspicious")),
                    },
                    _review_id=p["id"],
                    _aborted=lambda: bool(self._abort_wait(entity)),
                    _on_accepted=lambda task: self._update(
                        entity,
                        state="running",
                        queue_reason=None,
                        active={"kind": "native", "id": task["id"], "tool": {"name": "propose_function"}},
                    ),
                )
                break
            except PythonFailure as exc:
                if exc.code != "resource_wait":
                    raise
                self._update(entity, state="queued", queue_reason=exc.public_message)
                time.sleep(0.05)
        right()
        p = {**p, "kind": "sandbox_dependencies", "id": new_id(), "dependency_review": review}
        p.pop("digest", None)
        p["digest"] = digest(p)
        self._event(entity, "sandbox_dependencies_review", proposal=p)
        self._update(entity, pending=p, decision=None, state="waiting_for_answer", active=None)
        return None
    if p["kind"] == "sandbox_dependencies":
        review = p["dependency_review"]
        right()
        f = manager.confirm_dependencies(
            p["solution_id"],
            {
                "operation_id": str(uuid4()),
                "review_id": review["id"],
                "review_digest": review["digest"],
                "consent": True,
            },
            _aborted=lambda: bool(self._abort_wait(entity)),
        )
        right()
    else:
        f = self.service.local_python.functions.get(p["solution_id"])
    grant = ProposalGrant(f["id"], right)
    return self._execute(
        entity,
        {
            "name": "propose_function",
            "engine": "native",
            "function_ref": f["function_ref"],
            "solution_id": f["id"],
            "approval": "ask",
        },
        {**call, "arguments": p["arguments"]},
        proposal_grant=grant,
        already_charged=True,
    )
