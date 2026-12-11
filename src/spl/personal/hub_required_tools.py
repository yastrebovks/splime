"""Review signed ordinary Objects as unapproved local Function drafts.

The public source identity and the destination's private execution approval are
different authorities. Adopting external source never rewrites its public pin.
"""

import ast
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
from http.client import HTTPException
from urllib.parse import quote

from spl.daemon.metadata import extract_metadata, load_object_ir
from spl.daemon_client import ClientError
from spl.embedded import MAX_BUNDLE_BYTES, _atomic_write, _read_bounded_regular, verify_public_bundle
from spl.recipe_contract import origin
from .hub_recipes import _NoRedirect, fail, remote_json
from .validation import digest, new_id, validate


def source_facts(members, dependency):
    """Read only the known portable wrapper and signed public source facts."""
    from spl.portable_function_source import (
        SOURCE_SCHEMA,
        checked_source_metadata,
        read_portable_wrapper,
        validated_snapshot,
    )

    try:
        descriptor = json.loads(members["object.json"])
        metadata = descriptor["metadata"]
        facts = checked_source_metadata(metadata)
        entry = descriptor["entrypoint"]
        text = members["object.yaml"].decode("utf-8")
        actual = extract_metadata(text, entry, runtime_config=descriptor.get("runtime_config"))
        if actual["distributions"] != descriptor["distributions"]:
            raise ValueError
        source, dependencies = read_portable_wrapper(text, entry)
        if facts["digest"] != dependency["source_digest"] or any(
            facts[key] != dependency[key] for key in ("input_schema", "output_schema")
        ):
            raise ValueError
        if facts.get("schema") == SOURCE_SCHEMA:
            base = validated_snapshot(facts, source, entry, dependencies)
        else:
            base = {"source": source, "dependencies": dependencies, "entrypoint": entry}
            variants = [{}, {"side_effects": True}, {"side_effects": False}]
            matched = [extra for extra in variants if digest({**base, **extra}) == facts["digest"]]
            if len(matched) != 1:
                raise ValueError
            base.update(matched[0])
        return {
            **base,
            "effective_side_effects": base.get("side_effects", True),
            "input_schema": deepcopy(facts["input_schema"]),
            "output_schema": deepcopy(facts["output_schema"]),
            "source_digest": facts["digest"],
            "filename": entry + ".py",
        }
    except (KeyError, TypeError, ValueError, SyntaxError, UnicodeError) as exc:
        fail(
            "recipe_tool_source_unsupported",
            "The signed bundle does not contain the exact supported portable Function source, dependencies and schemas. No local code was created.",
        )


def same_source(function, facts):
    return (
        all(
            function.get(k) == facts[k]
            for k in ("source", "dependencies", "entrypoint", "input_schema", "output_schema")
        )
        and function.get("side_effects", True) == facts["effective_side_effects"]
        and not function.get("model_access")
    )


class RequiredTools:
    def __init__(self, hub):
        self.hub = hub
        self.python = hub.service.local_python
        self.root = hub.store.home / "hub-bundles"

    def _dependency(self, distribution, ref):
        manifest = self.hub._verify(distribution)
        selected = next((d for d in manifest["dependencies"] if d["ref"] == ref), None)
        if selected is None:
            fail("recipe_tool_missing", "Choose a required Function from this exact signed recipe.")
        return deepcopy(selected)

    def _snapshot(self, envelope, bundle, dependency):
        target = origin(dependency["registry_origin"])
        if (
            not isinstance(envelope, dict)
            or envelope.get("release_id") != dependency["release_id"]
            or envelope.get("manifest_hash") != dependency["manifest_hash"]
        ):
            fail(
                "recipe_tool_changed",
                "The returned Function is a different immutable release. Your current inputs and drafts are kept.",
            )
        try:
            manifest = verify_public_bundle(
                envelope, bundle, registry_url=target, trusted_keys=self.hub._trusted(target)
            )
        except ClientError as exc:
            fail(
                "recipe_tool_integrity_invalid",
                "The required Function signature, bundle or dependency inventory could not be verified. Review this Hub signing trust and exact release.",
            )
        if manifest.get("kind") != "function" or manifest.get("callable") is not True:
            fail("recipe_tool_not_callable", "This required release is not a supported callable Function.")
        # verify_public_bundle has already checked every member, byte count,
        # safe name, compression method and the complete closed inventory.
        import io
        import zipfile

        with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
            members = {
                name: archive.read(name) for name in ("object.json", "object.yaml") if name in archive.namelist()
            }
        return source_facts(members, dependency), manifest

    def _view(self, saved):
        facts = saved["source"]
        functions = self.python.functions.list(all_versions=True)
        candidates = [
            {
                "id": f["id"],
                "name": f["name"],
                "version": f["version"],
                "state": f["state"],
                "function_id": f["function_id"],
            }
            for f in functions
            if f["state"] in {"draft", "approved"} and same_source(f, facts)
        ]
        names = {saved["name"], facts["entrypoint"]}
        families = {f["function_id"] for f in candidates}
        conflicts = [
            {"id": f["id"], "name": f["name"], "version": f["version"], "state": f["state"]}
            for f in functions
            if not same_source(f, facts) and (f["name"] in names or f["function_id"] in families)
        ]
        return {
            k: deepcopy(saved[k]) for k in ("id", "digest", "dependency", "name", "source", "signature", "license")
        } | {
            "exact_candidates": candidates,
            "conflicts": conflicts,
            "executed": False,
            "notice": "Reviewing and importing create no Task. Approval is a separate local decision; signatures prove origin and integrity, not safety.",
        }

    def _load(self, entity, expected):
        validate("personal_id", entity)
        saved = self.hub._read("hub-tool-review/" + entity)
        if not saved or saved["digest"] != expected:
            fail(
                "recipe_tool_review_changed",
                "Review this exact required Function again. Existing local drafts are preserved.",
                409,
            )
        self._dependency(saved["distribution"], saved["dependency"]["ref"])
        path = self.root / (saved["envelope"]["bundle_hash"] + ".zip")
        try:
            bundle = _read_bounded_regular(path, maximum=MAX_BUNDLE_BYTES, label="signed Function bundle")
        except (OSError, ValueError, ClientError):
            fail(
                "recipe_tool_bundle_unavailable",
                "The saved signed Function bundle is unavailable. Retrieve this exact release again; local drafts are preserved.",
                409,
            )
        facts, _ = self._snapshot(saved["envelope"], bundle, saved["dependency"])
        if facts != saved["source"]:
            fail("recipe_tool_review_changed", "The exact source review changed. Existing drafts are preserved.", 409)
        return saved

    def review(self, body):
        if type(body) is not dict or set(body) != {"operation_id", "distribution", "dependency_ref"}:
            fail("recipe_tool_request_invalid", "Choose a required Function in the signed recipe.")
        self.python._mutation()
        with self.hub.lock:
            dependency = self._dependency(body["distribution"], body["dependency_ref"])
            prior = self.hub._operation(body["operation_id"], body)
            if prior:
                saved = self._load(prior["result"]["id"], prior["result"]["digest"])
                return self._view(saved)
            target = origin(dependency["registry_origin"])
            release = quote(dependency["release_id"], safe="")
            from urllib.request import Request, ProxyHandler, build_opener

            request = Request(
                target + "/public/v1/releases/" + release + "/bundle",
                headers={"Accept": "application/vnd.splime.public-bundle+zip"},
            )
            try:
                envelope = remote_json("GET", target + "/public/v1/releases/" + release + "/manifest", limit=64 << 20)
                with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=15) as response:
                    bundle = response.read(MAX_BUNDLE_BYTES + 1)
            except (OSError, HTTPException, ValueError):
                fail(
                    "recipe_tool_unavailable",
                    "The exact required Function manifest or bundle could not be retrieved. Local drafts and recipe inputs are preserved.",
                    503,
                )
            if len(bundle) > MAX_BUNDLE_BYTES:
                fail(
                    "recipe_tool_bundle_too_large",
                    "The Function bundle exceeds the supported signed bundle budget. No code was imported.",
                )
            facts, manifest = self._snapshot(envelope, bundle, dependency)
            self.root.mkdir(exist_ok=True, mode=0o700)
            path = self.root / (envelope["bundle_hash"] + ".zip")
            if path.exists():
                cached = _read_bounded_regular(path, maximum=MAX_BUNDLE_BYTES, label="signed Function bundle")
                if hashlib.sha256(cached).hexdigest() != envelope["bundle_hash"]:
                    fail(
                        "recipe_tool_bundle_changed",
                        "The saved signed bundle changed. No local Function was modified.",
                        409,
                    )
            else:
                _atomic_write(path, bundle)
            saved = {
                "id": new_id(),
                "dependency": dependency,
                "distribution": deepcopy(body["distribution"]),
                "envelope": envelope,
                "name": manifest.get("identity", {}).get("name") or facts["entrypoint"],
                "source": facts,
                "signature": deepcopy(envelope["signature"]),
                "license": deepcopy(manifest.get("license") or manifest.get("licenses")),
            }
            saved["digest"] = digest(saved)
            with self.hub.store.transaction() as c:
                self.hub._write("hub-tool-review/" + saved["id"], saved, c)
                self.hub._receipt(
                    body["operation_id"],
                    body,
                    saved["id"],
                    {"id": saved["id"], "digest": saved["digest"]},
                    connection=c,
                )
            return self._view(saved)

    def _remember(self, function, saved):
        key = "hub-function-origin/" + function["function_id"] + "/" + digest(saved["dependency"])
        self.hub._write(
            key,
            {
                "review_id": saved["id"],
                "review_digest": saved["digest"],
                "dependency": saved["dependency"],
                "source": saved["source"],
            },
        )

    def import_tool(self, body):
        if (
            type(body) is not dict
            or set(body) - {"operation_id", "review_id", "review_digest", "choice", "function_id"}
            or not {"operation_id", "review_id", "review_digest", "choice"} <= set(body)
        ):
            fail("recipe_tool_request_invalid", "Choose an exact existing Function or create a separate draft.")
        self.python._mutation()
        with self.hub.lock:
            saved = self._load(body["review_id"], body["review_digest"])
            prior = self.hub._operation(body["operation_id"], body)
            if prior:
                return self.python.functions.get(prior["result"]["id"])
            if body["choice"] == "reuse_exact":
                function = self.python.functions.get(body.get("function_id"))
                if function["state"] not in {"draft", "approved"} or not same_source(function, saved["source"]):
                    fail(
                        "recipe_tool_changed",
                        "This Function differs from the exact signed dependency. Keep it and create a separate draft.",
                        409,
                    )
            elif body["choice"] == "create_separate":
                # An external draft is never silently labelled owner code.
                source = saved["source"]
                request = {k: deepcopy(source[k]) for k in ("source", "dependencies", "entrypoint", "filename")}
                if "side_effects" in source:
                    request["side_effects"] = source["side_effects"]
                function = self.python.save(
                    {**request, "operation_id": body["operation_id"], "name": saved["name"], "provenance": "external"}
                )
                if not same_source(function, source):
                    fail(
                        "recipe_tool_source_changed",
                        "Local parsing differs from the signed Function schema. The unapproved draft is preserved for review.",
                        409,
                    )
            else:
                fail("recipe_tool_choice_required", "Choose reuse of an exact version or a separate new draft.")
            self._remember(function, saved)
            self.hub._receipt(body["operation_id"], body, saved["id"], {"id": function["id"]})
            return function

    def binding_matches(self, function, dependency):
        saved = self.hub._read("hub-function-origin/" + function["function_id"] + "/" + digest(dependency))
        if not saved:
            return False
        review = self._load(saved["review_id"], saved["review_digest"])
        return same_source(function, review["source"]) and review["dependency"] == dependency

    def bind(self, body):
        if type(body) is not dict or set(body) != {"operation_id", "review_id", "review_digest", "function_id"}:
            fail("recipe_tool_request_invalid", "Choose the separately approved exact Function version.")
        self.python._mutation()
        with self.hub.lock:
            saved = self._load(body["review_id"], body["review_digest"])
            self.hub._operation(body["operation_id"], body)
            function = self.python.functions.get(body["function_id"])
            if not same_source(function, saved["source"]):
                fail(
                    "recipe_tool_changed",
                    "The selected Function source or dependencies changed. Your draft and existing bindings are kept.",
                    409,
                )
            if function["state"] != "approved":
                fail(
                    "recipe_approval_required",
                    "Approve this exact Function source and permissions before mapping it to the recipe.",
                    403,
                )
            self._remember(function, saved)
            result = {
                "dependency": saved["dependency"],
                "function_id": function["id"],
                "source_digest": function["source_digest"],
                "execution_digest": function["execution_digest"],
                "approved": True,
            }
            self.hub._receipt(body["operation_id"], body, saved["id"], result)
            return result
