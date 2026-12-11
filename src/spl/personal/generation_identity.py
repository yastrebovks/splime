"""Frozen native provenance. Historical reads never consult the live catalog."""

from copy import deepcopy


def unknown(reason="This historical record did not capture model identity."):
    return {"schema_version": 1, "status": "unknown", "reason": reason}


def resolved(profile):
    """Only execution identity, excluding mutable labels and readiness state."""
    return {
        "profile_id": profile["id"],
        "profile_revision": profile.get("revision"),
        "origin": profile.get("origin", "catalog"),
        "technical_facts": {k: deepcopy(profile.get(k)) for k in ("quantization", "family", "architecture")},
        "runtime_id": profile.get("engine", {}).get("id"),
        "source_identity": deepcopy(profile.get("source_identity")),
        "artifacts": [
            {k: deepcopy(f[k]) for k in ("name", "sha256", "bytes", "format") if k in f}
            for f in profile.get("files", [])
        ],
        "template_sha256": profile.get("template_sha256"),
        "projector_sha256": profile.get("projector_sha256"),
    }


def loaded(profile, runtime, *, backend, placement):
    kind = (
        "local_build_fingerprint"
        if runtime.get("built")
        else "artifact_set"
        if runtime.get("artifacts")
        else "release_archive"
    )
    return {
        "schema_version": 1,
        "status": "recorded",
        "source": "native load snapshot",
        "profile_title": profile.get("title"),
        **resolved(profile),
        "engine": {
            "id": profile.get("engine", {}).get("id", "llama.cpp"),
            "release": runtime.get("release"),
            "runtime_sha256": runtime.get("sha256"),
            "identity_kind": kind,
            "archive_sha256": runtime.get("sha256") if kind == "release_archive" else None,
            "artifacts": [
                {k: deepcopy(f[k]) for k in ("name", "sha256", "bytes") if k in f} for f in runtime.get("artifacts", [])
            ],
            "source_commit": runtime.get("source_commit"),
            "source_tree": runtime.get("source_tree") or runtime.get("source_tree_sha1"),
            "backend": backend,
            "variant": runtime.get("cuda_version"),
            "placement": placement,
        },
    }


def matches(identity, profile_identity):
    return identity is not None and all(identity.get(k) == v for k, v in profile_identity.items())


def metadata(generation):
    """Public metadata only; no prompts, responses, diagnostics or credentials."""
    return {
        **{
            k: deepcopy(generation.get(k))
            for k in (
                "id",
                "profile_id",
                "kind",
                "state",
                "created_at",
                "native_dispatch_started",
                "request_end_confirmed",
                "usage_confirmed",
                "input_tokens",
                "output_tokens",
                "requested_configuration",
                "effective_configuration",
                "resolved_model_identity",
            )
        },
        "object": "splime.generation.metadata",
        "model_identity": deepcopy(generation.get("model_identity") or unknown()),
    }
