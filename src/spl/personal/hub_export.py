"""Owner-selected saved definitions to a portable publication review, never a grant."""

from copy import deepcopy
import hashlib
import json
import ast
import re
import sys
from uuid import uuid4
from spl.recipe_contract import AGENT, WORKFLOW, IMPORT_CAPABILITY, checked_manifest, sha
from .studio_presets import field_schema
from .hub_recipes import fail
from spl.portable_function_source import public_snapshot, source_digest, SOURCE_SCHEMA

EXCLUDED = [
    "Local model/Function/Agent IDs and paths",
    "Credentials, grants and connection bindings",
    "Remembered inputs, files, run results and Chat history",
    "Schedules and approvals",
    "Model weights",
    "Quality evidence and datasets (not included)",
]


class RecipeExporter:
    def __init__(self, hub):
        self.hub = hub
        self.service = hub.service

    def _public_source(self, function):
        try:
            snapshot = public_snapshot(function)
        except ValueError as exc:
            fail("recipe_export_dependency_unportable", str(exc))
        if source_digest(snapshot) == function["source_digest"] or not self.service:
            return snapshot
        # A signed import can preserve the legacy implicit-effects preimage.
        # Adoption creates a private local approval digest, never a new public
        # origin. Reuse only frozen exact source facts already stored locally.
        from .database import decode

        keys = ["hub-export-dependency/" + function["id"]]
        with self.service.store._lock:
            rows = self.service.store._conn.execute(
                "SELECT body FROM experience WHERE id LIKE ?",
                ("hub-function-origin/" + function.get("function_id", "") + "/%",),
            ).fetchall()
        records = [self.hub._read(key) for key in keys] + [decode(row[0]) for row in rows]
        for record in records:
            if not record:
                continue
            facts = record.get("public_source", record.get("source"))
            if not isinstance(facts, dict):
                continue
            candidate = {key: deepcopy(facts[key]) for key in ("source", "dependencies", "entrypoint")}
            if "side_effects" in facts:
                candidate["side_effects"] = facts["side_effects"]
            if (
                all(candidate[key] == function[key] for key in ("source", "dependencies", "entrypoint"))
                and candidate.get("side_effects", True) == function.get("side_effects", True)
                and source_digest(candidate) == record["dependency"]["source_digest"]
            ):
                return candidate
        return snapshot

    def _public_digest(self, function):
        return source_digest(self._public_source(function))

    def _candidates(self, function):
        candidates = []
        public_digest = self._public_digest(function)
        saved = self.hub._read("hub-export-dependency/" + function["id"])
        if (
            saved
            and saved["dependency"]["source_digest"] == public_digest
            and saved["key_id"] in self.hub._trusted(saved["origin"]).get(saved["origin"], {})
        ):
            candidates.append(saved["dependency"])
        with self.service.store.transaction() as c:
            rows = c.execute("SELECT body FROM experience WHERE id LIKE 'hub-plan/%'").fetchall()
        from .database import decode

        for row in rows:
            p = decode(row[0])
            for dep in p["distribution"]["manifest"]["dependencies"]:
                if dep["source_digest"] == public_digest and dep["input_schema"] == function["input_schema"]:
                    value = {k: deepcopy(v) for k, v in dep.items() if k != "ref"}
                    if value not in candidates:
                        candidates.append(value)
        return candidates

    def _source(self, source):
        if type(source) is not dict or set(source) - {"kind", "id", "version"} or not {"kind", "id"} <= set(source):
            fail("recipe_export_invalid", "Choose an exact saved Agent or Workflow.")
        if "version" in source and (type(source["version"]) is not int or source["version"] < 1):
            fail("recipe_export_version_invalid", "Choose an exact positive saved configuration version.")
        if source["kind"] == "agent":
            agent = self.service.agents.get(source["id"])
            if "version" in source and source["version"] != agent["version"]:
                fail("recipe_export_version_changed", "This exact Agent ID belongs to a different immutable version.")
            return agent
        if source["kind"] == "workflow":
            card = self.service.studio.get(source["id"], source.get("version"))
            if card["config"]["kind"] != "workflow":
                fail("recipe_export_unsupported", "Choose a saved Workflow or Agent.")
            return card
        fail("recipe_export_unsupported", "Choose a saved Workflow or Agent.")

    def describe(self, source):
        selected = self._source(source)
        return {
            "source": {
                "kind": source["kind"],
                "id": selected["id"],
                "version": selected["version"] if source["kind"] == "agent" else selected["selected_version"],
            },
            "name": selected["name"],
            "description": selected.get("description", ""),
            "state": selected.get("state", "saved"),
        }

    def _collect(self, source):
        selected = self._source(source)
        agents = {}
        functions = {}

        def agent(entity):
            a = self.service.agents.get(entity)
            if a["id"] in agents:
                return
            agents[a["id"]] = a
            for tool in a["definition"]["tools"]:
                if tool.get("engine") != "native":
                    fail(
                        "recipe_export_dependency_unportable",
                        "Worker and connection tools contain private bindings. Publish a portable Function and select it in an ordinary new Agent version.",
                    )
                f = self.service.agents._function(tool["function_ref"])
                functions[f["id"]] = f
            for delegate in a["definition"]["delegates"]:
                agent(self.service.agents._agent_ref(delegate["agent_ref"])["id"])

        if source["kind"] == "agent":
            agent(selected["id"])
        else:
            for step in selected["config"]["steps"]:
                if step["kind"] == "agent":
                    agent(step["entity"])
                elif step["kind"] == "function":
                    f = self.service.local_python.functions.get(step["entity"])
                    functions[f["id"]] = f
                else:
                    fail(
                        "recipe_export_dependency_unportable",
                        "This portable recipe contract supports Function and Agent steps. Keep the saved scenario; native/text steps need a supported portable executor before publication.",
                    )
        return selected, agents, functions

    def sources(self):
        result = []
        for a in self.service.agents.list(all_versions=True):
            result.append(
                {"kind": "agent", "id": a["id"], "name": a["name"], "version": a["version"], "state": a["state"]}
            )
        page = 0
        while True:
            cards = self.service.studio.list(scope="my", offset=page, limit=100)
            result.extend(
                {
                    "kind": "workflow",
                    "id": c["id"],
                    "name": c["name"],
                    "version": c["selected_version"],
                    "state": "saved",
                }
                for c in cards["items"]
                if c["config"]["kind"] == "workflow"
            )
            if not cards["has_more"]:
                break
            page += len(cards["items"])
        return {"schema": "spl.personal_recipe_export_sources.v1", "items": result, "quality_evidence_default": False}

    def lookup_dependency(self, body):
        """Resolve an existing public Function; no key from a response is trusted."""
        if type(body) is not dict or set(body) != {"function_id", "origin", "release_id"}:
            fail("recipe_export_dependency_invalid", "Choose the exact saved Function and public release reference.")
        from .hub_recipes import remote_json
        from spl.recipe_contract import origin
        from urllib.parse import quote
        from urllib.error import HTTPError
        from http.client import HTTPException
        import base64
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from cryptography.exceptions import InvalidSignature

        target = origin(body["origin"])
        f = self.service.local_python.functions.get(body["function_id"])
        if not isinstance(body["release_id"], str) or not 1 <= len(body["release_id"]) <= 256:
            fail("recipe_export_dependency_invalid", "Choose an exact public release ID.")
        try:
            envelope = remote_json(
                "GET",
                target + "/public/v1/releases/" + quote(body["release_id"], safe="") + "/manifest",
                limit=64 << 20,
            )
        except (OSError, HTTPException, ValueError):
            fail("recipe_export_dependency_unavailable", "The exact signed Function release could not be read.", 503)
        if (
            not isinstance(envelope, dict)
            or envelope.get("schema") != "spl.public_manifest_envelope.v1"
            or envelope.get("release_id") != body["release_id"]
            or not isinstance(envelope.get("manifest"), dict)
        ):
            fail("recipe_export_dependency_invalid", "The Hub did not return this exact Function release.")
        manifest = envelope["manifest"]
        signature = envelope.get("signature", {})
        key = self.hub._trusted(target).get(target, {}).get(signature.get("key_id"))
        if (
            manifest.get("schema") not in {"spl.public_object_manifest.v1", "spl.public_object_manifest.v2"}
            or manifest.get("kind") != "function"
            or manifest.get("callable") is not True
        ):
            fail("recipe_export_dependency_invalid", "Choose a supported callable Function release.")
        if key is None:
            fail(
                "recipe_trust_required",
                "Review this Hub origin and signing fingerprint using an independent source before exporting its dependency.",
            )
        if sha(manifest) != envelope.get("manifest_hash") or manifest.get("bundle_hash") != envelope.get("bundle_hash"):
            fail("recipe_export_dependency_invalid", "The public Function manifest identity changed.")
        try:
            raw = base64.b64decode(key, validate=True) if isinstance(key, str) else key
            if (
                signature.get("algorithm") != "ed25519"
                or signature.get("key_id") != "ed25519-sha256:" + hashlib.sha256(raw).hexdigest()
            ):
                raise ValueError
            Ed25519PublicKey.from_public_bytes(raw).verify(
                base64.b64decode(signature["value"], validate=True),
                (envelope["manifest_hash"] + ":" + envelope["bundle_hash"]).encode(),
            )
        except (ValueError, KeyError, TypeError, InvalidSignature):
            fail("recipe_export_dependency_invalid", "The public Function signature could not be verified.")
        if f.get("output_schema") is None:
            fail(
                "recipe_export_dependency_changed",
                "Declare a supported output type in a new Function version before exporting it.",
            )
        dependency = {
            "kind": "function",
            "registry_origin": target,
            "release_id": body["release_id"],
            "manifest_hash": envelope["manifest_hash"],
            "source_digest": self._public_digest(f),
            "input_schema": f["input_schema"],
            "output_schema": f["output_schema"],
        }
        public_source = None
        if (
            manifest.get("version_id") != f["function_ref"]["version_id"]
            and manifest.get("provenance", {}).get("source_version_id") != f["function_ref"]["version_id"]
        ):
            # A separately published Object has independent Server IDs. Only
            # its exact independently trusted signed bundle can prove reuse.
            from urllib.request import Request, ProxyHandler, build_opener
            from .hub_recipes import _NoRedirect
            from .hub_required_tools import source_facts, same_source
            from .local_python.service import PythonFailure
            from spl.embedded import MAX_BUNDLE_BYTES, verify_public_bundle
            from spl.daemon_client import ClientError
            import io
            import zipfile

            try:
                request = Request(
                    target + "/public/v1/releases/" + quote(body["release_id"], safe="") + "/bundle",
                    headers={"Accept": "application/vnd.splime.public-bundle+zip"},
                )
                with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=15) as response:
                    bundle = response.read(MAX_BUNDLE_BYTES + 1)
                if len(bundle) > MAX_BUNDLE_BYTES:
                    raise ValueError
                verify_public_bundle(envelope, bundle, registry_url=target, trusted_keys=self.hub._trusted(target))
                with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
                    members = {name: archive.read(name) for name in ("object.json", "object.yaml")}
                from spl.portable_function_source import checked_source_metadata

                stored = checked_source_metadata(json.loads(members["object.json"])["metadata"])
                dependency["source_digest"] = stored["digest"]
                facts = source_facts(members, dependency)
                if not same_source(f, facts):
                    raise ValueError
                public_source = {key: deepcopy(facts[key]) for key in ("source", "dependencies", "entrypoint")}
                if "side_effects" in facts:
                    public_source["side_effects"] = facts["side_effects"]
            except (OSError, HTTPException, ValueError, KeyError, ClientError, zipfile.BadZipFile, PythonFailure):
                fail(
                    "recipe_export_dependency_changed",
                    "This exact signed public Function source, requirements, effects or schemas differ from the saved version. Your saved Function and drafts are kept.",
                )
        self.hub._write(
            "hub-export-dependency/" + f["id"],
            {
                "dependency": dependency,
                "origin": target,
                "key_id": signature["key_id"],
                **({"public_source": public_source} if public_source is not None else {}),
            },
        )
        return {
            "dependency": dependency,
            "signature_verified": True,
            "source_version_matched": True,
            "notice": "Public release identity verified. Full closure, licenses and permissions still require publication preflight and destination review.",
        }

    def portable_function(self, function, ref, license):
        """Serialize reviewed source as an ordinary portable Core Function.

        Its module is executed only by the ordinary published Function runtime,
        never while preparing/reviewing the file. The nested module preserves
        future imports and exactly the original source/entrypoint semantics.
        """
        from spl.core.entities.function import DFunction
        from spl.core.entities.node import InputPort, OutputPort
        from spl.core.entities.distribution import DDistribution
        from spl.daemon.canonical import canonical_object_definition, canonicalize
        from spl.daemon.metadata import extract_metadata
        from packaging.requirements import Requirement
        import yaml

        snapshot = self._public_source(function)
        public_digest = source_digest(snapshot)
        if function.get("output_schema") is None:
            fail(
                "recipe_export_dependency_unportable",
                "Declare a supported return type in a new Function version before preparing a public dependency.",
            )
        parsed = ast.parse(function["source"])
        entry = next(n for n in parsed.body if isinstance(n, ast.FunctionDef) and n.name == function["entrypoint"])
        arguments = {a.arg: a for a in entry.args.args + entry.args.kwonlyargs}
        inputs = []
        for name in function["input_order"]:
            spec = function["input_schema"]["properties"][name]
            annotation = arguments[name].annotation
            inputs.append(
                InputPort(
                    name=name,
                    typ_=ast.unparse(annotation) if annotation is not None else "Any",
                    default=repr(spec.get("default")) if name not in function["input_schema"]["required"] else None,
                )
            )
        namespace = "_splime_public_module"
        while namespace in arguments:
            namespace += "_"
        body = (
            namespace
            + " = {'__name__': '__splime_public_function__'}\nexec("
            + repr(function["source"])
            + ", "
            + namespace
            + ")\nreturn "
            + namespace
            + "["
            + repr(function["entrypoint"])
            + "]("
            + ", ".join(name + "=" + name for name in function["input_order"])
            + ")\n"
        )
        output = ast.unparse(entry.returns) if entry.returns is not None else "Any"
        root = DFunction(
            name=function["entrypoint"], body=body, inputs=inputs, outputs=[OutputPort(name="default", typ_=output)]
        )
        distributions = []
        yaml_dependencies = []
        for raw in function["dependencies"]:
            requirement = Requirement(raw)
            specifiers = list(requirement.specifier)
            if (
                len(specifiers) != 1
                or specifiers[0].operator != "=="
                or "*" in specifiers[0].version
                or requirement.marker
                or requirement.extras
                or requirement.url
            ):
                fail(
                    "recipe_export_dependency_unportable",
                    "Pin exact portable package versions through the existing Function dependency review before publication: "
                    + requirement.name
                    + ".",
                )
            distributions.append(DDistribution(package=requirement.name, version=specifiers[0].version))
            yaml_dependencies.append(requirement.name + "==" + specifiers[0].version)
        text = yaml.dump_all([[root, *distributions]], allow_unicode=True, sort_keys=False)
        metadata = {
            "kind": "function",
            "entrypoint": function["entrypoint"],
            "inputs": [{"name": p.name, "type": p.typ_} for p in inputs],
            "outputs": [{"name": "default", "type": output}],
            "recipe_source": {
                "digest": public_digest,
                "input_schema": deepcopy(function["input_schema"]),
                "output_schema": deepcopy(function["output_schema"]),
            },
        }
        if public_digest != function["source_digest"] or function["dependencies"] != yaml_dependencies:
            metadata["recipe_source"].update(schema=SOURCE_SCHEMA, schema_version=2, snapshot=snapshot)
        runtime = {"mode": "venv"}
        version = str(sys.version_info.major) + "." + str(sys.version_info.minor)
        object_distributions = extract_metadata(text, function["entrypoint"], runtime_config=runtime)["distributions"]
        definition = canonical_object_definition(
            yaml_text=text,
            entrypoint=function["entrypoint"],
            env="portable",
            env_python_version=version,
            metadata=metadata,
            runtime_config=runtime,
        )
        return {
            "ref": ref,
            "name": function["name"],
            "description": "Reusable exact saved Function " + function["name"] + ".",
            "source": function["source"],
            "entrypoint": function["entrypoint"],
            "dependencies": deepcopy(function["dependencies"]),
            "side_effects": function.get("side_effects", True),
            "source_digest": public_digest,
            "input_schema": deepcopy(function["input_schema"]),
            "output_schema": deepcopy(function["output_schema"]),
            "license": license,
            "portable_object": {
                "yaml": text,
                "entrypoint": function["entrypoint"],
                "content_hash": hashlib.sha256(canonicalize(definition)).hexdigest(),
                "metadata": metadata,
                "runtime_config": runtime,
                "distributions": object_distributions,
                "env_python_version": version,
            },
        }

    def prepare(self, body):
        if (
            type(body) is not dict
            or set(body) - {"source", "identity", "metadata", "dependencies", "quality_evidence"}
            or "source" not in body
        ):
            fail("recipe_export_invalid", "Choose a saved source and review public metadata.")
        if body.get("quality_evidence"):
            fail(
                "recipe_export_evidence_review_required",
                "User datasets and quality evidence require a separately licensed, explicit publication review. None were included.",
            )
        selected, agents, functions = self._collect(body["source"])
        provided = body.get("dependencies", {})
        if type(provided) is not dict:
            fail("recipe_export_invalid", "Choose exact published Function dependencies.")
        required = []
        dependencies = []
        function_refs = {entity: "function_" + str(index + 1) for index, entity in enumerate(functions)}
        for index, (entity, f) in enumerate(functions.items()):
            if f.get("model_access"):
                fail(
                    "recipe_export_dependency_unportable",
                    "This Function has installation-local model access. Create a portable Function version with explicit public model bindings before publication; private profile grants were not exported.",
                )
            candidates = self._candidates(f)
            choice = provided.get(entity) or (candidates[0] if len(candidates) == 1 else None)
            public = {
                "id": entity,
                "name": f["name"],
                "version": f["version"],
                "function_ref": f["function_ref"],
                "source_digest": self._public_digest(f),
                "input_schema": f["input_schema"],
                "output_schema": f.get("output_schema"),
                "public_candidates": candidates,
                "source": f["source"],
            }
            if choice is None:
                required.append(public)
                continue
            if type(choice) is not dict or not {
                "registry_origin",
                "release_id",
                "manifest_hash",
                "source_digest",
                "input_schema",
                "output_schema",
            } <= set(choice):
                fail("recipe_export_dependency_invalid", "Choose a complete immutable published Function release.")
            normalized = {k: deepcopy(v) for k, v in choice.items() if k != "ref"}
            if normalized not in candidates:
                verified = self.lookup_dependency(
                    {"function_id": entity, "origin": choice["registry_origin"], "release_id": choice["release_id"]}
                )["dependency"]
                if any(choice[k] != verified[k] for k in verified):
                    fail(
                        "recipe_export_dependency_changed",
                        "The selected public Function identity differs from its verified release.",
                    )
            if choice["source_digest"] != self._public_digest(f) or choice["input_schema"] != f["input_schema"]:
                fail(
                    "recipe_export_dependency_changed",
                    "The published dependency does not match this exact saved Function source/schema.",
                )
            from spl.recipe_contract import compatible_types

            if f.get("output_schema") is None or not compatible_types(f["output_schema"], choice["output_schema"]):
                fail(
                    "recipe_export_dependency_changed",
                    "The Function output schema is unknown or differs from this public dependency.",
                )
            ref = "function_" + str(index + 1)
            function_refs[entity] = ref
            dependencies.append(
                {
                    k: deepcopy(choice[k])
                    for k in (
                        "registry_origin",
                        "release_id",
                        "manifest_hash",
                        "source_digest",
                        "input_schema",
                        "output_schema",
                    )
                }
                | {"ref": ref, "kind": "function"}
            )
        if required and not {"identity", "metadata"} <= set(body):
            return {
                "schema": "spl.personal_recipe_export.v1",
                "state": "needs_mapping",
                "required_dependencies": required,
                "excluded": EXCLUDED,
                "notice": "Choose public metadata and licenses to prepare a guided Function publication draft. Nothing was published or executed.",
            }
        identity = body.get("identity", {})
        meta = body.get("metadata", {})
        if not all(isinstance(identity.get(k), str) and identity[k] for k in ("owner", "library", "name")):
            fail("recipe_export_metadata_required", "Choose a public publisher handle, library and solution name.")
        if not all(
            isinstance(meta.get(k), str) and meta[k] for k in ("title", "summary", "recipe_license", "code_license")
        ):
            fail(
                "recipe_export_metadata_required", "Review the public title, summary and separate recipe/code licenses."
            )
        models = []
        runtimes = []
        settings = []
        licenses = []
        agent_defs = []
        agent_refs = {entity: "agent_" + str(i + 1) for i, entity in enumerate(agents)}
        for index, (entity, a) in enumerate(agents.items()):
            definition = a["definition"]
            profile = self.service.local_ai.profile(definition["model_profile"])
            runtime = self.service.local_ai.runtime_for(profile["id"]).snapshot["runtime"]
            model_ref = "model_" + str(index + 1)
            runtime_ref = "runtime_" + str(index + 1)
            settings_ref = "settings_" + str(index + 1)
            artifacts = []
            for file in profile.get("files", []):
                urls = file.get("sources", [])
                if not urls or not urls[0].startswith("https://"):
                    fail(
                        "recipe_export_model_unportable",
                        "This saved model lacks immutable public artifact sources. Configure explicit portable artifacts before publishing.",
                    )
                artifacts.append(
                    {
                        "role": file.get("role", "weights"),
                        "format": file.get("format", "gguf"),
                        "bytes": file["bytes"],
                        "sha256": file["sha256"],
                        "upstream_revision": profile["revision"],
                        "url": urls[0],
                    }
                )
            runtime_url = runtime.get("url") or runtime.get("source") or next(iter(runtime.get("sources", [])), None)
            if not isinstance(runtime_url, str) or not runtime_url.startswith("https://"):
                fail("recipe_export_runtime_unportable", "The exact runtime has no public immutable distribution URL.")
            models.append(
                {
                    "ref": model_ref,
                    "architecture": profile.get("family", profile.get("metadata", {}).get("architecture", "unknown")),
                    "modality": "text",
                    "quantization": profile["quantization"],
                    "artifacts": artifacts,
                    "runtime_ref": runtime_ref,
                    "capability_requirements": ["tools"] if definition["tools"] else [],
                }
            )
            import platform

            runtimes.append(
                {
                    "ref": runtime_ref,
                    "engine": profile.get("engine", {}).get("id", "llama.cpp"),
                    "release": runtime["release"],
                    "contract": "llama.cpp.server.v1",
                    "backend": runtime["backend"],
                    "artifacts": [
                        {
                            "os": runtime.get("os", platform.system()),
                            "arch": runtime.get("arch", platform.machine()),
                            "artifact": {
                                "role": "runtime",
                                "format": "archive",
                                "bytes": runtime["bytes"],
                                "sha256": runtime["sha256"],
                                "upstream_revision": runtime["release"],
                                "url": runtime_url,
                            },
                        }
                    ],
                }
            )
            ms = definition.get("model_settings", {})
            context = ms.get("context_tokens") or profile.get("context_tokens")
            if not context:
                fail(
                    "recipe_export_settings_unknown",
                    "Set an explicit context size in the ordinary saved Agent version before exporting.",
                )
            settings.append(
                {
                    "ref": settings_ref,
                    "thinking": definition.get("thinking", "off"),
                    "context_tokens": context,
                    "max_output_tokens": definition.get("max_output_tokens", ms.get("max_tokens", 2048)),
                    "sampling": {k: ms[k] for k in ("temperature", "top_p") if k in ms},
                    "kv_type": "f16",
                    "slots": 1,
                    "offload": {"cpu": "cpu", "gpu": "gpu", "auto": "hybrid"}.get(ms.get("run_on", "auto"), "hybrid"),
                }
            )
            model_license = profile.get("license", {})
            licenses.append(
                {
                    "ref": model_ref,
                    "license": model_license.get("name", "Unknown")
                    if isinstance(model_license, dict)
                    else str(model_license),
                    "url": profile.get("license_url") or profile.get("source") or artifacts[0]["url"],
                }
            )
            agent_defs.append(
                {
                    "ref": agent_refs[entity],
                    "name": a["name"],
                    "instructions": definition["instructions"],
                    "model_ref": model_ref,
                    "settings_ref": settings_ref,
                    "tools": [
                        {
                            "name": t["name"],
                            "dependency_ref": function_refs[self.service.agents._function(t["function_ref"])["id"]],
                            "approval": t["approval"],
                        }
                        for t in definition["tools"]
                    ],
                    "delegates": [
                        {
                            "name": d["name"],
                            "agent_ref": agent_refs[self.service.agents._agent_ref(d["agent_ref"])["id"]],
                        }
                        for d in definition["delegates"]
                    ],
                    "budgets": definition["budgets"],
                    "repair_attempts": definition["repair_attempts"],
                    **({"output_schema": definition["output_schema"]} if "output_schema" in definition else {}),
                }
            )
        # Equal approved settings share one portable ref. Different settings
        # stay distinct and are shown faithfully in the publication review.
        unique = []
        for setting in settings:
            previous = next(
                (
                    s
                    for s in unique
                    if {k: v for k, v in s.items() if k != "ref"} == {k: v for k, v in setting.items() if k != "ref"}
                ),
                None,
            )
            if previous:
                for a in agent_defs:
                    if a["settings_ref"] == setting["ref"]:
                        a["settings_ref"] = previous["ref"]
            else:
                unique.append(setting)
        settings = unique
        kind = body["source"]["kind"]
        steps = []
        edges = []
        if kind == "workflow":
            config = selected["config"]
            input_schema = {
                "type": "object",
                "properties": {
                    f["id"]: {k: v for k, v in field_schema(f).items() if k != "default"} for f in config["fields"]
                },
                "required": [f["id"] for f in config["fields"] if f.get("required")],
                "additionalProperties": False,
            }
            for index, step in enumerate(config["steps"]):
                steps.append(
                    {
                        "id": step["id"],
                        "kind": step["kind"],
                        "ref": function_refs[step["entity"]]
                        if step["kind"] == "function"
                        else agent_refs[step["entity"]],
                        "bindings": deepcopy(step.get("bindings", {})),
                        **({"prompt": step.get("prompt", "{{task}}")} if step["kind"] == "agent" else {}),
                    }
                )
                if index:
                    edges.append({"from": steps[index - 1]["id"], "to": step["id"]})
            last = steps[-1]
            last_schema = (
                functions[config["steps"][-1]["entity"]].get("output_schema") or {}
                if last["kind"] == "function"
                else {"type": "string"}
            )
            outputs = {
                "result": {"step": {"id": last["id"], "output": "result" if last["kind"] == "function" else "text"}}
            }
            output_schema = {
                "type": "object",
                "properties": {"result": last_schema},
                "required": ["result"],
                "additionalProperties": False,
            }
            budgets = {
                "steps": len(steps),
                "tokens": config["budgets"]["tokens"],
                "tool_calls": config["budgets"]["calls"],
                "seconds": config["budgets"]["seconds"],
                "depth": max([a["definition"]["budgets"]["depth"] for a in agents.values()] or [0]),
                "fanout": max([a["definition"]["budgets"]["fanout"] for a in agents.values()] or [0]),
            }
            entrypoint = last["id"]
        else:
            input_schema = {
                "type": "object",
                "properties": {"task": {"type": "string"}},
                "required": ["task"],
                "additionalProperties": False,
            }
            output_schema = {"type": "string"}
            outputs = {}
            budgets = selected["definition"]["budgets"]
            entrypoint = agent_refs[selected["id"]]
        if not settings:
            settings = [
                {
                    "ref": "stdlib",
                    "thinking": "off",
                    "context_tokens": 1,
                    "max_output_tokens": 1,
                    "sampling": {},
                    "kv_type": "f16",
                    "slots": 1,
                    "offload": "cpu",
                }
            ]
        required_bytes = sum(f["bytes"] for m in models for f in m["artifacts"])
        manifest = {
            "schema": AGENT if kind == "agent" else WORKFLOW,
            "identity": {
                "owner": identity["owner"],
                "library": identity["library"],
                "name": identity["name"],
                "release_id": str(uuid4()),
                "version_id": str(uuid4()),
                "version": identity.get("version", 1),
            },
            "title": meta["title"],
            "summary": meta["summary"],
            "required_capabilities": [IMPORT_CAPABILITY],
            "minimum_consumer_version": "0.6.3",
            "recipe": {
                "kind": kind,
                "entrypoint": entrypoint,
                "input_schema": input_schema,
                "output_schema": output_schema,
                "agents": agent_defs,
                "steps": steps,
                "edges": edges,
                "outputs": outputs,
                "concurrency": 1,
                "on_error": "stop",
            },
            "variants": [
                {
                    "id": "saved",
                    "title": "Exact saved configuration",
                    "model_refs": [m["ref"] for m in models],
                    "settings_ref": settings[0]["ref"],
                    "requirements_ref": "saved",
                }
            ],
            "models": models,
            "runtimes": runtimes,
            "settings": settings,
            "dependencies": dependencies,
            "permissions": [
                {
                    "id": "function_" + str(i + 1),
                    "kind": "tool",
                    "description": "Run the separately reviewed exact public Function " + f["name"] + ".",
                    "required": True,
                }
                for i, f in enumerate(functions.values())
            ],
            "budgets": budgets,
            "requirements": [
                {
                    "ref": "saved",
                    "capabilities": [],
                    "supported_targets": [],
                    "memory_model": {
                        "weights_bytes": required_bytes,
                        "kv_bytes_per_token": 0,
                        "workspace_bytes": 0,
                        "reserve_bytes": 0,
                        "uncertainty_bytes": 0,
                        "complete": False,
                        "source": "Public artifact bytes only; working memory geometry remains unknown, local admission is required."
                        if models
                        else "Model weights and KV are zero. Function workspace, process overhead and reserves are unknown; local resource admission runs before dispatch.",
                    },
                }
            ],
            "licenses": {"recipe": meta["recipe_license"], "code": meta["code_license"], "models": licenses},
            "provenance": {
                "publisher": identity["owner"],
                "source_release": (selected.get("hub_origin") or {}).get("release_id"),
                "source_revision": sha({"saved_definition": selected.get("definition", selected.get("config"))}),
                "traffic_class": "user",
            },
            "quality_evidence": [],
            "bundle": {"sha256": hashlib.sha256(b"").hexdigest(), "bytes": 0, "members": []},
        }

        # Never publish scoped files or credentials hidden in literal bindings.
        def unsafe(value):
            if isinstance(value, str):
                return value.startswith(("media:", "file:", "/Users/", "/home/", "Bearer "))
            if isinstance(value, list):
                return any(unsafe(v) for v in value)
            if isinstance(value, dict):
                return any(
                    k.lower() in {"api_key", "password", "secret", "grant", "authorization", "connection_id"}
                    or unsafe(v)
                    for k, v in value.items()
                )
            return False

        if unsafe([s["bindings"] for s in steps]):
            fail(
                "recipe_export_private_binding",
                "A fixed Workflow binding contains a local file or credential. Remove that binding in a separate saved version before publication.",
            )
        manifest["provenance"]["source_revision"] = sha(
            {
                "recipe": manifest["recipe"],
                "models": models,
                "settings": settings,
                "function_sources": [self._public_digest(f) for f in functions.values()],
            }
        )
        review = {
            "instructions": [{"name": a["name"], "instructions": a["instructions"]} for a in agent_defs],
            "functions": [
                {
                    "name": f["name"],
                    "source": f["source"],
                    "source_digest": self._public_digest(f),
                    "dependencies": f["dependencies"],
                    "model_access": deepcopy(f.get("model_access")),
                    "side_effects": f.get("side_effects", True),
                }
                for f in functions.values()
            ],
            "models": models,
            "permissions": manifest["permissions"],
            "licenses": manifest["licenses"],
            "excluded": EXCLUDED,
        }
        if required:
            from spl.recipe_contract import MANIFEST_SCHEMA
            from jsonschema import Draft202012Validator

            problem = next(Draft202012Validator(MANIFEST_SCHEMA).iter_errors(manifest), None)
            if problem:
                fail("recipe_export_invalid", "The portable draft is invalid: " + problem.message)
            return {
                "schema": "spl.personal_recipe_export.v1",
                "state": "needs_dependencies",
                "manifest_template": manifest,
                "required_functions": [
                    self.portable_function(functions[d["id"]], function_refs[d["id"]], meta["code_license"])
                    for d in required
                ],
                "review": review,
                "source_snapshot_digest": sha(
                    {
                        "public_recipe": manifest["recipe"],
                        "function_sources": [self._public_digest(f) for f in functions.values()],
                    }
                ),
                "published": False,
                "executed": False,
                "notice": "Review the public Function code and licenses in Console, prepare its private draft, then explicitly publish each approved Function and the final recipe. No reference was fabricated.",
            }
        checked_manifest(manifest)
        return {
            "schema": "spl.personal_recipe_export.v1",
            "state": "review",
            "manifest": manifest,
            "source_snapshot_digest": sha(
                {
                    "definition": selected.get("definition", selected.get("config")),
                    "version": selected.get("version", selected.get("selected_version")),
                }
            ),
            "review": {
                "instructions": [{"name": a["name"], "instructions": a["instructions"]} for a in agent_defs],
                "functions": [
                    {
                        "name": f["name"],
                        "source": f["source"],
                        "source_digest": self._public_digest(f),
                        "dependencies": f["dependencies"],
                        "model_access": deepcopy(f.get("model_access")),
                        "side_effects": f.get("side_effects", True),
                    }
                    for f in functions.values()
                ],
                "models": models,
                "permissions": manifest["permissions"],
                "licenses": manifest["licenses"],
                "excluded": EXCLUDED,
            },
            "published": False,
            "executed": False,
        }
