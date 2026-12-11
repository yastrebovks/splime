"""Exact stage14 physical campaign allowlist in the existing finite85 journal.

No grant is created here. Historical85/88 sources keep owner-only semantics.
A new explicit grant must pin component, PRE_ACTUAL and every operation/caller.
Slots are consumed once even on unknown admission; no cap or expense is reset.
"""

import json
import re
from .validation import validate, digest
from .model_catalog import ModelError

KIND = "MCP14_REVIEW92_V1"


def checked(source):
    if (
        type(source) is not dict
        or set(source) != {"kind", "pre_actual_sha256", "component_digest", "candidate_wheel_sha256", "calls"}
        or source["kind"] != KIND
    ):
        raise ModelError("mcp14_physical_grant_schema")
    for k in ("pre_actual_sha256", "component_digest", "candidate_wheel_sha256"):
        if type(source[k]) is not str or not re.fullmatch("[a-f0-9]{64}", source[k]):
            raise ModelError("mcp14_physical_grant_pin")
    if type(source["calls"]) is not list or not 1 <= len(source["calls"]) <= 19:
        raise ModelError("mcp14_physical_call_cap")
    seen = set()
    counts = dict(prep=0, test=0, ordinary=0)
    for call in source["calls"]:
        if (
            type(call) is not dict
            or set(call)
            != {
                "operation_key",
                "kind",
                "caller_id",
                "owner_id",
                "installation_id",
                "solution_ref",
                "arguments_digest",
                "preparation_plan_digest",
            }
            or call["kind"] not in counts
        ):
            raise ModelError("mcp14_physical_call_schema")
        for k in ("operation_key", "caller_id", "owner_id", "installation_id"):
            validate("personal_id", call[k])
        if call["operation_key"] in seen:
            raise ModelError("mcp14_physical_call_duplicate")
        seen.add(call["operation_key"])
        counts[call["kind"]] += 1
        if call["kind"] == "prep":
            if (
                call["caller_id"] != call["owner_id"]
                or call["solution_ref"] is not None
                or call["arguments_digest"] is not None
                or not isinstance(call["preparation_plan_digest"], str)
                or not re.fullmatch("[a-f0-9]{64}", call["preparation_plan_digest"])
            ):
                raise ModelError("mcp14_physical_prep_scope")
        else:
            validate("solution_ref", call["solution_ref"])
            if call["preparation_plan_digest"] is not None:
                raise ModelError("mcp14_physical_call_scope")
            if call["kind"] == "test":
                if call["caller_id"] != call["owner_id"] or call["arguments_digest"] is not None:
                    raise ModelError("mcp14_physical_test_scope")
            elif type(call["arguments_digest"]) is not str or not re.fullmatch(
                "[a-f0-9]{64}", call["arguments_digest"]
            ):
                raise ModelError("mcp14_physical_arguments_pin")
    if counts["prep"] > 3 or counts["test"] + counts["ordinary"] > 16:
        raise ModelError("mcp14_physical_call_cap")
    return source


def caller(source, store, key, snapshot, prep):
    checked(source)
    from .mcp_wrapper14 import verify_component

    if verify_component()["digest"] != source["component_digest"]:
        raise ModelError("mcp14_physical_component_changed")
    matches = [
        x
        for x in source["calls"]
        if x["operation_key"] == key
        and x["owner_id"] == store.owner_id
        and x["installation_id"] == store.installation_id
    ]
    if len(matches) != 1:
        raise ModelError("mcp14_physical_operation_unassigned")
    call = matches[0]
    text = snapshot["payload"]["text"]
    if prep:
        if call["kind"] != "prep" or text != "Trusted environment preparation73:" + call["preparation_plan_digest"]:
            raise ModelError("mcp14_physical_prep_changed")
        return call["caller_id"]
    from spl.daemon.scoped_campaign11 import reader

    with reader(store.home / "personal.sqlite3") as db:
        if snapshot["context"]["route"] == "approved_solution":
            if call["kind"] != "ordinary" or snapshot["context"]["solution_ref"] != call["solution_ref"]:
                raise ModelError("mcp14_physical_solution_changed")
            row = db.execute(
                "SELECT body FROM task08_previews WHERE draft_id=? AND draft_revision=?",
                (snapshot["draft_id"], snapshot["draft_revision"]),
            ).fetchone()
            if row is None:
                raise ModelError("mcp14_physical_preview_missing")
            plan = json.loads(row[0])
            binding = plan.get("solution85", {})
            if (
                plan["snapshot"] != snapshot
                or digest(binding.get("arguments")) != call["arguments_digest"]
                or binding.get("solution_ref") != call["solution_ref"]
                or snapshot["scope"]["effects"] != "read_selected_write_task"
                or snapshot["scope"]["input_refs"]
            ):
                raise ModelError("mcp14_physical_arguments_changed")
            if call["caller_id"] != store.owner_id:
                parent = snapshot["authorization_template_ref"]
                if parent is None:
                    raise ModelError("mcp14_physical_caller_changed")
                row = db.execute(
                    "SELECT body FROM authorizations WHERE id=? AND revision=?", (parent["id"], parent["revision"])
                ).fetchone()
                # Table is the existing shared authorization authority.
                if row is None or json.loads(row[0])["binding"] != {
                    "kind": "connection",
                    "connection_id": call["caller_id"],
                }:
                    raise ModelError("mcp14_physical_caller_changed")
        else:
            if call["kind"] != "test":
                raise ModelError("mcp14_physical_task_class")
            pd = text.removeprefix("QualificationRequest12 ")
            rows = db.execute(
                "SELECT body FROM solution12_requests WHERE json_extract(body,'$.digest')=? AND owner_id=?",
                (pd, store.owner_id),
            ).fetchall()
            if len(rows) != 1 or json.loads(rows[0][0])["solution_ref"] != call["solution_ref"]:
                raise ModelError("mcp14_physical_test_changed")
    return call["caller_id"]
