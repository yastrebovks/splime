#!/usr/bin/env python3
"""B7: cached GGUF managed copy, identity, generation and safe deletion."""

from pathlib import Path
import hashlib
import json
import os
from support import Personal, main, operation, wait, APIError
from model_support import budget_cached_import


def check():
    from spl import SPLClient
    from spl.hardware import cache_directory

    with Personal() as app:
        catalog = app.request("/local-ai/catalog")
        digest = catalog["digest"]
        legacy = next(
            m
            for m in app.request("/python/model/catalog")
            if "Qwen2.5" in m["title"] and "0.5B" in m["title"] and "Q4_K_M" in m["title"]
        )
        original = cache_directory() / (legacy["sha256"] + ".gguf")
        assert original.is_file() and original.stat().st_size == legacy["bytes"], (
            "Approved cached Qwen2.5 is required; no download fallback."
        )
        before = original.stat()
        storage_budget = budget_cached_import(app, before.st_size)
        # Metadata-only adversarial paths: synthetic private directory, no secret read.
        hidden = app.root / ".synthetic-private"
        hidden.mkdir()
        (hidden / "model.gguf").write_bytes(b"x" * 64)
        alias = app.root / "alias"
        alias.symlink_to(hidden, target_is_directory=True)
        sensitive = app.root / "system.gguf"
        sensitive.symlink_to("/etc/passwd")
        for path in ["relative.gguf", str(app.root / "wrong.txt"), str(alias / "model.gguf"), str(sensitive)]:
            try:
                app.request("/local-ai/imports/preview", {"path": path})
            except APIError as exc:
                assert exc.status == 422 and exc.value["error"]["message"]
            else:
                raise AssertionError("Invalid import path accepted")
        assert app.request("/local-ai/imports") == []
        preview = app.request("/local-ai/imports/preview", {"path": str(original)})
        assert preview["metadata"]["architecture"] == "qwen2" and preview["metadata"]["context_tokens"] > 0
        lineage = [
            {
                "kind": "original",
                "name": "Qwen/Qwen2.5-0.5B-Instruct",
                "revision": None,
                "evidence_url": legacy["source"],
            },
            {
                "kind": "quantization",
                "name": "Q4_K_M",
                "revision": legacy["source"].split("/resolve/")[1].split("/")[0],
                "evidence_url": legacy["source"],
            },
        ]
        job = app.request(
            "/local-ai/imports",
            {
                "operation_id": operation(),
                "preview_id": preview["id"],
                "preview_digest": preview["digest"],
                "name": "My cached Qwen",
                "lineage": lineage,
                "license": legacy["license"],
                "consent": True,
                "placement": "host",
                "confirmations": ["host_not_isolated"],
            },
        )
        imported = wait(
            lambda: app.request("/local-ai/imports/" + job["id"]),
            lambda x: x["state"] in {"ready", "failed", "cancelled"},
            seconds=120,
        )
        assert imported["state"] == "ready", imported
        profile = imported["profile"]
        entity = profile["id"]
        assert profile["origin"] == "imported" and profile["signature_status"] == "Imported — not catalog-signed"
        assert profile["files"][0]["sha256"] == legacy["sha256"] and profile["bytes"] == legacy["bytes"]
        assert profile["lineage"] == lineage and profile["metadata"]["architecture"] == "qwen2"
        assert profile["source_identity"]["revision"] is None and profile["source_identity"]["kind"] == "local_file"
        assert profile["metadata"]["template_digest"] and profile["fit"]["terms"]["resident_bytes"] > profile["bytes"]
        # Managed copy must not alias the catalog file, even with identical SHA256.
        managed = Path(imported["managed_path"])
        assert managed != original and managed.stat().st_ino != before.st_ino
        client = SPLClient(personal_home=app.home)
        token = "import-canary-" + os.urandom(8).hex()
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["value"],
            "properties": {"value": {"type": "string", "enum": [token]}},
        }
        result = client.models.generate(
            "Return the constrained object.", profile=entity, schema=schema, thinking="off", max_tokens=256
        )
        assert result == {"value": token}, result
        observed = app.request("/local-ai/imports/" + job["id"])["profile"]["selected_runtime"]
        assert observed["observed_at"] and observed["observed_template_sha256"]
        assert "qualification required" in observed["runtime_self_test"]
        app.stop()
        app.start()
        restored = app.request("/local-ai/imports/" + job["id"])
        assert restored["profile"]["lineage"] == lineage and restored["profile"]["selected_runtime"] == observed
        token2 = "restart-import-" + os.urandom(8).hex()
        schema["properties"]["value"]["enum"] = [token2]
        result2 = SPLClient(personal_home=app.home).models.generate(
            "Return the constrained object.", profile=entity, schema=schema, thinking="off", max_tokens=256
        )
        assert result2 == {"value": token2}
        app.request("/local-ai/runtime/unload", {})
        deleted = app.request(
            "/local-ai/imports/" + job["id"],
            {"operation_id": operation(), "delete_managed_files": True, "consent": True},
            method="DELETE",
        )
        assert deleted["state"] == "deleted" and not managed.exists(), deleted
        after = original.stat()
        assert (after.st_ino, after.st_size, after.st_mtime_ns) == (before.st_ino, before.st_size, before.st_mtime_ns)
        # This hash is the explicit golden's catalog-retention proof, not a repository audit.
        with original.open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == legacy["sha256"]
        assert app.request("/local-ai/catalog")["digest"] == digest
        out = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
        out.mkdir(parents=True, exist_ok=True)
        (out / "gp40-import.json").write_text(
            json.dumps(
                {
                    "preview": preview,
                    "import": imported,
                    "result": result,
                    "deleted": deleted,
                    "restart_result": result2,
                    "runtime_observed": observed,
                    "catalog_file_preserved": True,
                    "catalog_digest_unchanged": True,
                    "storage_budget": storage_budget,
                    "fixture_source": "Already verified local cache; this scenario needs no external download",
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main(40, check)
