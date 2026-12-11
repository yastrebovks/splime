"""Targeted portable import: strict trust, native drafts, exact review and pins."""

from copy import deepcopy
from importlib.resources import files
import json
from pathlib import Path
from uuid import uuid4

import pytest
from spl.recipe_contract import RecipeError, checked_manifest, verify_distribution
from spl.personal.hub_recipes import HubRecipes, peak_memory
from spl.personal.local_python.service import PythonFailure
from .test_local_python import python_service as python_service


def fixture_manifest(name="scoring-report"):
    return json.loads(files("spl.personal").joinpath("recipe_fixtures", name + ".json").read_text())


def ready_hub(python, monkeypatch):
    service = python.service
    hub = HubRecipes(service)
    service.hub_recipes = hub
    source = files("spl.personal").joinpath("recipe_fixtures", "case7_tools.py").read_text()
    mapping = {}
    for entry in ("validate_scoring_csv", "calculate_scoring_metrics"):
        f = python.save(
            {
                "operation_id": str(uuid4()),
                "source": source,
                "filename": "case7_tools.py",
                "entrypoint": entry,
                "name": entry,
                "dependencies": [],
                "provenance": "owner",
                "side_effects": False,
            }
        )
        f = python.approve(f["id"], {"operation_id": str(uuid4()), "source_digest": f["source_digest"]})
        mapping[entry] = f["id"]
    original = service.local_ai.model
    monkeypatch.setattr(service.local_ai, "model", lambda profile: {**original(profile), "state": "ready"})
    # This unit scenario starts without any prior exact observation; live
    # acceptance separately proves supported shared-measurement reuse.
    monkeypatch.setattr(service.local_ai.qualifications, "summary", lambda *args, **kwargs: None)
    monkeypatch.setattr(service.local_ai.qualifications, "pending", lambda profile: None)
    return hub, {"models": {"main": "qwen3.6-35b-a3b"}, "functions": mapping}


def test_schema_preserves_legacy_and_rejects_cycles_mutable_identity_and_bad_binding():
    m = fixture_manifest()
    assert checked_manifest(m)["recipe"]["kind"] == "workflow"
    for change, code in [
        (lambda v: v["recipe"]["edges"].append({"from": "report", "to": "validate"}), "recipe_cycle"),
        (lambda v: v["models"][0]["artifacts"][0].update(upstream_revision="main"), "recipe_revision_mutable"),
        (
            lambda v: v["recipe"]["steps"][1]["bindings"].update(
                csv_text={"step": {"id": "validate", "output": "result"}}
            ),
            "recipe_binding_type",
        ),
        (lambda v: v.update(local_profile_id="private"), "recipe_schema_invalid"),
    ]:
        bad = deepcopy(m)
        change(bad)
        with pytest.raises(RecipeError) as e:
            checked_manifest(bad)
        assert e.value.code == code


def test_preview_is_configuration_only_and_trust_is_external(python_service, monkeypatch):
    hub, mapping = ready_hub(python_service, monkeypatch)
    dist = hub.fixtures[1]["distribution"]
    before = len(python_service.service.agents.list())
    with pytest.raises(RecipeError) as e:
        verify_distribution(dist, {})
    assert e.value.code == "recipe_trust_required"
    body = {"operation_id": str(uuid4()), "distribution": dist, "variant_id": "balanced", "bindings": mapping}
    p = hub.preview(body)
    assert hub.preview(body)["id"] == p["id"]
    assert p["state"] == "preview"
    assert p["allowed_actions"] == ["diff", "install"]
    assert not p["installed"]["agent_ids"] and len(python_service.service.agents.list()) == before
    with pytest.raises(PythonFailure) as e:
        hub.preview({**body, "allow_derived": True})
    assert e.value.code == "idempotency_conflict"


def test_install_creates_native_drafts_approval_exact_permissions_and_identity(python_service, monkeypatch):
    hub, mapping = ready_hub(python_service, monkeypatch)
    p = hub.preview(
        {
            "operation_id": str(uuid4()),
            "distribution": hub.fixtures[1]["distribution"],
            "variant_id": "balanced",
            "bindings": mapping,
        }
    )
    request = {"operation_id": str(uuid4()), "plan_digest": p["plan_digest"]}
    p = hub.install(p["id"], request)
    assert hub.install(p["id"], request)["installed"] == p["installed"]
    assert p["state"] == "drafts" and "approve" in p["allowed_actions"] and p["installed"]["preset_id"]
    a = python_service.service.agents.get(p["installed"]["agent_ids"]["analyst"])
    assert a["state"] == "draft"
    assert a["definition"]["model_settings"]["context_tokens"] == 16384
    assert a["hub_origin"]["release_id"] == p["origin"]["release_id"] and not a["hub_origin"]["customized"]
    review = {
        "operation_id": str(uuid4()),
        "plan_digest": p["plan_digest"],
        "definition_digests": {"analyst": a["definition_digest"]},
        "reviewed_permission_ids": [],
    }
    with pytest.raises(PythonFailure) as e:
        hub.approve(p["id"], review)
    assert (
        e.value.code == "recipe_permissions_review_required"
        and python_service.service.agents.get(a["id"])["state"] == "draft"
    )
    review["reviewed_permission_ids"] = [v["id"] for v in p["permissions"]]
    p = hub.approve(p["id"], review)
    assert p["state"] == "approved" and "qualify" in p["allowed_actions"] and "run" not in p["allowed_actions"]
    changed = deepcopy(a["definition"])
    changed["instructions"] += " New local draft."
    derived = python_service.service.agents.publish(
        {"operation_id": str(uuid4()), "agent_id": a["id"], "definition": changed}
    )
    assert derived["hub_origin"]["customized"]
    assert python_service.service.agents.get(a["id"])["state"] == "approved"
    assert hub.diff(p["id"], {"distribution": p["distribution"]})["actions"] == ["keep_current", "install_alongside"]


def test_exact_model_mismatch_requires_explicit_derivation_and_never_fallback(python_service, monkeypatch):
    hub, mapping = ready_hub(python_service, monkeypatch)
    mapping["models"]["main"] = "qwen3.5-0.8b"
    b = {
        "operation_id": str(uuid4()),
        "distribution": hub.fixtures[0]["distribution"],
        "variant_id": "balanced",
        "bindings": mapping,
    }
    with pytest.raises(PythonFailure) as e:
        hub.preview(b)
    assert e.value.code == "recipe_model_mismatch"
    p = hub.preview({**b, "operation_id": str(uuid4()), "allow_derived": True})
    assert p["origin"]["customized"] and p["bindings"]["models"]["main"]["id"] == "qwen3.5-0.8b"


def test_serial_workflow_peak_unified_pool_and_unknown_are_independent():
    m = fixture_manifest()
    v = m["variants"][0]
    h = {
        "memory": {"total_bytes": 128 << 30, "available_bytes": 80 << 30},
        "gpus": [{"unified_memory": True, "memory_bytes": 128 << 30}],
    }
    one = peak_memory(m, v, h)
    assert one["unified_memory_counted_once"] and one["physical_capacity_bytes"] == 128 << 30
    m["recipe"]["steps"] *= 10
    assert peak_memory(m, v, h)["required_bytes"] == one["required_bytes"]
    assert peak_memory(m, v, {})["status"] == "unknown"
    h["memory"]["available_bytes"] = 1
    assert peak_memory(m, v, h)["status"] == "soft_pressure"


def test_native_agent_configuration_and_workflow_json_binding_are_pinned(python_service, monkeypatch):
    hub, mapping = ready_hub(python_service, monkeypatch)
    p = hub.preview(
        {
            "operation_id": str(uuid4()),
            "distribution": hub.fixtures[1]["distribution"],
            "variant_id": "balanced",
            "bindings": mapping,
        }
    )
    p = hub.install(p["id"], {"operation_id": str(uuid4()), "plan_digest": p["plan_digest"]})
    a = python_service.service.agents.get(p["installed"]["agent_ids"]["analyst"])
    python_service.service.agents.approval(
        a["id"], {"operation_id": str(uuid4()), "definition_digest": a["definition_digest"]}
    )
    pin = python_service.service.agents._pin(python_service.service.agents.get(a["id"]))
    run = python_service.service.agents._new_run(pin, "Task", caller={"kind": "owner"})
    assert run["requested_model_configuration"] == {"context_tokens": 16384, "run_on": "auto", "gpu_layers": -1}
    preset = python_service.service.studio.get(p["installed"]["preset_id"])
    assert preset["config"]["steps"][-1]["bindings"]["metrics"]["step"]["output"] == "json_text"
    assert preset["hub_origin"]["release_id"] == p["origin"]["release_id"]


def test_lost_run_receipt_recovers_native_acceptance_without_replay_or_new_model(python_service, monkeypatch):
    hub, mapping = ready_hub(python_service, monkeypatch)
    s = python_service.service
    p = hub.preview(
        {
            "operation_id": str(uuid4()),
            "distribution": hub.fixtures[0]["distribution"],
            "variant_id": "balanced",
            "bindings": mapping,
        }
    )
    p = hub.install(p["id"], {"operation_id": str(uuid4()), "plan_digest": p["plan_digest"]})
    a = s.agents.get(p["installed"]["agent_ids"]["analyst"])
    p = hub.approve(
        p["id"],
        {
            "operation_id": str(uuid4()),
            "plan_digest": p["plan_digest"],
            "definition_digests": {"analyst": a["definition_digest"]},
            "reviewed_permission_ids": [r["id"] for r in p["permissions"]],
        },
    )
    monkeypatch.setattr(
        s.local_ai.qualifications,
        "summary",
        lambda *a, **kw: {
            "id": "controlled-qualification",
            "state": "succeeded",
            "end_confirmed": True,
            "stale": False,
        },
    )
    dispatched = []
    monkeypatch.setattr(s.agents, "_launch", lambda entity: dispatched.append(entity))
    original = hub._save_action

    def crash(*args, **kwargs):
        raise OSError("Controlled crash after native acceptance")

    monkeypatch.setattr(hub, "_save_action", crash)
    body = {
        "operation_id": str(uuid4()),
        "inputs": {"csv_text": "default,p_baseline,p_candidate\n0,0.1,0.2\n1,0.9,0.8", "question": "Explain."},
    }
    with pytest.raises(OSError):
        hub.run(p["id"], body)
    assert len(dispatched) == 1
    monkeypatch.setattr(hub, "_save_action", original)
    live_profile = s.local_ai.profile
    monkeypatch.setattr(
        s.local_ai, "profile", lambda entity: {**live_profile(entity), "revision": "changed-after-acceptance"}
    )
    recovered = hub.run(p["id"], body)
    assert recovered["id"] == dispatched[0] and len(dispatched) == 1
    assert recovered["model_revision"] != s.local_ai.profile(recovered["model_profile"])["revision"]
    assert hub.run(p["id"], body)["id"] == recovered["id"]


def test_accepted_qualification_pending_precedes_old_success_and_preserves_job(python_service, monkeypatch):
    hub, mapping = ready_hub(python_service, monkeypatch)
    s = python_service.service
    p = hub.preview(
        {
            "operation_id": str(uuid4()),
            "distribution": hub.fixtures[0]["distribution"],
            "variant_id": "balanced",
            "bindings": mapping,
        }
    )
    p = hub.install(p["id"], {"operation_id": str(uuid4()), "plan_digest": p["plan_digest"]})
    a = s.agents.get(p["installed"]["agent_ids"]["analyst"])
    p = hub.approve(
        p["id"],
        {
            "operation_id": str(uuid4()),
            "plan_digest": p["plan_digest"],
            "definition_digests": {"analyst": a["definition_digest"]},
            "reviewed_permission_ids": [v["id"] for v in p["permissions"]],
        },
    )
    pending = {"id": "accepted-new-measurement", "state": "queued", "end_confirmed": False, "status": None}
    monkeypatch.setattr(s.local_ai.qualifications, "pending", lambda profile: deepcopy(pending))
    monkeypatch.setattr(
        s.local_ai.qualifications,
        "summary",
        lambda *a, **kw: {"id": "old-measurement", "state": "succeeded", "end_confirmed": True, "stale": True},
    )
    p = hub.get(p["id"])
    assert p["state"] == "qualifying" and p["qualified"][0]["id"] == "accepted-new-measurement"
    assert "qualify" not in p["allowed_actions"] and "run" not in p["allowed_actions"]


def test_immutable_update_installs_alongside_and_preserves_local_edits_runs_and_schedule(python_service, monkeypatch):
    """Exercise the real import/native storage path without starting inference."""
    import base64
    from datetime import UTC, datetime, timedelta
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from spl.recipe_contract import sha
    from spl.personal.validation import new_id, digest

    hub, mapping = ready_hub(python_service, monkeypatch)
    s = python_service.service
    # Keep the actual scheduler fence for schedule persistence, with no worker
    # thread to dispatch the accepted Studio roots during this storage test.
    s.scheduler.close()
    assert s.scheduler.acquire()
    monkeypatch.setattr(
        s.local_ai.qualifications,
        "summary",
        lambda *args, **kwargs: {
            "id": "controlled-exact-observation",
            "state": "succeeded",
            "end_confirmed": True,
            "stale": False,
        },
    )

    def install(distribution):
        p = hub.preview(
            {"operation_id": str(uuid4()), "distribution": distribution, "variant_id": "balanced", "bindings": mapping}
        )
        return hub.install(p["id"], {"operation_id": str(uuid4()), "plan_digest": p["plan_digest"]})

    def approve(p):
        return hub.approve(
            p["id"],
            {
                "operation_id": str(uuid4()),
                "plan_digest": p["plan_digest"],
                "definition_digests": {ref: a["definition_digest"] for ref, a in p["definitions"].items()},
                "reviewed_permission_ids": [v["id"] for v in p["permissions"]],
            },
        )

    original = hub.fixtures[1]["distribution"]
    old = approve(install(original))
    assert old["state"] == "ready"
    inputs = {
        "csv_text": "default,p_baseline,p_candidate\n0,0.1,0.2\n1,0.9,0.8\n",
        "question": "Explain the calculated evidence.",
    }
    old_body = {"operation_id": new_id(), "inputs": inputs}
    accepted = hub.run(old["id"], old_body)
    saved_run = deepcopy(s.studio.run(accepted["id"]))
    assert saved_run["state"] == "queued"
    preset_id = old["installed"]["preset_id"]
    old_agent_id = old["installed"]["agent_ids"]["analyst"]
    old_agent = s.agents.get(old_agent_id)
    old_card = s.studio.get(preset_id)
    now = datetime.now(UTC)
    when = now + timedelta(days=1)
    schedule = s.native_schedules.save(
        {
            "operation_id": new_id(),
            "kind": "preset",
            "entity": preset_id,
            "preset_version": 1,
            "inputs": inputs,
            "timeout": 300,
            "consent": True,
            "expires_at": (now + timedelta(days=2)).isoformat(),
            "calendar": {
                "kind": "once",
                "timezone": "UTC",
                "local_date": when.date().isoformat(),
                "local_time": when.strftime("%H:%M"),
            },
        }
    )
    saved_schedule = deepcopy(schedule)
    assert schedule["snapshot"]["plan"]["version"] == 1
    edited = deepcopy(old_agent["definition"])
    edited["instructions"] += " Preserve this local Agent draft."
    local_agent = s.agents.publish({"operation_id": str(uuid4()), "agent_id": old_agent_id, "definition": edited})
    local_config = deepcopy(old_card["config"])
    local_config["steps"][-1]["prompt"] = "Local report presentation. " + local_config["steps"][-1]["prompt"]
    local_card = s.studio.save(
        {
            "id": preset_id,
            "operation_id": new_id(),
            "expected_revision": old_card["revision"],
            "name": "My local scoring report",
            "config": local_config,
        }
    )
    assert local_card["selected_version"] == 2 and local_card["hub_origin"]["customized"]
    draft = s.studio.draft(
        preset_id,
        {"expected_revision": 0, "value": {"editor": local_card, "inputs": inputs, "unsaved_note": "keep this draft"}},
    )
    # A new signed immutable public release, with changed executable recipe
    # content; it is never reconstructed from a currently installed profile.
    updated = deepcopy(original)
    m = updated["manifest"]
    m["identity"].update(release_id=str(uuid4()), version_id=str(uuid4()), version=2)
    m["recipe"]["agents"][0]["instructions"] += " Explain the declared method before its limitations."
    updated["release_id"] = m["identity"]["release_id"]
    updated["manifest_hash"] = sha(m)
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(hub._read("hub-fixture-signing")["key"]))
    updated["signature"]["value"] = base64.b64encode(
        key.sign((updated["manifest_hash"] + ":" + updated["bundle_hash"]).encode())
    ).decode()
    comparison = hub.diff(old["id"], {"distribution": updated})
    assert comparison["source_release"]["version"] == 1 and comparison["target_release"]["version"] == 2
    assert [c["field"] for c in comparison["changes"]] == ["recipe"]
    assert comparison["actions"] == ["keep_current", "install_alongside"] and comparison["local_edits_preserved"]
    new = install(updated)
    assert new["state"] == "drafts" and "approve" in new["allowed_actions"]
    assert new["installed"]["preset_id"] != preset_id and new["installed"]["agent_ids"]["analyst"] != old_agent_id
    assert new["origin"]["release_id"] != old["origin"]["release_id"] and new["origin"]["version"] == 2
    # Importing the update has no authority to replace an owner's local work.
    assert (
        s.agents.get(local_agent["id"])["definition"] == edited and s.agents.get(local_agent["id"])["state"] == "draft"
    )
    assert s.studio.get(preset_id)["config"] == local_config and s.studio.draft(preset_id) == draft
    assert s.studio.run(accepted["id"]) == saved_run
    assert s.native_schedules.list()[0]["snapshot"] == saved_schedule["snapshot"]
    assert s.native_schedules.list()[0]["snapshot_digest"] == saved_schedule["snapshot_digest"]
    s.studio.verify_snapshot(saved_schedule["snapshot"]["plan"])
    # Selecting the installed v1 explicitly still resolves v1 and its exact
    # approved Agent, even with a local v2 card and a newly imported release.
    assert s.studio.get(preset_id, 1)["config"] == old_card["config"]
    again = hub.run(old["id"], {"operation_id": new_id(), "inputs": inputs})
    assert again["snapshot"]["version"] == 1 and again["snapshot"]["config"] == old_card["config"]
    assert again["snapshot"]["hub_origin"]["release_id"] == old["origin"]["release_id"]
    assert (
        next(d for d in again["snapshot"]["dependencies"] if d["kind"] == "agent")["pinned"]["agent_ref"]
        == old_agent["agent_ref"]
    )
    assert hub.run(old["id"], old_body)["id"] == accepted["id"]  # no replay of effects
    new = approve(new)
    new_run = hub.run(new["id"], {"operation_id": new_id(), "inputs": inputs})
    assert new_run["snapshot"]["hub_origin"]["release_id"] == updated["release_id"]
    assert new_run["snapshot"]["config"]["steps"][-1]["entity"] == new["installed"]["agent_ids"]["analyst"]
    assert digest(s.studio.run(accepted["id"])["snapshot"]) == digest(saved_run["snapshot"])
    assert s.studio.get(preset_id)["config"] == local_config and s.studio.draft(preset_id) == draft


def test_owner_origin_trust_is_separate_from_downloaded_key_and_official_pin(python_service):
    hub = HubRecipes(python_service.service)
    fixture = hub.fixtures[0]["distribution"]
    key_id = fixture["signature"]["key_id"]
    key = hub.fixture_trust[fixture["origin"]][key_id]
    body = {
        "operation_id": str(uuid4()),
        "origin": "http://127.0.0.1:44444",
        "key_id": key_id,
        "public_key": key,
        "reviewed_fingerprint": "not-reviewed",
    }
    with pytest.raises(PythonFailure) as e:
        hub.trust(body)
    assert e.value.code == "recipe_trust_review_required"
    body["reviewed_fingerprint"] = key_id
    value = hub.trust(body)
    assert hub.trust(body) == value
    assert value["origins"][body["origin"]][key_id] == key
    with pytest.raises(PythonFailure) as e:
        hub.trust({**body, "operation_id": str(uuid4()), "origin": "https://splime.io"})
    assert e.value.code == "recipe_official_trust_pinned"


def test_old_hub_keeps_function_adapter_projection_and_offline_cache(python_service):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from urllib.parse import urlsplit, parse_qs

    seen = []
    entries = [
        {
            "subject": {"id": "function-id"},
            "identity": {"entry_type": "object", "name": "calculate", "owner": "@author", "library": "tools"},
            "description": "Calculate supplied values.",
            "page_url": "/@author/tools/calculate",
        },
        {
            "subject": {"id": "adapter-id"},
            "identity": {"entry_type": "library_adapter", "name": "csv", "owner": "@author", "library": "tools"},
            "description": "Decode CSV.",
            "page_url": "/@author/tools/csv",
        },
    ]

    class OldHub(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen.append(self.path)
            if urlsplit(self.path).path == "/public/v1/catalog/search":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"items": entries}).encode())
            else:
                self.send_response(404)
                self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), OldHub)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    target = "http://127.0.0.1:" + str(server.server_port)
    hub = HubRecipes(python_service.service, fixtures=[])
    try:
        result = hub.catalog(target, "scoring")
        assert result["source"]["status"] == "unsupported"
        assert [item["kind"] for item in result["legacy_items"]] == ["function", "adapter"]
        assert all(item["canonical_url"].startswith(target + "/@author/") for item in result["legacy_items"])
        assert set(parse_qs(urlsplit(seen[0]).query)) == {"query", "limit"}
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    cached = hub.catalog(target, "scoring")
    assert cached["source"]["status"] == "offline_cached" and cached["legacy_items"] == result["legacy_items"]


def test_remote_catalog_release_handoff_need_no_optional_http_client_and_bound_transport(python_service, monkeypatch):
    import builtins
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from urllib.error import HTTPError
    from urllib.parse import urlsplit
    from spl.personal.hub_recipes import remote_json

    source = HubRecipes(python_service.service)
    envelope = deepcopy(source.fixtures[0]["distribution"])
    seen = []
    posts = []

    class Hub(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, value):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(value).encode())

        def do_GET(self):
            path = urlsplit(self.path).path
            seen.append(path)
            if path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/never-follow")
                self.end_headers()
            elif path == "/oversized":
                self.reply({"data": "x" * 200})
            elif path == "/public/v1/catalog/search":
                self.reply(
                    {
                        "items": [
                            {
                                "subject": {"id": "native-function"},
                                "identity": {"entry_type": "object", "name": "portable"},
                                "page_url": "/@author/tools/portable",
                            }
                        ]
                    }
                )
            elif path == "/public/v2/recipes/capabilities":
                self.reply({"capabilities": ["spl.public.recipes.v1"]})
            elif path == "/public/v2/recipes":
                self.reply(
                    {
                        "schema": "spl.public_recipe_catalog.v1",
                        "items": [{"release_id": envelope["release_id"], "title": "Signed recipe"}],
                    }
                )
            elif path == "/public/v2/recipes/" + envelope["release_id"]:
                self.reply(envelope)
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            posts.append({"path": self.path, "body": body})
            assert set(body) == {"nonce", "session_id"}
            self.reply(envelope)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Hub)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    target = "http://127.0.0.1:" + str(server.server_port)
    envelope["origin"] = target
    hub = HubRecipes(
        python_service.service, trusted_keys={target: source.fixture_trust["http://127.0.0.1"]}, fixtures=[]
    )
    original_import = builtins.__import__

    def without_optional_clients(name, *args, **kwargs):
        if name.split(".")[0] in {"httpx", "requests"}:
            raise ModuleNotFoundError("Optional HTTP client unavailable in the normal SDK environment.")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_optional_clients)
    try:
        index = hub.catalog(target, "ordinary task")
        assert index["source"]["status"] == "available" and len(index["legacy_items"]) == 1 and len(index["items"]) == 1
        assert hub.release(target, envelope["release_id"]) == envelope
        body = {
            "operation_id": str(uuid4()),
            "origin": target,
            "release_id": envelope["release_id"],
            "nonce": "public-handoff-reference",
        }
        result = hub.handoff(body)
        assert result["preview_only"] and not result["grants_execution"] and result["distribution"] == envelope
        assert hub.handoff(body) == result and len(posts) == 1
        with pytest.raises(HTTPError) as redirect:
            remote_json("GET", target + "/redirect", limit=128)
        assert redirect.value.code == 302 and "/never-follow" not in seen
        with pytest.raises(PythonFailure) as oversized:
            remote_json("GET", target + "/oversized", limit=64)
        assert oversized.value.code == "hub_response_too_large"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_handoff_lost_ack_and_reload_reuse_durable_home_session_without_drafts(python_service):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    source = HubRecipes(python_service.service)
    envelope = deepcopy(source.fixtures[0]["distribution"])
    posts = []

    class Hub(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, value, status=200):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(value).encode())

        def do_GET(self):
            self.reply({"capabilities": ["spl.public.recipes.v1"]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            posts.append(body)
            assert set(body) == {"nonce", "session_id"}
            if body["session_id"] != posts[0]["session_id"]:
                return self.reply({"error": "Already consumed by another session"}, 400)
            if len(posts) == 1:
                # The remote Hub accepted this one-session nonce, but its ACK
                # never arrived. A new controller/UI operation must reuse it.
                self.close_connection = True
                return
            self.reply(envelope)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Hub)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    target = "http://127.0.0.1:" + str(server.server_port)
    envelope["origin"] = target
    trust = {target: source.fixture_trust["http://127.0.0.1"]}
    service = python_service.service

    def controller():
        return HubRecipes(service, trusted_keys=trust, fixtures=[])

    before = (
        len(service.agents.list()),
        service.store._conn.execute("SELECT count(*) FROM experience WHERE id LIKE 'studio-preset/%'").fetchone()[0],
    )
    first = {
        "operation_id": str(uuid4()),
        "origin": target,
        "release_id": envelope["release_id"],
        "nonce": "same-public-review-file",
    }
    try:
        with pytest.raises(PythonFailure) as error:
            controller().handoff(first)
        assert error.value.code == "recipe_handoff_unavailable"
        # Recreate the consumer and emulate a page reload with a fresh UI ID.
        second = {**first, "operation_id": str(uuid4())}
        result = controller().handoff(second)
        assert result["operation_id"] == first["operation_id"] and result["distribution"] == envelope
        assert result["preview_only"] and result["grants_execution"] is False
        assert len(posts) == 2 and posts[0]["session_id"] == posts[1]["session_id"] == first["operation_id"]
        assert controller().handoff({**first, "operation_id": str(uuid4())}) == result and len(posts) == 2
        with pytest.raises(PythonFailure) as conflict:
            controller().handoff({**second, "nonce": "different-review-file"})
        assert conflict.value.code == "idempotency_conflict"
        after = (
            len(service.agents.list()),
            service.store._conn.execute("SELECT count(*) FROM experience WHERE id LIKE 'studio-preset/%'").fetchone()[
                0
            ],
        )
        assert after == before
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
