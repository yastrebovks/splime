"""Pure producer/consumer composition for a local Docker imported config ID.

No registry reference fabrication, daemon discovery, promotion or qualification.
Caller still needs a separately qualified runtime/solution input volume/grant.
"""

import copy
from .sandbox_adapter12 import checked_profile, BackendError
from .validation import digest

ENTRYPOINT = ["python3", "-I", "-B", "-m", "spl.personal.qualification_guest12"]


def bind_local_image(profile, output):
    image = output.get("image_identity")
    if (
        type(image) is not dict
        or image.get("kind") != "local_image_id"
        or image.get("image_id") != output.get("image_digest")
        or image.get("config_digest") != digest(image.get("config"))
        or image.get("preparation_digest") != output.get("plan_digest")
        or image.get("preparation_generation") != output.get("generation")
        or image.get("daemon_id") != output.get("daemon", {}).get("id")
    ):
        raise BackendError("preparation_image_handoff_changed")
    p = copy.deepcopy(profile)
    p.update(
        image=image["image_id"],
        daemon_id=image["daemon_id"],
        preparation_digest=image["preparation_digest"],
        image_environment=image["config"].get("Env") or [],
        image_labels=image["config"].get("Labels") or {},
    )
    p["local_image"] = dict(
        kind="local_image_id",
        image_id=p["image"],
        daemon_id=p["daemon_id"],
        generation=p["generation"],
        preparation_generation=image["preparation_generation"],
        preparation_digest=p["preparation_digest"],
        rootfs_manifest_sha256=output["rootfs_manifest_sha256"],
        config_digest=image["config_digest"],
    )
    return checked_profile(p)
