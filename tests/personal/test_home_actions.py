"""Home presentation uses real Studio records and SQLite CAS, never dispatch."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier

import pytest

from spl.personal.control import create_local_app
from spl.personal.database import encode
from spl.personal.experience import Experience
from spl.personal.local_auth import LocalAuth
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from .test_local_control import login
from .test_local_python import python_service as python_service
from .test_studio_presets import text_config


def raw_home(service):
    with service.store.transaction() as connection:
        row = connection.execute("SELECT body FROM experience WHERE id='home'").fetchone()
        return row[0] if row else None


def save(home, actions, revision=0):
    return home({"action": "save", "expected_revision": revision, "actions": actions})


def card(service, kind="text"):
    if kind == "native":
        from spl.personal.studio_presets import native_config

        config = native_config("tts.speak")
    elif kind == "text":
        config = text_config()
    elif kind in {"function", "agent"}:
        config = {
            "kind": kind,
            "entity": new_id(),
            "fields": [],
            "bindings": {},
            "prompt": "Explain the result.",
            "budgets": {"seconds": 60, "tokens": 4096, "calls": 2},
        }
    else:
        config = {
            "kind": "workflow",
            "fields": [],
            "steps": [{**text_config(), "id": "note", "fields": [], "prompt": "A note"}],
            "budgets": {"seconds": 60, "tokens": 4096, "calls": 2},
        }
    return service.studio.save({"name": "My " + kind, "config": config})


def test_defaults_use_real_builtin_ids_without_persisting_a_custom_layout(python_service):
    service = python_service.service
    home = service.experience.home
    value = home()
    assert value["revision"] == 0 and not value["customized"] and raw_home(service) is None
    assert value["actions"][:2] == [
        {"kind": "internal", "id": "chat", "name": None},
        {"kind": "internal", "id": "run", "name": None},
    ]
    assert value["defaults"] == value["actions"] and len(value["items"]) == 5
    for ref, task in zip(value["actions"][2:], ("asr.transcribe", "ocr.document", "vision.describe")):
        preset = service.studio.get(ref["id"])
        assert ref["kind"] == "preset" and preset["builtin"] == task and preset["config"]["task"] == task
        assert not preset["pinned"] and not preset["archived"]
    assert all(item["status"] == "ready" for item in value["items"])
    assert home() == value and not service.studio.history() and not python_service.list("tasks")


@pytest.mark.parametrize("kind", ["native", "text", "function", "agent", "workflow"])
def test_all_preset_kinds_pin_without_config_approval_or_execution_changes(python_service, monkeypatch, kind):
    service = python_service.service
    preset = card(service, kind)
    before = deepcopy(service.studio.get(preset["id"]))

    def forbidden(*args, **kwargs):
        pytest.fail("Home presentation reached execution or setup")

    monkeypatch.setattr(service.studio, "start", forbidden)
    monkeypatch.setattr(python_service, "run", forbidden)
    monkeypatch.setattr(service.task_models, "run", forbidden)
    monkeypatch.setattr(service.local_ai, "load", forbidden)
    value = service.experience.home({"action": "pin", "expected_revision": 0, "preset_id": preset["id"]})
    selected = next(item for item in value["items"] if item["id"] == preset["id"])
    assert selected["preset_kind"] == kind and selected["status"] == "ready" and "config" not in selected
    assert (
        service.studio.get(preset["id"]) == before and not service.studio.history() and not python_service.list("tasks")
    )
    again = service.experience.home(
        {"action": "pin", "expected_revision": value["revision"], "preset_id": preset["id"]}
    )
    assert again == value


def test_rename_order_remove_undo_and_explicit_empty_persist(python_service):
    service = python_service.service
    home = service.experience.home
    initial = home()
    preset = card(service)
    before = deepcopy(service.studio.get(preset["id"]))
    actions = [{"kind": "preset", "id": preset["id"], "name": "My shortcut"}, *reversed(initial["actions"])]
    changed = save(home, actions)
    assert changed["customized"] and changed["actions"] == actions and changed["items"][0]["title"] == "My shortcut"
    removed = save(home, actions[1:], changed["revision"])
    undo = save(home, actions, removed["revision"])
    assert undo["actions"] == actions and service.studio.get(preset["id"]) == before
    empty = save(home, [], undo["revision"])
    assert empty["customized"] and empty["actions"] == [] and empty["items"] == []
    reloaded = Experience(service).home()
    assert reloaded == empty
    restored = home({"action": "restore_defaults", "expected_revision": empty["revision"]})
    assert not restored["customized"] and restored["actions"] == initial["defaults"]


def test_existing_preset_rename_is_resolved_live_without_changing_home_ref(python_service):
    service = python_service.service
    preset = card(service)
    home = service.experience.home
    value = home({"action": "pin", "expected_revision": 0, "preset_id": preset["id"]})
    updated = service.studio.save({**preset, "expected_revision": preset["revision"], "name": "Latest saved name"})
    current = home()
    item = next(item for item in current["items"] if item["id"] == preset["id"])
    assert (
        item["title"] == updated["name"]
        and current["actions"] == value["actions"]
        and current["revision"] == value["revision"]
    )


def test_empty_actions_and_dismissed_hint_survive_real_service_reopen(python_service):
    from spl.personal.local_service import LocalService

    service = python_service.service
    store = service.store
    location = store.home
    ids = store.installation_id, store.project_id, store.owner_id
    initial = service.experience.home()
    removed = save(service.experience.home, [])
    saved = service.experience.home({"action": "dismiss_setup", "expected_revision": removed["revision"]})
    service.close()
    reopened = LocalService(location, ids, reserve_bytes=0)
    try:
        actual = reopened.experience.home()
        assert actual == saved and actual["actions"] == [] and actual["setup_hint_hidden"]
        assert actual["defaults"] == initial["defaults"]
    finally:
        reopened.close()


def test_layout_revisions_and_builtin_refs_are_isolated_between_homes(python_service, tmp_path):
    from spl.personal.local_service import LocalService

    first = python_service.service
    initial = first.experience.home()
    saved = save(first.experience.home, [{"kind": "internal", "id": "chat", "name": "Only first home"}])
    other = LocalService(tmp_path / "other-personal", tuple(new_id() for _ in range(3)), reserve_bytes=0)
    try:
        second = other.experience.home()
        assert second["revision"] == 0 and not second["customized"] and second["actions"] != saved["actions"]
        assert {ref["id"] for ref in second["defaults"][2:]}.isdisjoint(ref["id"] for ref in initial["defaults"][2:])
        save(other.experience.home, [])
        assert first.experience.home() == saved
    finally:
        other.close()


def test_archived_and_missing_refs_remain_visible_and_removal_undo_keeps_them(python_service):
    service = python_service.service
    home = service.experience.home
    preset = card(service)
    value = home({"action": "pin", "expected_revision": 0, "preset_id": preset["id"]})
    service.studio.presentation(preset["id"], {"expected_revision": preset["revision"], "action": "archive"})
    archived = home()
    assert archived["items"][-1]["status"] == "archived"
    with service.store.transaction() as connection:
        connection.execute("DELETE FROM experience WHERE id=?", ("studio-preset/" + preset["id"],))
    missing = home()
    assert missing["items"][-1]["status"] == "missing" and missing["actions"] == value["actions"]
    removed = home({"action": "unpin", "expected_revision": missing["revision"], "preset_id": preset["id"]})
    undo = save(home, missing["actions"], removed["revision"])
    assert undo["items"][-1]["status"] == "missing" and undo["actions"] == missing["actions"]


def test_pin_unpin_noop_and_hint_dismiss_are_independent_of_setup(python_service):
    service = python_service.service
    home = service.experience.home
    initial = home()
    setup = service.experience.setup()
    builtin = initial["actions"][2]["id"]
    assert home({"action": "pin", "expected_revision": 0, "preset_id": builtin}) == initial
    missing = new_id()
    assert home({"action": "unpin", "expected_revision": 0, "preset_id": missing}) == initial
    hidden = home({"action": "dismiss_setup", "expected_revision": 0})
    assert hidden["setup_hint_hidden"] and hidden["actions"] == initial["actions"] and not hidden["customized"]
    assert home({"action": "dismiss_setup", "expected_revision": hidden["revision"]}) == hidden
    empty = save(home, [], hidden["revision"])
    restored = home({"action": "restore_defaults", "expected_revision": empty["revision"]})
    assert restored["setup_hint_hidden"] and restored["actions"] == initial["defaults"]
    assert service.experience.setup() == setup


@pytest.mark.parametrize(
    "actions",
    [
        None,
        {},
        [{"kind": [], "id": "chat"}],
        [{"kind": "internal", "id": "#settings"}],
        [{"kind": "preset", "id": "https://example.invalid"}],
        [{"kind": "internal", "id": "chat", "config": {}}],
        [{"kind": "internal", "id": "chat", "name": {}}],
        [{"kind": "internal", "id": "chat"}] * 2,
    ],
)
def test_closed_refs_reject_invalid_or_duplicate_values_without_mutation(python_service, actions):
    service = python_service.service
    home = service.experience.home
    home()
    before = raw_home(service)
    with pytest.raises(PythonFailure) as error:
        save(home, actions)
    assert error.value.status == 422 and raw_home(service) == before


@pytest.mark.parametrize("version", [2, True, "1"])
def test_unknown_layout_version_is_preserved_without_fallback_or_overwrite(python_service, version):
    service = python_service.service
    service.experience.home()
    raw = encode({"schema_version": version, "future_setting": "preserve exactly", "revision": 9})
    with service.store.transaction() as connection:
        connection.execute("INSERT INTO experience VALUES('home',?)", (raw,))
    for body in (None, {"action": "restore_defaults", "expected_revision": 9}):
        with pytest.raises(PythonFailure) as error:
            service.experience.home(body)
        assert error.value.code == "home_layout_unsupported" and raw_home(service) == raw


def test_cas_is_atomic_for_two_real_sqlite_writers(python_service):
    service = python_service.service
    home = service.experience.home
    home()
    barrier = Barrier(2)

    def change(identity):
        barrier.wait()
        try:
            return save(home, [{"kind": "internal", "id": identity, "name": None}])
        except PythonFailure as error:
            return error

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(change, ("chat", "run")))
    winners = [value for value in results if isinstance(value, dict)]
    losers = [value for value in results if isinstance(value, PythonFailure)]
    assert len(winners) == len(losers) == 1 and losers[0].code == "home_revision_conflict"
    assert losers[0].current_revision == winners[0]["revision"] == 1 and home() == winners[0]


@pytest.mark.asyncio
async def test_http_home_cas_resolution_and_origin_csrf_boundaries(python_service):
    service = python_service.service
    auth = LocalAuth(service.store.installation_id, new_id(), "http://127.0.0.1:18903")
    app = create_local_app(service, auth)
    client = app.test_client()
    response = await client.get("/personal/v1/experience/home", headers={"Host": "127.0.0.1:18903"})
    assert response.status_code == 401
    client, headers = await login(app, auth)
    response = await client.get("/personal/v1/experience/home", headers=headers)
    assert response.status_code == 200
    initial = (await response.get_json())["data"]
    body = {"action": "save", "expected_revision": initial["revision"], "actions": []}
    for changes in (
        {"Origin": "http://127.0.0.1:18904"},
        {"Origin": "null"},
        {"X-CSRF-Token": ""},
        {"X-SPL-Generation": "wrong"},
    ):
        response = await client.post("/personal/v1/experience/home", headers={**headers, **changes}, json=body)
        assert response.status_code == 403
    assert raw_home(service) is None
    response = await client.post("/personal/v1/experience/home", headers=headers, json=body)
    assert response.status_code == 200
    saved = (await response.get_json())["data"]
    assert saved["actions"] == [] and saved["revision"] == 1
    response = await client.post("/personal/v1/experience/home", headers=headers, json=body)
    assert response.status_code == 409
    error = (await response.get_json())["error"]
    assert error["code"] == "home_revision_conflict" and error["current_revision"] == 1
    assert service.experience.home() == saved


@pytest.mark.asyncio
async def test_http_rejects_untrusted_target_and_closed_mutation_fields(python_service):
    service = python_service.service
    auth = LocalAuth(service.store.installation_id, new_id(), "http://127.0.0.1:18903")
    client, headers = await login(create_local_app(service, auth), auth)
    response = await client.post(
        "/personal/v1/experience/home",
        headers=headers,
        json={"action": "save", "expected_revision": 0, "actions": [{"kind": "internal", "id": "javascript:alert(1)"}]},
    )
    assert response.status_code == 422
    error = (await response.get_json())["error"]
    assert error["details"]["field"] == "actions.0"
    response = await client.post(
        "/personal/v1/experience/home",
        headers=headers,
        json={"action": "restore_defaults", "expected_revision": 0, "config": {"run": True}},
    )
    assert response.status_code == 422 and raw_home(service) is None
