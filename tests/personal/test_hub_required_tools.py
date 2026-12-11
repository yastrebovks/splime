"""Real signed publication/review boundaries; no Function or model execution."""

import asyncio
import base64
from copy import deepcopy
import io
import json
from pathlib import Path
from uuid import uuid4

import pytest

from spl.personal.hub_export import RecipeExporter
from spl.personal.hub_recipes import HubRecipes
from spl.personal.local_python.service import PythonFailure
from spl.personal.local_service import LocalService
from spl.personal.validation import new_id


ORIGIN = "http://127.0.0.1:15391"
FIXTURE = Path(__file__).with_name("fixtures") / "recipe_regressions" / "object-workflow.json"


def save(python, source, *, name="ledger_pipeline", dependencies=None, function_id=None):
    return python.save(
        {
            "operation_id": str(uuid4()),
            "source": source,
            "filename": "ledger.py",
            "entrypoint": "ledger_pipeline",
            "name": name,
            "dependencies": dependencies or [],
            "provenance": "owner",
            "side_effects": False,
        },
        function_id=function_id,
    )


@pytest.fixture(params=["stdlib", "provided-sdk", "raw-spaces", "adopted-owner", "implicit-effects"])
def published(tmp_path, monkeypatch, request):
    """Publish with actual HTTP handlers, compiler, keys, preflight and bundle."""
    from daemon_server.app import create_app
    from daemon_server.auth import USER_TOKEN_SCOPES, generate_token
    from daemon_server.store import ServerStore

    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(tmp_path / "host"))
    monkeypatch.setenv("SPL_PUBLIC_HUB_ORIGIN", ORIGIN)
    monkeypatch.setenv("SPL_PUBLIC_SIGNING_MODE", "development")
    monkeypatch.delenv("SPL_PUBLIC_SIGNING_PRIVATE_KEY_PATH", raising=False)
    author = LocalService(tmp_path / "author", tuple(new_id() for _ in range(3)), reserve_bytes=0)
    server = ServerStore(tmp_path / "server")
    try:
        original = json.loads(FIXTURE.read_text())
        source = original["source"]
        # Any execution during publication/review/import fails immediately.
        sentinel = "raise RuntimeError('Required tool source must not execute during review')\n"
        if "from __future__ import annotations\n" in source:
            source = source.replace(
                "from __future__ import annotations\n", "from __future__ import annotations\n" + sentinel, 1
            )
        else:
            source = sentinel + source
        from importlib.metadata import version

        dependencies = {
            "stdlib": [],
            "provided-sdk": ["splime==" + version("splime")],
            "raw-spaces": ["HTTPX == 0.28.1"],
            "adopted-owner": ["HTTPX==0.28.1"],
            "implicit-effects": [],
        }[request.param]
        function = save(author.local_python, source, dependencies=dependencies)
        if request.param == "implicit-effects":
            function = author.local_python.save(
                {
                    "operation_id": str(uuid4()),
                    "source": source,
                    "filename": "ledger.py",
                    "entrypoint": "ledger_pipeline",
                    "name": "ledger_pipeline",
                    "dependencies": dependencies,
                    "provenance": "owner",
                }
            )
        if request.param == "adopted-owner":
            external = author.local_python.save(
                {
                    "operation_id": str(uuid4()),
                    "source": source,
                    "filename": "ledger.py",
                    "entrypoint": "ledger_pipeline",
                    "name": "ledger_pipeline",
                    "dependencies": dependencies,
                    "provenance": "external",
                    "side_effects": False,
                }
            )
            function = author.local_python.adopt(
                external["id"],
                {
                    "operation_id": str(uuid4()),
                    "source_digest": external["source_digest"],
                    "confirm_manual_review": True,
                },
            )
        portable = RecipeExporter(HubRecipes(author)).portable_function(function, "ledger", "MIT")["portable_object"]
        profile = (
            {"execution_profile": "current-process-v1"} if request.param in {"raw-spaces", "adopted-owner"} else {}
        )
        server.create_user(user_id="tool-owner", display_name="Required tools owner")
        server.claim_user_handle("tool-owner", "required-tools-owner")
        token = generate_token()
        server.create_token(
            owner_id="tool-owner",
            subject_type="user",
            subject_id="tool-owner",
            name="Required tools fixture",
            scopes=USER_TOKEN_SCOPES,
            raw_token=token,
        )
        headers = {"Authorization": "Bearer " + token}

        async def publish():
            client = create_app(server).test_client()

            async def post(path, body):
                response = await client.post(path, json=body, headers=headers)
                assert response.status_code == 200, (path, await response.get_json())
                return await response.get_json()

            draft = await post(
                "/recipes/dependencies/drafts",
                {"library": "default", "name": "required_ledger", "portable_object": portable, **profile},
            )
            assert draft["preflight"]["eligible"] and not draft["published"] and not draft["executed"]
            active = await post(
                "/objects/" + draft["object_id"] + "/public-activate",
                {"library": "default", "expected_revision": draft["status"]["revision"], "wait": True, **profile},
            )
            dependency = (
                await post(
                    "/recipes/dependencies/resolve", {k: draft[k] for k in ("object_id", "version_id", "library")}
                )
            )["dependency"]
            manifest = deepcopy(original["manifest"])
            manifest["dependencies"] = [{"ref": "ledger", **dependency}]
            manifest["identity"] = (
                await post("/recipes/drafts/identity", {"library": "default", "name": "required_workflow"})
            )["identity"]
            preflight = await post("/recipes/preflight", {"manifest": manifest})
            assert preflight["ready"]
            distribution = await post(
                "/recipes/releases",
                {
                    "operation_id": str(uuid4()),
                    "manifest": manifest,
                    "reviewed_manifest_hash": preflight["manifest_hash"],
                },
            )
            response = await client.get("/public/v1/releases/" + dependency["release_id"] + "/manifest")
            assert response.status_code == 200
            envelope = await response.get_json()
            response = await client.get("/public/v1/releases/" + dependency["release_id"] + "/bundle")
            assert response.status_code == 200
            bundle = await response.get_data()
            signer = server.publication_service._sign(
                {"manifest_hash": envelope["manifest_hash"], "bundle_hash": envelope["bundle_hash"]}
            )
            assert signer["value"] == envelope["signature"]["value"]
            return distribution, envelope, bundle, signer["public_key"]

        distribution, envelope, bundle, public_key = asyncio.run(publish())
        if request.param == "adopted-owner":
            from spl.personal.validation import digest

            expected = digest(
                {"source": source, "dependencies": dependencies, "entrypoint": "ledger_pipeline", "side_effects": False}
            )
            assert distribution["manifest"]["dependencies"][0]["source_digest"] == expected != function["source_digest"]
            assert all(value not in json.dumps(portable) for value in function["reviewed_from"].values())
        else:
            assert function["source_digest"] == distribution["manifest"]["dependencies"][0]["source_digest"]
        author.close()
        author = None

        def publish_next(portable):
            async def run():
                client = create_app(server).test_client()
                response = await client.post(
                    "/recipes/dependencies/drafts",
                    headers=headers,
                    json={"library": "default", "name": "required_ledger", "portable_object": portable, **profile},
                )
                assert response.status_code == 200, await response.get_json()
                draft = await response.get_json()
                assert draft["preflight"]["eligible"]
                response = await client.post(
                    "/objects/" + draft["object_id"] + "/public-activate",
                    headers=headers,
                    json={
                        "library": "default",
                        "expected_revision": draft["status"]["revision"],
                        "wait": True,
                        **profile,
                    },
                )
                assert response.status_code == 200, await response.get_json()
                release = (await response.get_json())["active_release_id"]
                response = await client.get("/public/v1/releases/" + release + "/manifest")
                assert response.status_code == 200
                exact = await response.get_json()
                response = await client.get("/public/v1/releases/" + release + "/bundle")
                assert response.status_code == 200
                return exact, await response.get_data()

            return asyncio.run(run())

        # No author service or author-home reference is supplied to the consumer.
        yield {
            "source": source,
            "function": function,
            "distribution": distribution,
            "envelope": envelope,
            "bundle": bundle,
            "trust": {ORIGIN: {envelope["signature"]["key_id"]: public_key}},
            "server": server,
            "publish_next": publish_next,
        }
    finally:
        if author is not None:
            author.close()
        server.close()


@pytest.fixture
def destination(published, tmp_path, monkeypatch):
    from spl.personal import hub_required_tools as module

    service = LocalService(tmp_path / "destination", tuple(new_id() for _ in range(3)), reserve_bytes=0)
    hub = HubRecipes(service, trusted_keys=published["trust"])
    service.hub_recipes = hub
    monkeypatch.setattr(
        hub, "_hardware", lambda: {"memory": {"total_bytes": 8 << 30, "available_bytes": 4 << 30}, "gpus": []}
    )
    transport = {
        "envelope": deepcopy(published["envelope"]),
        "bundle": published["bundle"],
        "requests": [],
        "verified": 0,
    }
    target = ORIGIN + "/public/v1/releases/" + published["envelope"]["release_id"]

    def get(method, url, **kwargs):
        assert method == "GET" and url == target + "/manifest"
        transport["requests"].append(url)
        return deepcopy(transport["envelope"])

    class Opener:
        def open(self, request, timeout):
            assert request.full_url == target + "/bundle" and timeout == 15
            transport["requests"].append(request.full_url)
            return io.BytesIO(transport["bundle"])

    monkeypatch.setattr(module, "remote_json", get)
    monkeypatch.setattr("urllib.request.build_opener", lambda *handlers: Opener())
    verify = module.verify_public_bundle

    def verified(*args, **kwargs):
        transport["verified"] += 1
        return verify(*args, **kwargs)

    monkeypatch.setattr(module, "verify_public_bundle", verified)
    try:
        yield service, hub, transport
    finally:
        service.close()


def review(hub, published):
    return hub.required_tools.review(
        {"operation_id": str(uuid4()), "distribution": published["distribution"], "dependency_ref": "ledger"}
    )


def import_draft(hub, reviewed, **choice):
    return hub.required_tools.import_tool(
        {"operation_id": str(uuid4()), "review_id": reviewed["id"], "review_digest": reviewed["digest"], **choice}
    )


def adopt_approve(python, draft):
    adopted = python.adopt(
        draft["id"],
        {"operation_id": str(uuid4()), "source_digest": draft["source_digest"], "confirm_manual_review": True},
    )
    return python.approve(adopted["id"], {"operation_id": str(uuid4()), "source_digest": adopted["source_digest"]})


def bind(hub, reviewed, function):
    return hub.required_tools.bind(
        {
            "operation_id": str(uuid4()),
            "review_id": reviewed["id"],
            "review_digest": reviewed["digest"],
            "function_id": function["id"],
        }
    )


def test_signed_review_import_adopt_approve_and_exact_recipe_mapping_create_no_task(published, destination):
    service, hub, transport = destination
    python = service.local_python
    historical = {"id": new_id(), "state": "succeeded", "exit_confirmed": True, "result": {"kept": "history"}}
    python._put("tasks", historical)
    with service.store.transaction() as connection:
        before = [tuple(row) for row in connection.execute("SELECT id,body FROM python_tasks")]
    reviewed = review(hub, published)
    assert transport["verified"] == 1 and len(transport["requests"]) == 2
    assert (
        reviewed["source"]["source"] == published["source"]
        and reviewed["source"]["dependencies"] == published["function"]["dependencies"]
    )
    assert (
        reviewed["source"]["effective_side_effects"] is published["function"]["side_effects"]
        and reviewed["source"]["input_schema"] == published["function"]["input_schema"]
    )
    assert not python.functions.list() and reviewed["executed"] is False
    draft = import_draft(hub, reviewed, choice="create_separate")
    assert draft["state"] == "draft" and draft["provenance"] == "external" and draft["source"] == published["source"]
    with pytest.raises(PythonFailure) as error:
        bind(hub, reviewed, draft)
    assert error.value.code == "recipe_approval_required"
    approved = adopt_approve(python, draft)
    assert approved["reviewed_from"] == draft["function_ref"]
    assert bind(hub, reviewed, approved)["approved"] is True
    plan = hub.preview(
        {
            "operation_id": str(uuid4()),
            "distribution": published["distribution"],
            "variant_id": "stdlib",
            "bindings": {"functions": {"ledger": approved["id"]}, "models": {}},
        }
    )
    assert (
        not plan["missing"] and not plan["derived"] and plan["bindings"]["functions"]["ledger"]["id"] == approved["id"]
    )
    with service.store.transaction() as connection:
        assert [tuple(row) for row in connection.execute("SELECT id,body FROM python_tasks")] == before


def test_review_cache_survives_new_controller_and_reimport_requires_explicit_exact_choice(
    published, destination, monkeypatch
):
    service, hub, transport = destination
    request = {"operation_id": str(uuid4()), "distribution": published["distribution"], "dependency_ref": "ledger"}
    reviewed = hub.required_tools.review(request)
    draft = import_draft(hub, reviewed, choice="create_separate")
    count = len(service.local_python.functions.list(all_versions=True))
    calls = len(transport["requests"])
    home = service.store.home
    ids = (service.store.installation_id, service.store.project_id, service.store.owner_id)
    service.close()
    restored = LocalService(home, ids, reserve_bytes=0)
    try:
        reloaded = HubRecipes(restored, trusted_keys=published["trust"])
        same = reloaded.required_tools.review(request)
        assert (
            same["id"] == reviewed["id"]
            and same["digest"] == reviewed["digest"]
            and len(transport["requests"]) == calls
        )
        assert draft["id"] in {candidate["id"] for candidate in same["exact_candidates"]}
        reused = import_draft(reloaded, same, choice="reuse_exact", function_id=draft["id"])
        assert reused["id"] == draft["id"] and len(restored.local_python.functions.list(all_versions=True)) == count
        assert transport["verified"] >= 3
    finally:
        restored.close()


def test_conflicting_user_draft_is_preserved_and_cannot_be_reused_silently(published, destination):
    service, hub, _ = destination
    python = service.local_python
    conflict = save(python, published["source"].replace("'USD'", "'EUR'"), name="required_ledger")
    # Change even if the fixture's spelling of USD changes.
    if conflict["source"] == published["source"]:
        conflict = save(python, published["source"] + "\n# private local edit\n", name="required_ledger")
    reviewed = review(hub, published)
    assert conflict["id"] in {row["id"] for row in reviewed["conflicts"]}
    before = deepcopy(python.functions.get(conflict["id"]))
    with pytest.raises(PythonFailure) as error:
        import_draft(hub, reviewed, choice="reuse_exact", function_id=conflict["id"])
    assert error.value.code == "recipe_tool_changed"
    separate = import_draft(hub, reviewed, choice="create_separate")
    assert separate["function_id"] != conflict["function_id"] and python.functions.get(conflict["id"]) == before


@pytest.mark.parametrize("damage", ["signature", "bundle", "release", "source_digest"])
def test_changed_signed_dependency_never_creates_local_code(published, destination, damage):
    service, hub, transport = destination
    distribution = deepcopy(published["distribution"])
    if damage == "signature":
        transport["envelope"]["signature"]["value"] = base64.b64encode(bytes(64)).decode()
    elif damage == "bundle":
        transport["bundle"] = transport["bundle"][:-1] + bytes([transport["bundle"][-1] ^ 1])
    elif damage == "release":
        transport["envelope"]["release_id"] = "different-release"
    else:
        # The recipe itself must stay signed; test the signed source-facts seam
        # after the actual bundle's full cryptographic verification succeeds.
        dependency = deepcopy(distribution["manifest"]["dependencies"][0])
        dependency["source_digest"] = "f" * 64
        with pytest.raises(PythonFailure) as error:
            hub.required_tools._snapshot(transport["envelope"], transport["bundle"], dependency)
        assert error.value.code == "recipe_tool_source_unsupported"
        assert not service.local_python.functions.list()
        return
    with pytest.raises(PythonFailure) as error:
        review(hub, published)
    assert error.value.code in {"recipe_tool_changed", "recipe_tool_integrity_invalid"}
    assert not service.local_python.functions.list()


def test_revoked_approval_and_changed_local_version_cannot_be_bound(published, destination):
    service, hub, _ = destination
    python = service.local_python
    reviewed = review(hub, published)
    draft = import_draft(hub, reviewed, choice="create_separate")
    approved = adopt_approve(python, draft)
    assert bind(hub, reviewed, approved)["approved"]
    python.revoke(approved["id"], {"operation_id": str(uuid4()), "source_digest": approved["source_digest"]})
    with pytest.raises(PythonFailure) as error:
        bind(hub, reviewed, approved)
    assert error.value.code == "recipe_approval_required"
    changed = save(
        python, published["source"] + "\n# changed dependency version\n", function_id=approved["function_id"]
    )
    with pytest.raises(PythonFailure) as error:
        bind(hub, reviewed, changed)
    assert error.value.code == "recipe_tool_changed"


def test_new_real_public_release_does_not_replace_an_exact_pinned_tool_or_user_draft(published, destination):
    service, hub, transport = destination
    python = service.local_python
    reviewed = review(hub, published)
    changed = save(
        python,
        published["source"] + "\n# independently published version two\n",
        dependencies=published["function"]["dependencies"],
    )
    next_portable = RecipeExporter(hub).portable_function(changed, "ledger", "MIT")["portable_object"]
    next_envelope, next_bundle = published["publish_next"](next_portable)
    assert next_envelope["release_id"] != published["envelope"]["release_id"]
    assert next_envelope["manifest"]["version"] == published["envelope"]["manifest"]["version"] + 1
    before = deepcopy(python.functions.list(all_versions=True))
    transport.update(envelope=next_envelope, bundle=next_bundle)
    with pytest.raises(PythonFailure) as error:
        review(hub, published)
    assert error.value.code == "recipe_tool_changed"
    assert python.functions.list(all_versions=True) == before
    # The separately cached, previously verified exact older release remains
    # available for an explicit import; no silent upgrade is inferred.
    imported = import_draft(hub, reviewed, choice="create_separate")
    assert imported["source"] == published["source"] and imported["source"] != changed["source"]


def test_separate_server_object_ids_resolve_by_signed_source_and_reexport_public_pin(
    published, destination, monkeypatch
):
    service, hub, transport = destination
    python = service.local_python
    reviewed = review(hub, published)
    draft = import_draft(hub, reviewed, choice="create_separate")
    approved = adopt_approve(python, draft)
    assert approved["function_ref"]["version_id"] != published["envelope"]["manifest"]["version_id"]
    target = ORIGIN + "/public/v1/releases/" + published["envelope"]["release_id"] + "/manifest"

    def metadata(method, url, **kwargs):
        assert method == "GET" and url == target
        return deepcopy(published["envelope"])

    monkeypatch.setattr("spl.personal.hub_recipes.remote_json", metadata)
    exporter = RecipeExporter(hub)
    selected = exporter.lookup_dependency(
        {"function_id": approved["id"], "origin": ORIGIN, "release_id": published["envelope"]["release_id"]}
    )
    expected = {
        key: value for key, value in published["distribution"]["manifest"]["dependencies"][0].items() if key != "ref"
    }
    assert selected["dependency"] == expected and selected["signature_verified"]
    assert exporter._candidates(approved) == [expected]
    manifest = published["distribution"]["manifest"]
    from spl.personal.hub_recipes import fields

    config = {
        "kind": "workflow",
        "fields": fields(manifest["recipe"]["input_schema"]),
        "steps": [
            {**{key: value for key, value in step.items() if key != "ref"}, "entity": approved["id"]}
            for step in manifest["recipe"]["steps"]
        ],
        "budgets": {"seconds": 60, "tokens": 1024, "calls": 3},
    }
    saved = service.studio.save({"name": "Reexport exact public source", "config": config})
    result = exporter.prepare(
        {
            "source": {"kind": "workflow", "id": saved["id"]},
            "identity": {"owner": "@owner", "library": "default", "name": "public_reexport"},
            "metadata": {
                "title": "Exact public source",
                "summary": "Preserve the separately reviewed public source.",
                "recipe_license": "MIT",
                "code_license": "MIT",
            },
        }
    )
    assert result["state"] == "review"
    dependency = result["manifest"]["dependencies"][0]
    assert {key: value for key, value in dependency.items() if key != "ref"} == expected
    assert approved["source_digest"] != expected["source_digest"]
    assert not python.list("tasks") and not service.studio.history()
