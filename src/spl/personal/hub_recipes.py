"""Durable portable recipe plans over native Agent and Studio controllers.

Import creates configuration only. Model setup, exact approval, qualification,
and ordinary admission remain separate authorities.
"""

from __future__ import annotations
from copy import deepcopy
from contextlib import nullcontext
import json
from http.client import HTTPException
import platform
from threading import RLock
import time
from uuid import UUID, uuid5
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from jsonschema import Draft202012Validator
from referencing import Registry
from spl.recipe_contract import (
    memory_geometry_complete,
    CAPABILITY,
    IMPORT_CAPABILITY,
    RecipeError,
    checked_manifest,
    origin,
    sha,
    verify_distribution,
)
from spl.official_registry import official_registry_trusted_keys
from .database import decode, encode
from .local_python.service import PythonFailure, operation_id
from .validation import new_id, digest


def fail(code, message, status=422):
    error = PythonFailure(code, status, message)
    if code in {"recipe_trust_required", "recipe_trust_revoked"}:
        error.details = {"action": "review_hub_trust", "label": "Review Hub trust"}
    raise error


def action_key(plan, action):
    # Native Studio operation IDs use Personal UUIDv7 syntax. Preserve the plan
    # timestamp and derive only random bits, so recovery needs no new key.
    value = (UUID(plan).int & (((1 << 48) - 1) << 80)) | (uuid5(UUID(plan), action).int & ((1 << 80) - 1))
    value = (value & ~(15 << 76) & ~(3 << 62)) | (7 << 76) | (2 << 62)
    return str(UUID(int=value))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HubJSONContractError(ValueError):
    """An HTTP success is not a recipe capability acknowledgement."""


def remote_json(method, url, *, limit, params=None, json_body=None, require_json=False):
    """Bounded stdlib transport, available in the normal SDK installation.

    The exact reviewed origin stays authoritative: no redirects or environment
    proxies are followed, and HTTPS retains the standard certificate checks.
    """
    if params:
        url += "?" + urlencode(params)
    headers = {"Accept": "application/json"}
    data = None
    if json_body is not None:
        data = json.dumps(json_body, separators=(",", ":"), allow_nan=False).encode()
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=headers, method=method)
    with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=5) as response:
        media_type = response.headers.get_content_type()
        if require_json and media_type != "application/json" and not media_type.endswith("+json"):
            raise HubJSONContractError("The recipe endpoint did not return JSON.")
        chunks = []
        size = 0
        while block := response.read(min(65536, limit - size + 1)):
            size += len(block)
            if size > limit:
                fail("hub_response_too_large", "Hub metadata exceeded the bounded distribution budget.")
            chunks.append(block)
        try:
            return json.loads(b"".join(chunks))
        except (ValueError, UnicodeError) as exc:
            if require_json:
                raise HubJSONContractError("The recipe endpoint returned invalid JSON.") from exc
            raise


def recipe_capabilities(target):
    """Negotiate before a recipe request, preserving independent Object access."""
    try:
        value = remote_json("GET", target + "/public/v2/recipes/capabilities", limit=16384, require_json=True)
    except HTTPError as exc:
        if exc.code not in (404, 405, 501):
            raise
        fail(
            "recipe_capability_unsupported",
            "This Hub does not provide recipe support. Existing public Functions and Adapters remain available.",
        )
    except HubJSONContractError:
        fail(
            "recipe_capability_unsupported",
            "This Hub returned a webpage or invalid JSON instead of recipe capabilities. Update its Server routing; existing public Functions and Adapters remain available.",
        )
    # Early v1 endpoints identified their contract by the versioned capability
    # alone. Keep those compatible; an explicit unknown schema is never v1.
    if (
        not isinstance(value, dict)
        or value.get("schema", "spl.public_recipe_capabilities.v1") != "spl.public_recipe_capabilities.v1"
        or not isinstance(value.get("capabilities"), list)
        or any(not isinstance(c, str) for c in value["capabilities"])
        or CAPABILITY not in value["capabilities"]
    ):
        fail(
            "recipe_capability_unsupported",
            "This Hub does not support this recipe contract version. Existing public Functions and Adapters remain available.",
        )
    return value


def fields(schema):
    result = []
    for key, spec in schema.get("properties", {}).items():
        typ = spec.get("type")
        # Controls are presentation only. Composite schemas keep their complete
        # contract in value_schema and use Studio's typed JSON input path.
        kind = (
            "boolean"
            if typ == "boolean"
            else "number"
            if isinstance(typ, str) and typ in {"number", "integer"}
            else "multiline"
        )
        result.append(
            {
                "id": key,
                "label": spec.get("title", key.replace("_", " ").capitalize()),
                "type": kind,
                "required": key in schema.get("required", []),
                "value_schema": deepcopy(spec),
                **({"default": spec["default"]} if "default" in spec else {}),
            }
        )
    return result


def peak_memory(manifest, variant, hardware):
    """Conservative live-resource peak; sequential weights are never summed.

    Concurrent upper bound uses at most concurrency live steps. It can overstate
    mutually ordered nodes, which is an explicitly reviewable estimate. Runtime
    reservations including work without END are added from the local authority.
    """
    req = next(r for r in manifest["requirements"] if r["ref"] == variant["requirements_ref"])
    setting = next(s for s in manifest["settings"] if s["ref"] == variant["settings_ref"])
    terms = req["memory_model"]
    base = sum(terms[k] for k in ("weights_bytes", "workspace_bytes", "reserve_bytes", "uncertainty_bytes"))
    kv = terms["kv_bytes_per_token"] * setting["context_tokens"] * setting["slots"]
    per_step = base + kv
    concurrency = manifest["recipe"]["concurrency"]
    peak = per_step * min(concurrency, max(1, len(manifest["recipe"]["steps"])))
    memory = (hardware or {}).get("memory", {})
    available = memory.get("available_bytes")
    total = memory.get("total_bytes")
    reserved = (hardware or {}).get("reserved_bytes", 0)
    owner_cap = (hardware or {}).get("owner_memory_cap_bytes")
    capacity = (
        min(n for n in (total, owner_cap) if n is not None) if any(n is not None for n in (total, owner_cap)) else None
    )
    complete = memory_geometry_complete(terms)
    status = (
        "unknown"
        if not complete or available is None
        else "soft_pressure"
        if peak + reserved > available
        else "estimated_fit"
    )
    # An estimate is not proof of a physical impossibility; keep trial/review available.
    return {
        "status": status,
        "required_bytes": peak if complete else None,
        "known_weights_bytes": terms["weights_bytes"],
        "geometry_complete": complete,
        "available_bytes": available,
        "physical_capacity_bytes": capacity,
        "existing_reservations_bytes": reserved,
        "unified_memory_counted_once": any(g.get("unified_memory") for g in (hardware or {}).get("gpus", [])),
        "terms": {**terms, "kv_bytes": kv, "concurrency": concurrency},
        "source": terms["source"],
        "estimated": True,
        "reason": "Peak simultaneously live resources; unified memory is one pool. Admission checks current RAM and each dedicated GPU again at dispatch."
        if complete
        else "Working-memory geometry is unknown. Artifact bytes are known; KV, workspace and reserves are not a measured zero. Local preparation and admission remain required.",
    }


def origin_for(service, kind, entity, configuration=None, connection=None):
    """Read preserved import ancestry without mutating a user's open draft."""
    with nullcontext(connection) if connection is not None else service.store.transaction() as c:
        if kind == "agent":
            row = c.execute(
                "SELECT p.body FROM experience p,json_each(p.body,'$.installed.agent_ids') j JOIN agent_versions original ON original.id=j.value JOIN agent_versions current ON current.agent_id=original.agent_id WHERE p.id LIKE 'hub-plan/%' AND current.id=? ORDER BY p.rowid DESC LIMIT 1",
                (entity,),
            ).fetchone()
        else:
            row = c.execute(
                "SELECT body FROM experience WHERE id LIKE 'hub-plan/%' AND json_extract(body,'$.installed.preset_id')=? ORDER BY rowid DESC LIMIT 1",
                (entity,),
            ).fetchone()
    if not row:
        return None
    p = decode(row[0])
    result = deepcopy(p["origin"])
    result["plan_id"] = p["id"]
    if kind == "agent":
        result["customized"] = result["customized"] or entity not in p["installed"]["agent_ids"].values()
    elif configuration is not None:
        result["customized"] = result["customized"] or configuration != p.get("installed_configuration")
    if result["customized"]:
        result["configuration"] = None
    return result


class HubRecipes:
    def __init__(self, service, *, trusted_keys=None, fixtures=None):
        self.service = service
        self.store = service.store
        self.lock = RLock()
        self.trusted_keys = trusted_keys
        from .hub_required_tools import RequiredTools

        self.required_tools = RequiredTools(self)
        self._fixtures = fixtures

    @property
    def fixtures(self):
        with self.lock:
            if self._fixtures is None:
                self._fixtures = self._local_fixtures()
            return self._fixtures

    def _local_fixtures(self):
        from importlib.resources import files
        import base64
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization

        saved = self._read("hub-fixture-signing")
        if saved is None:
            key = Ed25519PrivateKey.generate()
            raw = key.private_bytes(
                serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
            )
            saved = {"key": base64.b64encode(raw).decode()}
            self._write("hub-fixture-signing", saved)
        key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(saved["key"]))
        public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        import hashlib

        kid = "ed25519-sha256:" + hashlib.sha256(public).hexdigest()
        local_origin = "http://127.0.0.1"
        self.fixture_trust = {local_origin: {kid: base64.b64encode(public).decode()}}
        result = []
        for name in ("scoring-analyst", "scoring-report"):
            m = checked_manifest(
                json.loads(files("spl.personal").joinpath("recipe_fixtures", name + ".json").read_text())
            )
            mh = sha(m)
            bh = m["bundle"]["sha256"]
            e = {
                "schema": "spl.public_recipe_distribution.v1",
                "origin": local_origin,
                "release_id": m["identity"]["release_id"],
                "manifest": m,
                "manifest_hash": mh,
                "bundle_hash": bh,
                "signature": {
                    "algorithm": "ed25519",
                    "key_id": kid,
                    "value": base64.b64encode(key.sign((mh + ":" + bh).encode())).decode(),
                },
            }
            result.append(
                {
                    "id": name,
                    "title": m["title"],
                    "summary": m["summary"],
                    "kind": m["recipe"]["kind"],
                    "distribution": e,
                    "authority": "local curator fixture; not published",
                    "traffic_class": "curator_fixture",
                }
            )
        return result

    def _read(self, key, c=None):
        if c is None:
            with self.store.transaction() as conn:
                return self._read(key, conn)
        row = c.execute("SELECT body FROM experience WHERE id=?", (key,)).fetchone()
        return decode(row[0]) if row else None

    def _write(self, key, value, c=None):
        if c is None:
            with self.store.transaction() as conn:
                return self._write(key, value, conn)
        c.execute(
            "INSERT INTO experience VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body", (key, encode(value))
        )

    def _trusted(self, source):
        if self.trusted_keys is not None:
            return self.trusted_keys
        trust = official_registry_trusted_keys(source) or {}
        trust.update(deepcopy(getattr(self, "fixture_trust", {})))
        stored = self._read("hub-trust") or {}
        for hub, keys in stored.items():
            if hub != "https://splime.io":
                trust[hub] = keys
        return trust

    def _verify(self, distribution):
        if not isinstance(distribution, dict):
            fail("recipe_distribution_invalid", "Choose a supported signed recipe distribution.")
        try:
            return verify_distribution(distribution, self._trusted(distribution.get("origin")))
        except RecipeError as e:
            fail(e.code, str(e))

    def _event(self, p, stage, status, *, conn, marker):
        telemetry = getattr(self.service, "telemetry", None)
        if telemetry is None:
            return
        from uuid import UUID

        props = {"stage": stage, "status": status, "configuration": p["origin"].get("configuration")}
        try:
            UUID(p["origin"]["release_id"])
            props["release_id"] = p["origin"]["release_id"]
        except ValueError:
            pass
        if len(p["variant_id"]) <= 96:
            props["variant"] = p["variant_id"]
        telemetry.record(
            "hub_transition",
            p["id"],
            props,
            conn=conn,
            marker="hub/" + marker,
            source="demo"
            if p["distribution"]["manifest"]["provenance"]["traffic_class"] == "curator_fixture"
            else "personal",
        )

    def _operation(self, operation, body):
        operation_id(operation)
        prior = self._read("hub-operation/" + operation)
        if prior and prior["digest"] != digest(body):
            fail("idempotency_conflict", "This operation ID belongs to another recipe request.", 409)
        return prior

    def _receipt(self, operation, body, plan, result=None, connection=None):
        self._write(
            "hub-operation/" + operation, {"digest": digest(body), "plan_id": plan, "result": result}, connection
        )

    def _hardware(self):
        # Existing cached, timestamped measurement, never an idle monitor.
        return self.service.local_ai.hardware_view()

    def _catalog_cache(self, target, query, value=None):
        key = "hub-catalog/" + sha({"origin": target, "query": query})
        if value is None:
            return self._read(key)
        public = {
            k: deepcopy(value.get(k))
            for k in (
                "items",
                "legacy_items",
                "source",
                "offset",
                "limit",
                "has_more",
                "next_offset",
                "next_cursor",
                "sort",
                "sort_basis",
                "index_schema",
                "filters",
                "legacy_next_cursor",
                "legacy_has_more",
            )
        }
        public["cached_at"] = time.time()
        with self.store.transaction() as c:
            self._write(key, public, c)
            # Cache budget applies only to disposable public discovery metadata.
            # Installed recipes, drafts, source, runs and history are untouched.
            size = c.execute(
                "SELECT coalesce(sum(length(body)),0) FROM experience WHERE id LIKE 'hub-catalog/%'"
            ).fetchone()[0]
            while size > 8 << 20:
                row = c.execute(
                    "SELECT id,length(body) FROM experience WHERE id LIKE 'hub-catalog/%' AND id!=? ORDER BY json_extract(body,'$.cached_at') LIMIT 1",
                    (key,),
                ).fetchone()
                if not row:
                    break
                c.execute("DELETE FROM experience WHERE id=?", (row[0],))
                size -= row[1]
        return public

    def catalog(self, source=None, query="", **filters):
        if not isinstance(query, str) or len(query) > 256:
            fail("hub_query_invalid", "Search Hub with a task description up to 256 characters.")
        permitted = {
            "kind",
            "limit",
            "offset",
            "cursor",
            "category",
            "input_type",
            "output_type",
            "backend",
            "license",
            "commercial",
            "measurements",
            "sort",
            "legacy_cursor",
            "author",
        }
        if set(filters) - permitted:
            fail("hub_query_invalid", "Choose supported public catalog filters.")
        filters = {k: v for k, v in filters.items() if v is not None and v != ""}
        for key, default in (("limit", 24), ("offset", 0)):
            try:
                filters[key] = int(filters.get(key, default))
            except (ValueError, TypeError):
                fail("hub_query_invalid", "Choose a valid catalog page.")
        if not 1 <= filters["limit"] <= 100 or filters["offset"] < 0:
            fail("hub_query_invalid", "Choose a valid catalog page.")
        if any(not isinstance(v, (str, int)) or len(str(v)) > 4096 for v in filters.values()):
            fail("hub_query_invalid", "Catalog filters must be bounded public values.")
        cache_query = {"query": query, **filters}

        with self.store.transaction() as c:
            rows = c.execute(
                "SELECT body FROM experience WHERE id LIKE 'hub-plan/%' ORDER BY rowid DESC LIMIT 100"
            ).fetchall()
        items = [self.get(decode(row[0])["id"]) for row in rows]
        from spl.runtime_environment import PUBLIC_PROVIDED_FRAMEWORK_CONTRACT

        result = {
            "schema": "spl.personal_hub.v1",
            "capabilities": [IMPORT_CAPABILITY, PUBLIC_PROVIDED_FRAMEWORK_CONTRACT, "spl.personal_required_tools.v1"],
            "fixtures": [f for f in self.fixtures if query.casefold() in (f["title"] + " " + f["summary"]).casefold()],
            "installations": items,
            "models": [
                {
                    "id": p["id"],
                    "title": p["title"],
                    "revision": p["revision"],
                    "artifacts": [f.get("sha256") for f in p.get("files", [])],
                }
                for p in self.service.local_ai.all_profiles()
            ],
            "functions": [
                {k: f[k] for k in ("id", "name", "source_digest", "state", "input_schema")}
                for f in self.service.local_python.functions.list()
            ],
            "source": {"origin": source or "https://splime.io", "capability": CAPABILITY, "status": "not_requested"},
            "items": [],
            "legacy_items": [],
            "offset": filters["offset"],
            "limit": filters["limit"],
            "has_more": False,
            "next_offset": None,
            "next_cursor": None,
        }
        hardware = self._hardware()
        result["hardware"] = {k: deepcopy(hardware.get(k)) for k in ("os", "arch", "memory", "gpus", "sampled_at")}
        for f in result["fixtures"]:
            m = f["distribution"]["manifest"]
            v = m["variants"][0]
            targets = next(r for r in m["requirements"] if r["ref"] == v["requirements_ref"])["supported_targets"]
            supported = not targets or any(
                t["os"] == hardware.get("os") and t["arch"] == hardware.get("arch") for t in targets
            )
            f["fit"] = {
                "runtime_support": {
                    "status": "supported" if supported else "unsupported",
                    "reason": "Publisher-declared target. Exact runtime still needs local qualification.",
                },
                "estimated_memory": peak_memory(m, v, hardware),
                "observed_performance": {"status": "unknown", "reason": "No comparable local measurement."},
            }
        if source:
            target = origin(source)
            try:
                legacy = remote_json(
                    "GET",
                    target + "/public/v1/catalog/search",
                    limit=1 << 20,
                    params={
                        "query": query,
                        "limit": 24,
                        **({"cursor": filters["legacy_cursor"]} if filters.get("legacy_cursor") else {}),
                    },
                )
                for entry in legacy.get("items", []):
                    identity = entry.get("identity", {})
                    path = entry.get("page_url", "")
                    if (
                        not isinstance(path, str)
                        or not path.startswith("/@")
                        or path.startswith("//")
                        or any(c in path for c in ("#", "?", "\\"))
                        or len(path.split("/")) != 4
                    ):
                        continue
                    kind = "adapter" if identity.get("entry_type") == "library_adapter" else "function"
                    result["legacy_items"].append(
                        {
                            "id": entry.get("subject", {}).get("id") or identity.get("uri"),
                            "kind": kind,
                            "title": identity.get("name", "Public component"),
                            "summary": entry.get("description", ""),
                            "canonical_url": target + path,
                            "identity": identity,
                            "runtime": entry.get("runtime"),
                            "active_release": entry.get("active_release"),
                            "fit": {
                                "runtime_support": {
                                    "status": "unknown",
                                    "reason": "Review this existing Function or Adapter through its unchanged public page.",
                                },
                                "estimated_memory": {"status": "unknown"},
                                "observed_performance": {"status": "unknown"},
                            },
                        }
                    )
                result["source"]["legacy_status"] = "available"
                result["legacy_next_cursor"] = legacy.get("next_cursor")
                result["legacy_has_more"] = bool(legacy.get("next_cursor"))
                try:
                    recipe_capabilities(target)
                except PythonFailure as error:
                    if error.code != "recipe_capability_unsupported":
                        raise
                    result["source"].update(status="unsupported", reason=error.public_message)
                    self._catalog_cache(target, cache_query, result)
                    return result
                document = remote_json(
                    "GET",
                    target + "/public/v2/recipes",
                    limit=8 << 20,
                    params={"query": query, **{k: v for k, v in filters.items() if k != "legacy_cursor"}},
                )
                if document.get("schema") != "spl.public_recipe_catalog.v1":
                    fail("hub_schema_unsupported", "This Hub catalog schema is unsupported.")
                result.update(
                    {
                        k: deepcopy(document[k])
                        for k in (
                            "items",
                            "offset",
                            "limit",
                            "has_more",
                            "next_offset",
                            "next_cursor",
                            "sort",
                            "sort_basis",
                            "index_schema",
                            "filters",
                            "legacy_next_cursor",
                            "legacy_has_more",
                        )
                        if k in document
                    }
                )
                result["source"]["status"] = "available"
                self._catalog_cache(target, cache_query, result)
            except (OSError, HTTPException, ValueError):
                result["source"].update(
                    status="unavailable",
                    reason="The Hub could not be reached. Installed configurations and manifest-file import remain available.",
                )
                cached = self._catalog_cache(target, cache_query)
                if cached:
                    result.update(
                        {
                            k: cached[k]
                            for k in (
                                "items",
                                "legacy_items",
                                "offset",
                                "limit",
                                "has_more",
                                "next_offset",
                                "next_cursor",
                                "sort",
                                "sort_basis",
                                "index_schema",
                                "filters",
                                "legacy_next_cursor",
                                "legacy_has_more",
                            )
                            if cached.get(k) is not None
                        }
                    )
                    result["source"].update(
                        status="offline_cached",
                        cached_at=cached["cached_at"],
                        reason="Offline. Showing the last saved public catalog; exact release integrity and readiness are checked before import or execution.",
                    )
        for item in result["items"]:
            self._catalog_fit(item, hardware)
        return result

    def _catalog_fit(self, item, hardware):
        index = item.get("requirements_index")
        if not isinstance(index, dict) or index.get("schema") != "spl.public_recipe_requirements.v1":
            return
        execution = index.get("execution", {})
        concurrency = execution.get("concurrency")
        manifest = {
            **index,
            "recipe": {"steps": [{}] * execution.get("step_count", 0), "concurrency": concurrency or 1},
        }
        variants = item.get("variants", [])
        fits = []
        local_hashes = set()
        for profile in self.service.local_ai.all_profiles():
            for file in profile.get("files", []):
                if not file.get("sha256"):
                    continue
                path = self.service.local_ai._artifact(file)
                try:
                    present = path.is_file() and path.stat().st_size == file["bytes"]
                except OSError:
                    present = False
                if present:
                    local_hashes.add(file["sha256"])
        for variant in variants:
            if not {"requirements_ref", "settings_ref", "model_refs"} <= set(variant):
                continue
            if not any(r.get("ref") == variant["requirements_ref"] for r in index.get("requirements", [])) or not any(
                s.get("ref") == variant["settings_ref"] for s in index.get("settings", [])
            ):
                continue
            try:
                self._support(
                    {
                        **manifest,
                        "recipe": {"concurrency": concurrency or 1, "on_error": execution.get("on_error", "stop")},
                    },
                    variant,
                )
            except PythonFailure as error:
                support = {"status": "unsupported", "reason": error.public_message}
            else:
                support = {
                    "status": "supported" if not variant["model_refs"] and concurrency is not None else "unknown",
                    "reason": "Declared serial Function requirements are supported."
                    if not variant["model_refs"] and concurrency is not None
                    else "Exact graph/runtime facts, model binding and local qualification are still required.",
                }
            selected_models = [m for m in index.get("models", []) if m["ref"] in variant["model_refs"]]
            required_files = [f for model in selected_models for f in model["artifacts"]]
            runtime_refs = {m["runtime_ref"] for m in selected_models}
            required_files.extend(
                a["artifact"]
                for r in index.get("runtimes", [])
                if r["ref"] in runtime_refs
                for a in r["artifacts"]
                if a["os"] == platform.system() and a["arch"] == platform.machine()
            )
            artifacts = {f["sha256"]: f["bytes"] for f in required_files}
            for file in required_files:
                path = self.service.local_ai._artifact(file)
                try:
                    present = path.is_file() and path.stat().st_size == file["bytes"]
                except OSError:
                    present = False
                if present:
                    local_hashes.add(file["sha256"])
            value = {
                "variant_id": variant["id"],
                "runtime_support": support,
                "estimated_memory": peak_memory(manifest, variant, hardware),
                "observed_performance": {"status": "unknown", "reason": "No comparable local measurement."},
                "missing_download_bytes": sum(size for h, size in artifacts.items() if h not in local_hashes),
                "download_estimated": True,
            }
            fits.append(value)
        item["variant_fits"] = fits
        if fits:
            item["fit"] = fits[0]
            item["missing_download_bytes"] = min(f["missing_download_bytes"] for f in fits)

    def _support(self, manifest, variant):
        """Selected public requirements are mandatory on every import path."""
        req = next(r for r in manifest["requirements"] if r["ref"] == variant["requirements_ref"])
        from spl.runtime_environment import PUBLIC_PROVIDED_FRAMEWORK_CONTRACT

        supported = {
            IMPORT_CAPABILITY,
            PUBLIC_PROVIDED_FRAMEWORK_CONTRACT,
            "tools",
            "schema",
            "thinking",
            "vision",
            "text",
            "chat",
        }
        required = set(manifest["required_capabilities"]) | set(req["capabilities"])
        selected = [m for m in manifest["models"] if m["ref"] in variant["model_refs"]]
        for model in selected:
            required.update(model["capability_requirements"])
        unsupported = sorted(required - supported)
        if unsupported:
            fail(
                "recipe_capability_unsupported",
                "Not supported: mandatory consumer capabilities "
                + ", ".join(unsupported)
                + ". No local drafts were created.",
            )
        runtimes = {r["ref"]: r for r in manifest["runtimes"]}
        backends = set()
        for model in selected:
            runtime = runtimes[model["runtime_ref"]]
            backends.add(runtime["backend"])
            if (runtime["engine"], runtime["contract"]) != ("llama.cpp", "llama.cpp.server.v1"):
                fail(
                    "recipe_runtime_incompatible",
                    "Not supported: runtime contract " + runtime["contract"] + " for " + runtime["engine"] + ".",
                )
            if runtime["backend"] not in {"CPU", "Metal", "CUDA", "Vulkan", "ROCm"}:
                fail("recipe_runtime_incompatible", "Not supported: runtime backend " + runtime["backend"] + ".")
            if not any(a["os"] == platform.system() and a["arch"] == platform.machine() for a in runtime["artifacts"]):
                fail("recipe_target_unsupported", "No declared runtime distribution matches this computer.")
        targets = req["supported_targets"]
        if targets and not backends:
            hardware = self._hardware()
            backends = {"CPU"} | {g.get("backend") for g in hardware.get("gpus", []) if g.get("available")}
        if targets and not any(
            t["os"] == platform.system()
            and t["arch"] == platform.machine()
            and (not backends or t["backend"] in backends)
            for t in targets
        ):
            fail(
                "recipe_target_unsupported",
                "No declared OS, architecture and backend target matches this configuration.",
            )
        if manifest["recipe"]["concurrency"] != 1 or manifest["recipe"]["on_error"] != "stop":
            fail(
                "recipe_graph_unsupported",
                "This Personal supports serial DAG execution with stop on failure; no parallel semantics were silently changed.",
            )
        return req

    def _plan_policy(self, p):
        manifest = self._verify(p["distribution"])
        variant = next(v for v in manifest["variants"] if v["id"] == p["variant_id"])
        self._support(manifest, variant)

    def _bindings(self, manifest, variant, mapping, allow_derived):
        if (
            type(mapping) is not dict
            or set(mapping) - {"models", "functions"}
            or any(type(mapping.get(k, {})) is not dict for k in ("models", "functions"))
        ):
            fail("recipe_binding_invalid", "Provide explicit named model and Function bindings.")
        missing = []
        bound = {"models": {}, "functions": {}}
        derived = []
        models = {m["ref"]: m for m in manifest["models"]}
        runtimes = {r["ref"]: r for r in manifest["runtimes"]}
        for ref in variant["model_refs"]:
            selected = mapping.get("models", {}).get(ref)
            if not selected:
                missing.append({"kind": "model", "ref": ref, "reason": "Choose or prepare this exact model."})
                continue
            try:
                p = self.service.local_ai.profile(selected)
            except PythonFailure as e:
                if e.status != 404:
                    raise
                missing.append({"kind": "model", "ref": ref, "reason": "The selected profile is unavailable."})
                continue
            expected = models[ref]
            actual = {f.get("sha256") for f in p.get("files", [])}
            expected_hashes = {f["sha256"] for f in expected["artifacts"]}
            exact = expected_hashes <= actual and p.get("quantization") == expected["quantization"]
            rt = runtimes[expected["runtime_ref"]]
            engine = p.get("engine", {}).get("id", "llama.cpp")
            capabilities = set(expected["capability_requirements"])
            for capability, flag in (
                ("thinking", "thinking_supported"),
                ("tools", "tools_supported"),
                ("schema", "schema_supported"),
            ):
                if capability in capabilities and p.get(flag) is False:
                    fail(
                        "recipe_model_capability_unsupported",
                        "This exact model explicitly does not support required " + capability + ".",
                    )
            modality = expected["modality"]
            inputs = p.get("modalities", {}).get("input", [])
            if inputs and modality not in inputs:
                fail(
                    "recipe_model_capability_unsupported",
                    "The selected model does not support required " + modality + " input.",
                )
            if engine != rt["engine"]:
                fail("recipe_runtime_incompatible", "This model uses a different engine. No fallback was selected.")
            runtime = self.service.local_ai.runtime_for(selected).snapshot["runtime"]
            if runtime.get("backend") != rt["backend"]:
                fail(
                    "recipe_runtime_incompatible",
                    "The selected runtime backend differs from required "
                    + rt["backend"]
                    + ". No fallback was selected.",
                )
            target = next(
                (
                    a["artifact"]
                    for a in rt["artifacts"]
                    if a["os"] == platform.system() and a["arch"] == platform.machine()
                ),
                None,
            )
            runtime_exact = (
                runtime.get("release") == rt["release"]
                and target is not None
                and runtime.get("sha256") == target["sha256"]
            )
            if not runtime_exact:
                if not allow_derived:
                    fail(
                        "recipe_runtime_mismatch",
                        "The selected runtime release or distribution differs. Explicitly create a derived configuration.",
                        409,
                    )
                derived.append({"ref": rt["ref"], "reason": "Different runtime release/distribution"})
            if not exact:
                if not allow_derived:
                    fail(
                        "recipe_model_mismatch",
                        "Model bytes or quantization differ. Explicitly create a customized derived configuration.",
                        409,
                    )
                derived.append(
                    {
                        "ref": ref,
                        "reason": "Different model artifacts or quantization",
                        "requested_artifacts": sorted(expected_hashes),
                        "actual_artifacts": sorted(h for h in actual if h),
                    }
                )
            model = self.service.local_ai.model(selected)
            if model["state"] != "ready":
                missing.append({"kind": "model_setup", "ref": ref, "reason": "The exact model needs setup in Models."})
            bound["models"][ref] = {
                "id": selected,
                "revision": p["revision"],
                "artifacts": sorted(h for h in actual if h),
                "engine": deepcopy(p.get("engine", {})),
                "runtime": {k: runtime.get(k) for k in ("release", "sha256", "backend")},
                "exact": exact and runtime_exact,
            }
        for dep in manifest["dependencies"]:
            selected = mapping.get("functions", {}).get(dep["ref"])
            if not selected:
                missing.append(
                    {
                        "kind": "function",
                        "ref": dep["ref"],
                        "reason": "Map and approve the exact public Function dependency.",
                    }
                )
                continue
            try:
                f = self.service.local_python.functions.get(selected)
            except PythonFailure as e:
                if e.status != 404:
                    raise
                missing.append(
                    {"kind": "function", "ref": dep["ref"], "reason": "This Function version is unavailable."}
                )
                continue
            if f["source_digest"] != dep["source_digest"] and not self.required_tools.binding_matches(f, dep):
                if not allow_derived:
                    fail(
                        "recipe_function_mismatch",
                        "This Function has different source or dependencies. Create a derived configuration explicitly.",
                        409,
                    )
                derived.append({"ref": dep["ref"], "reason": "Different Function source/dependencies"})
            if f["input_schema"] != dep["input_schema"]:
                fail(
                    "recipe_binding_type",
                    "The selected Function input schema differs; review a compatible derived recipe.",
                )
            from spl.recipe_contract import compatible_types

            if f.get("output_schema") is not None and not compatible_types(f["output_schema"], dep["output_schema"]):
                fail(
                    "recipe_binding_type",
                    "The selected Function output schema differs from dependency " + dep["ref"] + ".",
                )
            if f["state"] != "approved":
                missing.append(
                    {
                        "kind": "function_approval",
                        "ref": dep["ref"],
                        "reason": "Approve this exact Function through its existing source and permission review.",
                    }
                )
            bound["functions"][dep["ref"]] = {
                "id": selected,
                "source_digest": f["source_digest"],
                "execution_digest": f["execution_digest"],
                "function_ref": deepcopy(f["function_ref"]),
            }
        return bound, missing, derived

    def trust(self, body=None):
        if body is None:
            saved = self._read("hub-trust") or {}
            official = official_registry_trusted_keys("https://splime.io") or {}
            return {
                "origins": saved,
                "custom_keys": [
                    {"origin": hub, "key_id": kid, "fingerprint": kid, "public_key": key}
                    for hub, keys in saved.items()
                    for kid, key in keys.items()
                ],
                "official": {
                    "origin": "https://splime.io",
                    "pinned": True,
                    "key_ids": sorted(official.get("https://splime.io", {})),
                },
                "notice": "Review this exact origin and key fingerprint using an independent source. Adding trust never grants execution permissions. Revocation blocks new recipe operations; saved results remain readable.",
            }
        import base64
        import hashlib

        if type(body) is not dict or set(body) != {
            "operation_id",
            "origin",
            "key_id",
            "public_key",
            "reviewed_fingerprint",
        }:
            fail("recipe_trust_review_required", "Review the exact origin and signing-key fingerprint separately.")
        self.service.local_python._mutation()
        target = origin(body["origin"])
        if target == "https://splime.io":
            fail(
                "recipe_official_trust_pinned",
                "Official Hub trust is pinned by the installed package. Configure another origin for a development Hub.",
            )
        try:
            raw = base64.b64decode(body["public_key"], validate=True)
        except (ValueError, TypeError):
            fail("recipe_trust_invalid", "Provide the exact 32-byte Ed25519 public key.")
        expected = "ed25519-sha256:" + hashlib.sha256(raw).hexdigest()
        if len(raw) != 32 or body["key_id"] != expected or body["reviewed_fingerprint"] != expected:
            fail("recipe_trust_review_required", "The reviewed fingerprint must match this exact public key.")
        with self.lock:
            request = {"trust": body}
            prior = self._operation(body["operation_id"], request)
            if not prior:
                with self.store.transaction() as c:
                    saved = self._read("hub-trust", c) or {}
                    saved.setdefault(target, {})[expected] = body["public_key"]
                    self._write("hub-trust", saved, c)
                    self._receipt(body["operation_id"], request, "trust", connection=c)
        return self.trust()

    def revoke_trust(self, body):
        if (
            type(body) is not dict
            or set(body) != {"operation_id", "origin", "key_id", "reviewed_fingerprint", "confirm"}
            or body["confirm"] is not True
        ):
            fail(
                "recipe_trust_review_required",
                "Confirm revoking the exact origin and signing-key fingerprint. Saved results remain readable.",
            )
        self.service.local_python._mutation()
        target = origin(body["origin"])
        if target == "https://splime.io":
            fail("recipe_official_trust_pinned", "Official Hub trust is pinned by the installed package.")
        if body["key_id"] != body["reviewed_fingerprint"]:
            fail("recipe_trust_review_required", "Review the exact key fingerprint before revoking it.")
        with self.lock:
            request = {"revoke_trust": body}
            prior = self._operation(body["operation_id"], request)
            if not prior:
                with self.store.transaction() as c:
                    saved = self._read("hub-trust", c) or {}
                    keys = saved.get(target, {})
                    keys.pop(body["key_id"], None)
                    if not keys:
                        saved.pop(target, None)
                    self._write("hub-trust", saved, c)
                    self._receipt(body["operation_id"], request, "trust", connection=c)
        return self.trust()

    def release(self, source, release_id):
        from urllib.parse import quote

        target = origin(source)
        if not isinstance(release_id, str) or not 1 <= len(release_id) <= 256:
            fail("recipe_reference_invalid", "Provide an exact immutable release ID.")
        try:
            recipe_capabilities(target)
            e = remote_json("GET", target + "/public/v2/recipes/" + quote(release_id, safe=""), limit=64 << 20)
        except (OSError, HTTPException, ValueError):
            fail(
                "hub_unavailable",
                "The signed release could not be loaded. Retry the same reference or use its manifest file.",
                503,
            )
        if not isinstance(e, dict) or e.get("origin") != target or e.get("release_id") != release_id:
            fail("recipe_origin_mismatch", "The returned release does not match this exact Hub origin and release ID.")
        self._verify(e)
        return e

    def handoff(self, body):
        from urllib.parse import quote

        if type(body) is not dict or set(body) != {"operation_id", "origin", "release_id", "nonce"}:
            fail("recipe_handoff_invalid", "Provide the public release reference and one-time handoff nonce.")
        self.service.local_python._mutation()
        operation_id(body["operation_id"])
        target = origin(body["origin"])
        if (
            not isinstance(body["release_id"], str)
            or not 1 <= len(body["release_id"]) <= 256
            or not isinstance(body["nonce"], str)
            or not 1 <= len(body["nonce"]) <= 128
        ):
            fail("recipe_handoff_invalid", "The handoff reference or nonce is invalid.")
        with self.lock:
            prior = self._operation(body["operation_id"], body)
            if prior:
                return prior["result"]
            # Persist the consume session before crossing the network seam.
            # Reloading/reselecting the same review file must not claim its
            # one-time nonce with a different session after a lost response.
            journal = "hub-handoff/" + sha({"origin": target, "release_id": body["release_id"], "nonce": body["nonce"]})
            saved = self._read(journal)
            if saved is None:
                saved = {
                    "schema": "spl.personal_recipe_handoff_session.v1",
                    "origin": target,
                    "release_id": body["release_id"],
                    "session_id": body["operation_id"],
                    "created_at": time.time(),
                }
                self._write(journal, saved)
            if saved.get("result"):
                self._verify(saved["result"]["distribution"])
                self._receipt(body["operation_id"], body, "handoff", saved["result"])
                return saved["result"]
            try:
                recipe_capabilities(target)
                e = remote_json(
                    "POST",
                    target + "/public/v2/recipes/" + quote(body["release_id"], safe="") + "/handoff/consume",
                    limit=64 << 20,
                    json_body={"nonce": body["nonce"], "session_id": saved["session_id"]},
                )
            except (OSError, HTTPException, ValueError):
                fail(
                    "recipe_handoff_unavailable",
                    "The review file expired or could not be confirmed. Retry this same file, or review its signed manifest instead. Your saved import session is preserved.",
                    409,
                )
            if not isinstance(e, dict) or e.get("origin") != target or e.get("release_id") != body["release_id"]:
                fail("recipe_origin_mismatch", "The handoff returned a different signed release.")
            self._verify(e)
            result = {
                "distribution": e,
                "preview_only": True,
                "grants_execution": False,
                "operation_id": saved["session_id"],
            }
            saved["result"] = result
            with self.store.transaction() as conn:
                self._write(journal, saved, conn)
                self._receipt(body["operation_id"], body, "handoff", result, connection=conn)
            return result

    def preview(self, body):
        self.service.local_python._mutation()
        allowed = {"operation_id", "distribution", "variant_id", "bindings", "allow_derived"}
        if (
            type(body) is not dict
            or set(body) - allowed
            or not {"operation_id", "distribution", "variant_id", "bindings"} <= set(body)
            or type(body.get("allow_derived", False)) is not bool
        ):
            fail("recipe_request_invalid", "Provide the signed release, explicit variant and local bindings.")
        with self.lock:
            m = self._verify(body["distribution"])
            v = next((v for v in m["variants"] if v["id"] == body["variant_id"]), None)
            from packaging.version import Version, InvalidVersion
            from importlib.metadata import version

            try:
                minimum = Version(m["minimum_consumer_version"])
                installed = Version(version("splime"))
            except InvalidVersion:
                fail("recipe_version_invalid", "This recipe declares an invalid consumer version.")
            if installed < minimum:
                fail(
                    "recipe_consumer_update_required",
                    "This recipe needs Personal "
                    + m["minimum_consumer_version"]
                    + " or later. Other local features remain available.",
                )
            if v is None:
                fail("recipe_variant_missing", "Choose an exact release variant.")
            self._support(m, v)
            prior = self._operation(body["operation_id"], body)
            if prior:
                return self.get(prior["plan_id"])
            if m["recipe"]["concurrency"] != 1 or m["recipe"]["on_error"] != "stop":
                fail(
                    "recipe_graph_unsupported",
                    "This Personal supports serial DAG execution with stop on failure; no parallel semantics were silently changed.",
                )
            settings = next(s for s in m["settings"] if s["ref"] == v["settings_ref"])
            if any(a["settings_ref"] != v["settings_ref"] for a in m["recipe"]["agents"]):
                fail(
                    "recipe_settings_unsupported",
                    "All Agents in this native serial variant must use its exact settings profile.",
                )
            if any(a["model_ref"] not in v["model_refs"] for a in m["recipe"]["agents"]):
                fail("recipe_variant_incomplete", "This variant must include every model used by its Agents.")
            if settings["kv_type"] != "f16" or settings["slots"] != 1:
                fail(
                    "recipe_settings_unsupported",
                    "This exact KV type or slot configuration is not supported by native Agents.",
                )
            bound, missing, derived = self._bindings(m, v, body["bindings"], body.get("allow_derived", False))
            req = next(r for r in m["requirements"] if r["ref"] == v["requirements_ref"])
            hardware = self._hardware()
            support = "unknown"
            reason = "Runtime support needs a local qualification."
            targets = req["supported_targets"]
            if targets:
                match = any(t["os"] == platform.system() and t["arch"] == platform.machine() for t in targets)
                if not match:
                    fail("recipe_target_unsupported", "No declared runtime target matches this computer.")
            entity = new_id()
            plan = {
                "id": entity,
                "created_at": time.time(),
                "state": "needs_setup" if missing else "preview",
                "distribution": deepcopy(body["distribution"]),
                "variant_id": v["id"],
                "bindings": bound,
                "requested_bindings": deepcopy(body["bindings"]),
                "missing": missing,
                "derived": derived,
                "fit": {
                    "runtime_support": {"status": support, "reason": reason},
                    "estimated_memory": peak_memory(m, v, hardware),
                    "observed_performance": {"status": "unknown", "reason": "No comparable measurement is available."},
                },
                "permissions": m["permissions"],
                "licenses": m["licenses"],
                "definitions": {},
                "installed": {"agent_ids": {}, "preset_id": None},
                "qualified": [],
                "origin": {
                    "release_id": m["identity"]["release_id"],
                    "manifest_hash": body["distribution"]["manifest_hash"],
                    "variant_id": v["id"],
                    "customized": bool(derived),
                    "version": m["identity"]["version"],
                    "owner": m["identity"]["owner"],
                    "name": m["identity"]["name"],
                    "configuration": None
                    if derived
                    else sha({"manifest_hash": body["distribution"]["manifest_hash"], "variant_id": v["id"]}),
                },
                "schema": "spl.personal_recipe_plan.v1",
                "model_configuration": {
                    "context_tokens": settings["context_tokens"],
                    "run_on": {"cpu": "cpu", "gpu": "gpu", "hybrid": "auto"}[settings["offload"]],
                    "gpu_layers": -1,
                },
            }
            plan["plan_digest"] = digest(
                {k: plan[k] for k in ("distribution", "variant_id", "bindings", "derived", "permissions")}
            )
            with self.store.transaction() as c:
                self._write("hub-plan/" + entity, plan, c)
                self._receipt(body["operation_id"], body, entity, connection=c)
                self._event(plan, "plan", "planned", conn=c, marker=body["operation_id"])
            return self.get(entity)

    def _check_bindings(self, p):
        for pin in p["bindings"]["models"].values():
            live = self.service.local_ai.profile(pin["id"])
            if (
                live["revision"] != pin["revision"]
                or sorted(f["sha256"] for f in live.get("files", []) if f.get("sha256")) != pin["artifacts"]
            ):
                fail(
                    "recipe_pin_changed",
                    "The pinned model changed. Create a new preview; no substitute was selected.",
                    409,
                )
            current_runtime = self.service.local_ai.runtime_for(pin["id"]).snapshot["runtime"]
            if {k: current_runtime.get(k) for k in ("release", "sha256", "backend")} != pin["runtime"]:
                fail(
                    "recipe_runtime_changed",
                    "The pinned runtime identity changed. Create a new preview; no replacement was used.",
                    409,
                )
            if self.service.local_ai.model(pin["id"])["state"] != "ready":
                fail("recipe_needs_setup", "The pinned model needs setup. Saved configuration is preserved.", 409)
        for pin in p["bindings"]["functions"].values():
            live = self.service.local_python.functions.get(pin["id"])
            if (
                live["source_digest"] != pin["source_digest"]
                or live["execution_digest"] != pin["execution_digest"]
                or live["state"] != "approved"
            ):
                fail("recipe_approval_required", "The exact Function source and permissions need approval.", 403)

    def get(self, entity):
        p = self._read("hub-plan/" + entity)
        if not p:
            fail("recipe_plan_missing", "This saved recipe plan is unavailable.", 404)
        m = p["distribution"]["manifest"]
        v = next(v for v in m["variants"] if v["id"] == p["variant_id"])
        try:
            live, missing, _ = self._bindings(m, v, p["requested_bindings"], bool(p["derived"]))
        except PythonFailure as error:
            if error.code not in {
                "recipe_model_mismatch",
                "recipe_runtime_mismatch",
                "recipe_runtime_incompatible",
                "recipe_function_mismatch",
                "recipe_binding_type",
                "recipe_model_capability_unsupported",
                "recipe_capability_unsupported",
                "recipe_target_unsupported",
                "recipe_tool_review_changed",
                "recipe_tool_bundle_unavailable",
                "recipe_tool_integrity_invalid",
            }:
                raise
            live = p["bindings"]
            missing = [{"kind": "binding_changed", "ref": "exact-pins", "reason": error.public_message}]
        if live != p["bindings"]:
            missing.append(
                {
                    "kind": "binding_changed",
                    "ref": "exact-pins",
                    "reason": "A pinned dependency changed. Create a new preview; the old configuration is preserved.",
                }
            )
        p["missing"] = missing
        if p["state"] in {"preview", "needs_setup"}:
            p["state"] = "needs_setup" if missing else "preview"
        p["allowed_actions"] = ["diff"]
        if not p["missing"] and (
            p["state"] == "preview"
            or len(p["installed"]["agent_ids"]) < len(p["distribution"]["manifest"]["recipe"]["agents"])
        ):
            p["allowed_actions"].append("install")
        if p["installed"]["agent_ids"] and p["state"] in {"drafts", "approved", "qualifying", "ready"}:
            p["definitions"] = {
                r: {k: self.service.agents.get(a)[k] for k in ("id", "name", "definition_digest", "state")}
                for r, a in p["installed"]["agent_ids"].items()
            }
            if any(a["state"] != "approved" for a in p["definitions"].values()):
                p["allowed_actions"].append("approve")
            else:
                observations = [
                    self.service.local_ai.qualifications.pending(pin["id"])
                    or self.service.local_ai.qualifications.summary(pin["id"], configuration=p["model_configuration"])
                    for pin in p["bindings"]["models"].values()
                ]
                p["qualified"] = [q for q in observations if q]
                ready = bool(observations) and all(
                    q and q["state"] == "succeeded" and q.get("end_confirmed") and not q.get("stale")
                    for q in observations
                )
                p["state"] = (
                    "ready"
                    if ready
                    else "qualifying"
                    if any(
                        q and q["state"] not in {"succeeded", "failed", "cancelled", "unknown", "interrupted"}
                        for q in observations
                    )
                    else "approved"
                )
                if ready:
                    p["allowed_actions"].append("run")
                    p["fit"]["runtime_support"] = {
                        "status": "qualified",
                        "reason": "Exact model/runtime configuration passed local runtime qualification.",
                    }
                    p["fit"]["observed_performance"] = {
                        "status": "observed",
                        "observations": [
                            {k: q.get(k) for k in ("id", "status", "metrics", "created_at")} for q in observations
                        ],
                    }
                elif p["state"] != "qualifying":
                    p["allowed_actions"].append("qualify")
        if p["installed"]["preset_id"] and not p["installed"]["agent_ids"]:
            if p.get("approval"):
                p["state"] = "ready"
                p["allowed_actions"].append("run")
                p["fit"]["runtime_support"] = {
                    "status": "supported",
                    "reason": "No model is required. Exact approved Functions use the ordinary native Python environment and admission.",
                }
            else:
                p["state"] = "drafts"
                p["allowed_actions"].append("approve")
        if p["missing"]:
            p["state"] = "needs_setup"
            p["allowed_actions"] = ["diff"]
        try:
            self._plan_policy(p)
        except PythonFailure as error:
            p["policy"] = {
                "status": "blocked",
                "code": error.code,
                "reason": error.public_message,
                "action": "review_hub_trust" if error.code.startswith("recipe_trust") else "review_requirements",
            }
            p["allowed_actions"] = ["diff"]
        else:
            p["policy"] = {"status": "supported"}
        return p

    def _checked_action(self, entity, body, keys):
        if type(body) is not dict or set(body) != keys:
            fail("recipe_request_invalid", "This recipe action has missing or unsupported fields.")
        self.service.local_python._mutation()
        p = self.get(entity)
        self._plan_policy(p)
        prior = self._operation(body["operation_id"], {"plan_id": entity, **body})
        return p, prior

    def _save_action(self, p, body, result=None, stage=None, status="succeeded"):
        p.pop("allowed_actions", None)
        with self.store.transaction() as c:
            self._write("hub-plan/" + p["id"], p, c)
            self._receipt(body["operation_id"], {"plan_id": p["id"], **body}, p["id"], result, connection=c)
            if stage:
                self._event(p, stage, status, conn=c, marker=body["operation_id"])

    def install(self, entity, body):
        with (
            self.lock,
            (
                self.service.telemetry.creation_origin("import")
                if getattr(self.service, "telemetry", None) and hasattr(self.service.telemetry, "creation_origin")
                else nullcontext()
            ),
        ):
            p, prior = self._checked_action(entity, body, {"operation_id", "plan_digest"})
            if prior:
                return self.get(entity)
            if body["plan_digest"] != p["plan_digest"]:
                fail("recipe_plan_changed", "Review this exact import plan again.", 409)
            self._check_bindings(p)
            if p["missing"]:
                fail("recipe_needs_setup", "Map and approve all exact dependencies first.", 409)
            m = p["distribution"]["manifest"]
            agents = {a["ref"]: a for a in m["recipe"]["agents"]}
            settings = {s["ref"]: s for s in m["settings"]}
            ids = p["installed"]["agent_ids"]
            pending = set(agents) - set(ids)
            while pending:
                ready = [
                    r
                    for r in pending
                    if all(
                        d["agent_ref"] in ids and self.service.agents.get(ids[d["agent_ref"]])["state"] == "approved"
                        for d in agents[r]["delegates"]
                    )
                ]
                if not ready:
                    fail(
                        "recipe_delegate_review_required",
                        "Approve imported delegate drafts before creating the parent Agent.",
                        409,
                    )
                for ref in ready:
                    a = agents[ref]
                    s = settings[a["settings_ref"]]
                    profile = p["bindings"]["models"].get(a["model_ref"])
                    if profile is None:
                        fail("recipe_variant_incomplete", "This variant does not bind every used Agent model.")
                    from .chat_settings import checked_settings

                    ms = checked_settings(
                        {
                            "context_tokens": s["context_tokens"],
                            "max_tokens": s["max_output_tokens"],
                            **s["sampling"],
                            "run_on": {"cpu": "cpu", "gpu": "gpu", "hybrid": "auto"}[s["offload"]],
                            "thinking": s["thinking"],
                        }
                        if self.service.local_ai.profile(profile["id"]).get("thinking_supported")
                        else {
                            "context_tokens": s["context_tokens"],
                            "max_tokens": s["max_output_tokens"],
                            **s["sampling"],
                            "run_on": {"cpu": "cpu", "gpu": "gpu", "hybrid": "auto"}[s["offload"]],
                        },
                        {
                            **self.service.chats._profile(profile["id"]),
                            "context_tokens": self.service.chats._profile(profile["id"]).get("context_tokens")
                            or s["context_tokens"],
                        },
                        "local",
                    )
                    definition = {
                        "name": a["name"],
                        "model_profile": profile["id"],
                        "instructions": a["instructions"],
                        "tools": [
                            {
                                "name": t["name"],
                                "engine": "native",
                                "function_ref": p["bindings"]["functions"][t["dependency_ref"]]["function_ref"],
                                "approval": t["approval"],
                            }
                            for t in a["tools"]
                        ],
                        "delegates": [
                            {"name": d["name"], "agent_ref": self.service.agents.get(ids[d["agent_ref"]])["agent_ref"]}
                            for d in a["delegates"]
                        ],
                        "budgets": a["budgets"],
                        "repair_attempts": a["repair_attempts"],
                        "thinking": s["thinking"],
                        "max_output_tokens": s["max_output_tokens"],
                        "model_settings": ms,
                        **({"output_schema": a["output_schema"]} if "output_schema" in a else {}),
                    }
                    saved = self.service.agents.publish(
                        {"operation_id": action_key(entity, "agent/" + ref), "agent_id": None, "definition": definition}
                    )
                    ids[ref] = saved["id"]
                    pending.remove(ref)
                    p["state"] = "drafts"
                    self._write("hub-plan/" + entity, p)
            if m["recipe"]["kind"] == "workflow" and not p["installed"]["preset_id"]:
                recipe = m["recipe"]
                ordered = []
                pending = list(recipe["steps"])
                while pending:
                    ready = next(
                        (
                            s
                            for s in pending
                            if all(e["from"] in ordered for e in recipe["edges"] if e["to"] == s["id"])
                        ),
                        None,
                    )
                    ordered.append(ready["id"])
                    pending.remove(ready)
                by_id = {s["id"]: s for s in recipe["steps"]}
                steps = []
                for ref in ordered:
                    s = by_id[ref]
                    steps.append(
                        {
                            "id": ref,
                            "kind": s["kind"],
                            "entity": ids[s["ref"]]
                            if s["kind"] == "agent"
                            else p["bindings"]["functions"][s["ref"]]["id"],
                            "bindings": s["bindings"],
                            **({"prompt": s.get("prompt", "{{task}}")} if s["kind"] == "agent" else {}),
                        }
                    )
                config = {
                    "kind": "workflow",
                    "fields": fields(recipe["input_schema"]),
                    "steps": steps,
                    "budgets": {
                        "seconds": m["budgets"]["seconds"],
                        "tokens": m["budgets"]["tokens"],
                        "calls": m["budgets"]["tool_calls"],
                    },
                }
                saved = self.service.studio.save(
                    {
                        "operation_id": action_key(entity, "preset"),
                        "expected_revision": 0,
                        "name": m["title"],
                        "description": m["summary"],
                        "tags": ["From Hub", "Customized" if p["derived"] else "Exact release"],
                        "config": config,
                    }
                )
                p["installed"]["preset_id"] = saved["id"]
                p["installed"]["preset_version"] = saved["selected_version"]
                p["installed_configuration"] = deepcopy(config)
            p["state"] = "drafts"
            self._save_action(p, body, stage="install")
            return self.get(entity)

    def approve(self, entity, body):
        with self.lock:
            p, prior = self._checked_action(
                entity, body, {"operation_id", "plan_digest", "definition_digests", "reviewed_permission_ids"}
            )
            if prior:
                return self.get(entity)
            if body["plan_digest"] != p["plan_digest"]:
                fail("recipe_plan_changed", "Review the exact pinned plan again.", 409)
            if type(body["reviewed_permission_ids"]) is not list or set(body["reviewed_permission_ids"]) != {
                r["id"] for r in p["permissions"]
            }:
                fail("recipe_permissions_review_required", "Review every declared permission in this exact plan.", 403)
            if type(body["definition_digests"]) is not dict or set(body["definition_digests"]) != set(
                p["installed"]["agent_ids"]
            ):
                fail("recipe_approval_required", "Review each imported exact Agent definition.", 403)
            self._check_bindings(p)
            for ref, aid in p["installed"]["agent_ids"].items():
                if self.service.agents.get(aid)["definition_digest"] != body["definition_digests"][ref]:
                    fail("recipe_definition_changed", "An Agent definition changed; refresh its review.", 409)
            for ref, aid in p["installed"]["agent_ids"].items():
                self.service.agents.approval(
                    aid,
                    {
                        "operation_id": action_key(body["operation_id"], "approve/" + ref),
                        "definition_digest": body["definition_digests"][ref],
                    },
                )
            p["state"] = "approved"
            p["approval"] = {
                "plan_digest": p["plan_digest"],
                "reviewed_permission_ids": body["reviewed_permission_ids"],
                "definition_digests": body["definition_digests"],
                "approved_at": time.time(),
            }
            self._save_action(p, body)
            return self.get(entity)

    def qualify(self, entity, body):
        with self.lock:
            p, prior = self._checked_action(entity, body, {"operation_id"})
            if prior:
                return self.get(entity)
            if "qualify" not in p["allowed_actions"]:
                fail(
                    "recipe_qualification_unavailable",
                    "Approve all exact drafts and wait for any current qualification first.",
                    409,
                )
            self._check_bindings(p)
            jobs = []
            for ref, pin in p["bindings"]["models"].items():
                jobs.append(
                    self.service.local_ai.qualifications.start(
                        pin["id"],
                        {
                            "operation_id": action_key(body["operation_id"], "qualification/" + ref),
                            "configuration": p["model_configuration"],
                        },
                    )
                )
            p["state"] = "qualifying"
            p["qualification_ids"] = [j["id"] for j in jobs]
            self._save_action(p, body, stage="qualification", status="started")
            return self.get(entity)

    def run(self, entity, body):
        with self.lock:
            p, prior = self._checked_action(entity, body, {"operation_id", "inputs"})
            if prior:
                return prior["result"]
            native_operation = action_key(body["operation_id"], "run")
            intent = self._read("hub-run-intent/" + body["operation_id"])
            request_digest = digest({"plan_id": entity, **body})
            if intent and intent["digest"] != request_digest:
                fail("idempotency_conflict", "This run operation ID belongs to different inputs.", 409)
            m = p["distribution"]["manifest"]
            if intent:
                if m["recipe"]["kind"] == "workflow":
                    accepted = self._read("studio-operation/" + native_operation)
                    result = self.service.studio.run(accepted["id"]) if accepted else None
                else:
                    with self.store.transaction() as c:
                        accepted = c.execute(
                            "SELECT entity FROM agent_operations WHERE id=?", (native_operation,)
                        ).fetchone()
                    result = self.service.agents.status(accepted[0]) if accepted else None
                if result:
                    if not any(r["operation_id"] == body["operation_id"] for r in p.get("runs", [])):
                        p.setdefault("runs", []).append(
                            {
                                "id": result["id"],
                                "operation_id": body["operation_id"],
                                "created_at": time.time(),
                                "origin": deepcopy(p["origin"]),
                            }
                        )
                    self._save_action(
                        p, body, result, stage="first_run" if len(p["runs"]) == 1 else "repeat_run", status="queued"
                    )
                    return result
            if "run" not in p["allowed_actions"]:
                fail(
                    "recipe_not_qualified",
                    "Complete explicit qualification for the exact configuration before running.",
                    409,
                )
            self._check_bindings(p)
            m = p["distribution"]["manifest"]
            schema = m["recipe"]["input_schema"]
            if not Draft202012Validator(schema, registry=Registry()).is_valid(body["inputs"]):
                fail("recipe_inputs_invalid", "Provide inputs matching the recipe schema.")
            self._write(
                "hub-run-intent/" + body["operation_id"],
                {"digest": request_digest, "plan_id": entity, "native_operation_id": native_operation},
            )
            if m["recipe"]["kind"] == "agent":
                from .studio_presets import render_template

                props = schema.get("properties", {})
                template = "\n".join(k + ": {{" + k + "}}" for k in props)
                prompt = render_template(template, body["inputs"], fields(schema))
                result = self.service.agents.start(
                    {
                        "operation_id": native_operation,
                        "agent_id": p["installed"]["agent_ids"][m["recipe"]["entrypoint"]],
                        "prompt": prompt,
                    },
                    caller={
                        "kind": "hub_recipe",
                        "plan_id": entity,
                        "release_id": m["identity"]["release_id"],
                        "variant_id": p["variant_id"],
                        "traffic_class": "demo" if m["provenance"]["traffic_class"] == "curator_fixture" else "user",
                    },
                )
            else:
                result = self.service.studio.start(
                    {
                        "operation_id": native_operation,
                        "preset_id": p["installed"]["preset_id"],
                        "version": p["installed"]["preset_version"],
                        "inputs": body["inputs"],
                    },
                    source="Hub curator fixture"
                    if m["provenance"]["traffic_class"] == "curator_fixture"
                    else "Hub recipe",
                )
            p.setdefault("runs", []).append(
                {
                    "id": result["id"],
                    "operation_id": body["operation_id"],
                    "created_at": time.time(),
                    "origin": deepcopy(p["origin"]),
                }
            )
            self._save_action(
                p, body, result, stage="first_run" if len(p["runs"]) == 1 else "repeat_run", status="queued"
            )
            return result

    def run_status(self, entity, run_id):
        p = self.get(entity)
        saved = next((r for r in p.get("runs", []) if r["id"] == run_id), None)
        if saved is None:
            fail("recipe_run_missing", "This run does not belong to the selected installed recipe.", 404)
        m = p["distribution"]["manifest"]
        kind = m["recipe"]["kind"]
        run = self.service.agents.status(run_id) if kind == "agent" else self.service.studio.run(run_id)
        result = None
        if run.get("state") == "succeeded" and run.get("end_confirmed"):
            result = (
                run.get("answer")
                if kind == "agent"
                else self.service.studio.bound({"bindings": m["recipe"]["outputs"]}, run)
            )
            if not Draft202012Validator(m["recipe"]["output_schema"], registry=Registry()).is_valid(result):
                return {
                    "run": run,
                    "origin": saved["origin"],
                    "result": None,
                    "result_state": "schema_mismatch",
                    "notice": "Completed work and raw outputs are preserved. The declared recipe output schema did not match.",
                }
        return {
            "run": run,
            "origin": saved["origin"],
            "result": result,
            "result_state": "ready" if result is not None else "not_completed",
        }

    def diff(self, entity, body):
        if type(body) is not dict or set(body) != {"distribution"}:
            fail("recipe_request_invalid", "Provide the new signed immutable release.")
        p = self.get(entity)
        new = self._verify(body["distribution"])
        old = p["distribution"]["manifest"]
        changes = []
        if any(new["identity"][k] != old["identity"][k] for k in ("owner", "library", "name")):
            fail(
                "recipe_update_family_mismatch",
                "This release belongs to a different recipe. Import it as a separate solution.",
                409,
            )
        for key in (
            "recipe",
            "models",
            "runtimes",
            "settings",
            "dependencies",
            "permissions",
            "licenses",
            "budgets",
            "requirements",
        ):
            if new[key] != old[key]:
                changes.append({"field": key, "before": old[key], "after": new[key]})
        return {
            "plan_id": entity,
            "source_release": old["identity"],
            "target_release": new["identity"],
            "changes": changes,
            "local_edits_preserved": True,
            "actions": ["keep_current", "install_alongside"],
            "notice": "Create a new preview to install alongside. Existing drafts, exact runs and schedules remain pinned.",
        }


def register_hub_recipe_routes(app, service, *, envelope=lambda value: value, read_body=None):
    """Called within create_local_app; all routes inherit its session guards."""
    from quart import jsonify, request
    import asyncio

    hub = service.hub_recipes

    async def body():
        if read_body:
            return await read_body()
        return await request.get_json()

    @app.get("/personal/v1/hub")
    async def recipe_catalog():
        return jsonify(
            envelope(
                await asyncio.to_thread(
                    hub.catalog,
                    request.args.get("origin"),
                    request.args.get("query", ""),
                    **{k: v for k, v in request.args.items() if k not in {"origin", "query"}},
                )
            )
        )

    @app.get("/personal/v1/hub/release")
    async def recipe_release():
        return jsonify(
            envelope(await asyncio.to_thread(hub.release, request.args.get("origin"), request.args.get("release_id")))
        )

    @app.post("/personal/v1/hub/handoff")
    async def recipe_handoff():
        return jsonify(envelope(await asyncio.to_thread(hub.handoff, await body())))

    @app.get("/personal/v1/hub/trust")
    async def recipe_trust():
        return jsonify(envelope(await asyncio.to_thread(hub.trust)))

    @app.post("/personal/v1/hub/trust")
    async def recipe_trust_update():
        return jsonify(envelope(await asyncio.to_thread(hub.trust, await body())))

    @app.post("/personal/v1/hub/trust/revoke")
    async def recipe_trust_revoke():
        return jsonify(envelope(await asyncio.to_thread(hub.revoke_trust, await body())))

    @app.get("/personal/v1/hub/export/sources")
    async def recipe_export_sources():
        from .hub_export import RecipeExporter

        return jsonify(envelope(await asyncio.to_thread(RecipeExporter(hub).sources)))

    @app.get("/personal/v1/hub/export/source")
    async def recipe_export_source():
        from .hub_export import RecipeExporter

        source = {k: request.args[k] for k in ("kind", "id") if k in request.args}
        if "version" in request.args:
            try:
                source["version"] = int(request.args["version"])
            except (ValueError, TypeError):
                fail("recipe_export_version_invalid", "Choose a positive saved version.")
        return jsonify(envelope(await asyncio.to_thread(RecipeExporter(hub).describe, source)))

    @app.post("/personal/v1/hub/export/dependency")
    async def recipe_export_dependency():
        from .hub_export import RecipeExporter

        return jsonify(envelope(await asyncio.to_thread(RecipeExporter(hub).lookup_dependency, await body())))

    @app.post("/personal/v1/hub/export")
    async def recipe_export():
        from .hub_export import RecipeExporter

        return jsonify(envelope(await asyncio.to_thread(RecipeExporter(hub).prepare, await body())))

    @app.get("/personal/v1/hub/fixtures/<name>/source")
    async def recipe_fixture_source(name):
        if name != "case7_tools.py":
            fail("missing_entity", "This public curator source is unavailable.", 404)
        from importlib.resources import files

        return jsonify(
            envelope(
                {
                    "filename": name,
                    "source": files("spl.personal").joinpath("recipe_fixtures", name).read_text(),
                    "license": "Apache-2.0",
                    "provenance": "external",
                    "side_effects": False,
                    "notice": "Add and review each entrypoint through the ordinary Function source and permissions review. Import grants no trust.",
                }
            )
        )

    @app.post("/personal/v1/hub/preview")
    async def recipe_preview():
        return jsonify(envelope(await asyncio.to_thread(hub.preview, await body())))

    @app.post("/personal/v1/hub/tools/review")
    async def recipe_tool_review():
        return jsonify(envelope(await asyncio.to_thread(hub.required_tools.review, await body())))

    @app.post("/personal/v1/hub/tools/import")
    async def recipe_tool_import():
        return jsonify(envelope(await asyncio.to_thread(hub.required_tools.import_tool, await body())))

    @app.post("/personal/v1/hub/tools/bind")
    async def recipe_tool_bind():
        return jsonify(envelope(await asyncio.to_thread(hub.required_tools.bind, await body())))

    @app.get("/personal/v1/hub/plans/<entity>")
    async def recipe_plan(entity):
        return jsonify(envelope(await asyncio.to_thread(hub.get, entity)))

    @app.get("/personal/v1/hub/plans/<entity>/runs/<run_id>")
    async def recipe_run_status(entity, run_id):
        return jsonify(envelope(await asyncio.to_thread(hub.run_status, entity, run_id)))

    @app.post("/personal/v1/hub/plans/<entity>/<action>")
    async def recipe_action(entity, action):
        if action not in {"install", "approve", "qualify", "run", "diff"}:
            fail("recipe_action_unknown", "Choose a supported recipe action.", 404)
        return jsonify(envelope(await asyncio.to_thread(getattr(hub, action), entity, await body())))
