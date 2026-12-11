"""Model-less headless adapter to the existing native context provenance.

Explicit owner script approval records the policy. Delivery never approves one,
activates a global policy, constructs Model Hub, or executes context helpers.
"""

from uuid import UUID

from spl.fleet import FleetError
from .validation import digest


def policy_body(profile_digest):
    from .context_policy import METHODS

    template = (
        "Execute only the explicitly approved model-less owner function profile "
        + profile_digest
        + ". Context methods and model use are disabled; inputs are data, not permissions."
    )
    # Stable local metadata identity with UUIDv7/variant bits; no timestamp or
    # device-possession claim. Python3.13's version= argument only accepts1..5.
    number = int(digest(dict(headless_context_profile=profile_digest))[:32], 16)
    number = (number & ~(15 << 76)) | (7 << 76)
    number = (number & ~(3 << 62)) | (2 << 62)
    return dict(
        id=str(UUID(int=number)),
        revision=1,
        template=template,
        digest=digest(template),
        state="approved",
        active_for_new_tasks=False,
        model_refs=[],
        context09=dict(
            schema_version=1,
            scope="installation",
            role="tool",
            variables={},
            methods={k: "off" for k in METHODS},
            model_selection=dict(choice="rules", reference=None),
            sources=[],
            preset="uncompressed",
        ),
    )


def approve(store, profile_digest):
    """Trusted local owner approval seam, deliberately absent from transport."""
    body = policy_body(profile_digest)
    store.put_metadata("policy", body)
    return dict(id=body["id"], revision=body["revision"])


def native_plan(store, host, profile_digest, text):
    from .database import decode
    from .context_policy import safe_template
    from .context_service import ContextService

    expected = policy_body(profile_digest)
    with store.transaction() as c:
        row = c.execute(
            "SELECT body FROM metadata WHERE kind='policy' AND id=? AND revision=1", (expected["id"],)
        ).fetchone()
        if row is None or decode(row[0]) != expected:
            raise FleetError("fleet_native_owner_policy_required", 409)
        if c.execute("SELECT 1 FROM policy09_revocations WHERE id=? AND revision=1", (expected["id"],)).fetchone():
            raise FleetError("fleet_native_owner_policy_revoked", 403)
    safe_template(expected["template"], {})

    class ModelLessPlan(ContextService):
        # Reuse only the existing pure deterministic plan writer. Its branch
        # with entry=None/all methods off/no sources touches only store+host.
        # No base service/model/inference/quality constructor is invoked.
        def __init__(self):
            self.store, self.host = store, host

    plan = ModelLessPlan().assemble(
        text,
        ["Execute only the approved bounded owner function and preserve usage/END facts."],
        expected,
        dict(methods=expected["context09"]["methods"], sources=[]),
        None,
        deterministic_route=True,
    )
    return {k: plan[k] for k in ("resource_profile", "policy_ref")} | dict(context_plan_digest=plan["digest"])
