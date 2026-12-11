from copy import deepcopy
from uuid import uuid4
from .test_local_python import python_service as python_service, source
from .test_agents import publish, approve
from spl.personal.model_details import details


def test_detail_lists_real_approved_versions_agents_chats_and_shared_files(python_service, monkeypatch):
    p = python_service
    s = p.service
    profile = s.local_ai.profile("qwen3.5-4b")
    fn = p.save(source(model_access={"profiles": ["qwen3.5-4b"], "calls": 1, "tokens": 512}))
    fn = p.approve(fn["id"], {"operation_id": str(uuid4()), "source_digest": fn["source_digest"]})
    draft = p.save(
        source(name="Unapproved draft", model_access={"profiles": ["qwen3.5-4b"], "calls": 1, "tokens": 512})
    )
    agent = approve(s, publish(s))
    monkeypatch.setattr(s.local_ai, "model", lambda id: {"state": "ready", "hash_verified": True})
    chat = s.chats.create({"backend": "local", "model": "qwen3.5-4b"})
    view = details(s, profile)
    links = {r["url"] for r in view["used_by"]}
    assert {"#function/" + fn["id"], "#agent/" + agent["id"], "#chat/" + chat["id"]} <= links
    assert "#function/" + draft["id"] not in links
    p.revoke(fn["id"], {"operation_id": str(uuid4()), "source_digest": fn["source_digest"]})
    assert "#function/" + fn["id"] not in {r["url"] for r in details(s, profile)["used_by"]}
    shared = deepcopy(profile)
    shared["id"] = "shared-profile"
    monkeypatch.setattr(s.local_ai, "all_profiles", lambda: [profile, shared])
    assert details(s, profile)["components"][0]["shared_with"] == [{"id": "shared-profile", "title": profile["title"]}]


def test_catalog_uses_one_snapshot_for_ready_cards_and_search_model_options(python_service, monkeypatch):
    s = python_service.service
    profile = {**s.local_ai.profile("qwen3-embedding-0.6b"), "state": "ready"}
    reads = []

    def catalog(**kwargs):
        reads.append(True)
        return {"digest": "fresh", "profiles": [profile]}

    monkeypatch.setattr(s.local_ai, "catalog", catalog)
    monkeypatch.setattr(
        s.search,
        "_index",
        lambda: (_ for _ in ()).throw(AssertionError("Catalog mixed a stale palette readiness snapshot")),
    )
    result = s.search.catalog({"task": "text.embed"})
    assert len(reads) == 1 and result["profiles"][0]["state"] == "ready"
    assert result["semantic_profiles"] == [{"id": profile["id"], "title": profile["title"]}]
