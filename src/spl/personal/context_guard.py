"""Current09 provenance checks shared by controller and canonical worker."""

from typing import Any
from .database import decode
from .validation import digest, validate
from .errors import ErrorCode, PersonalError


def check(store: Any, host: Any, c: Any, context: dict) -> None:
    from spl.daemon.resource_modes import matches

    matches(host, context.get("resource_profile"))
    ref = context.get("policy_ref")
    validate("revision_ref", ref)
    row = c.execute(
        "SELECT body FROM metadata WHERE kind='policy' AND id=? AND revision=?", (ref["id"], ref["revision"])
    ).fetchone()
    if not row or decode(row[0])["state"] != "approved":
        raise PersonalError(ErrorCode.PIN_MISSING)
    from .context_policy import safe_template

    policy = decode(row[0])
    safe_template(policy["template"], policy["context09"]["variables"])
    if c.execute(
        "SELECT 1 FROM policy09_revocations WHERE id=? AND revision=?", (ref["id"], ref["revision"])
    ).fetchone():
        raise PersonalError(ErrorCode.REVOKED)
    plan = c.execute(
        "SELECT body FROM context09_plans WHERE digest=?", (context.get("context_plan_digest"),)
    ).fetchone()
    if not plan:
        raise PersonalError(ErrorCode.PIN_MISSING)
    p = decode(plan[0])
    from .context_retention15 import deleted

    generation = (p.get("source_manifest") or {}).get("generation")
    if generation and deleted(c, "index", generation):
        raise PersonalError(ErrorCode.PIN_MISSING)
    if p.get("digest") != digest({k: v for k, v in p.items() if k != "digest"}) or (
        p.get("installation_id"),
        p.get("project_id"),
        p.get("owner_id"),
    ) != (store.installation_id, store.project_id, store.owner_id):
        raise PersonalError(ErrorCode.PIN_MISSING)
    if (
        p["policy_ref"] != ref
        or p["policy_digest"] != digest(decode(row[0]))
        or p["resource_profile"] != context["resource_profile"]
    ):
        raise PersonalError(ErrorCode.PIN_MISSING)
    if context["model_pin"] is not None and context["model_pin"]["prompt_digest"] != decode(row[0])["digest"]:
        raise PersonalError(ErrorCode.PIN_MISSING)
    for r in p["source_refs"]:
        source = c.execute(
            "SELECT project_id,revoked FROM context09_sources WHERE id=? AND revision=?", (r["id"], r["revision"])
        ).fetchone()
        if not source or source[0] != store.project_id or source[1]:
            raise PersonalError(ErrorCode.REVOKED)

    if p.get("source_manifest"):
        from types import SimpleNamespace
        from .context_sources import ContextSources

        ContextSources(SimpleNamespace(store=store, host=host)).check_current(c, p["source_manifest"])
