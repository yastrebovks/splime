from copy import deepcopy
import pytest
from .test_local_python import python_service as python_service
from spl.personal.studio_presets import render_template, input_values, native_config
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id


def text_config():
    return {
        "kind": "text",
        "fields": [{"id": "product", "label": "Product", "type": "multiline", "required": True}],
        "prompt": "Describe {{product}} exactly.",
        "system_prompt": "Do not invent facts.",
        "profile": "qwen3.5-4b",
        "settings": {"context_tokens": 4096, "max_tokens": 256},
        "budgets": {"seconds": 300, "tokens": 32768, "calls": 8},
    }


def test_template_is_exact_data_not_an_expression():
    config = text_config()
    value = 'α\r\n{"price": 42, "literal": "{{unknown}}"}\nβ'
    assert render_template(config["prompt"], {"product": value}, config["fields"]) == "Describe " + value + " exactly."
    with pytest.raises(PythonFailure) as error:
        render_template("{{missing}}", {}, config["fields"])
    assert "Unknown field" in error.value.public_message
    with pytest.raises(PythonFailure):
        input_values(config["fields"], {"product": 12})


def test_persistent_versions_cas_presentation_archive_and_defaults(python_service):
    studio = python_service.service.studio
    card = studio.save({"name": "Products", "config": text_config(), "expected_revision": 0})
    old = deepcopy(card)
    card = studio.save({**card, "expected_revision": card["revision"], "name": "Product descriptions"})
    assert card["config_version"] == 1
    with pytest.raises(PythonFailure) as error:
        studio.save({**old, "expected_revision": old["revision"], "name": "Stale tab"})
    assert error.value.code == "preset_conflict"
    changed = deepcopy(card)
    changed["config"]["prompt"] = "New {{product}}"
    card = studio.save({**changed, "expected_revision": card["revision"]})
    assert (
        card["config_version"] == 2 and studio.get(card["id"], 1)["config"]["prompt"] == "Describe {{product}} exactly."
    )
    archived = studio.presentation(card["id"], {"expected_revision": card["revision"], "action": "archive"})
    assert not any(i["id"] == card["id"] for i in studio.list()["items"])
    restored = studio.presentation(card["id"], {"expected_revision": archived["revision"], "action": "restore"})
    assert not restored["archived"] and studio.get(card["id"], 1)["config"] == text_config()
    builtin = studio.list(scope="builtin")["items"][0]
    custom = studio.save({**builtin, "expected_revision": builtin["revision"], "name": "My custom builtin"})
    assert custom["customized"]
    reset = studio.presentation(custom["id"], {"expected_revision": custom["revision"], "action": "restore_default"})
    assert not reset["customized"]


def test_server_draft_conflict_keeps_previous_multiline(python_service):
    studio = python_service.service.studio
    entity = new_id()
    value = {"csv": 'a,b\r\nα,"{{braces}}"\r\n'}
    saved = studio.draft(entity, {"expected_revision": 0, "value": value})
    assert saved["revision"] == 1 and studio.draft(entity)["value"] == value
    with pytest.raises(PythonFailure) as error:
        studio.draft(entity, {"expected_revision": 0, "value": {"csv": "stale"}})
    assert error.value.code == "preset_draft_conflict" and studio.draft(entity)["value"] == value


def test_workflow_known_earlier_outputs_and_native_option_validation(python_service):
    studio = python_service.service.studio
    native = native_config("ocr.document")
    native["id"] = "read"
    text = text_config()
    text.update(
        id="summary",
        bindings={"document_text": {"step": {"id": "read", "output": "text"}}},
        prompt="Summarize {{document_text}}",
    )
    config = {
        "kind": "workflow",
        "fields": native["fields"],
        "steps": [native, text],
        "budgets": {"seconds": 900, "tokens": 65536, "calls": 32},
    }
    assert studio.checked(config)["steps"][1]["prompt"] == "Summarize {{document_text}}"
    config["steps"][1]["bindings"]["document_text"]["step"]["id"] = "future"
    with pytest.raises(PythonFailure):
        studio.checked(config)
    bad = native_config("tts.speak")
    bad["options"] = {"fake_option": True}
    with pytest.raises(PythonFailure) as error:
        studio.checked(bad)
    assert "Unsupported option" in error.value.public_message


def test_configuration_export_import_has_no_inputs_grants_or_execution(python_service):
    studio = python_service.service.studio
    card = studio.save({"name": "Portable", "config": text_config()})
    manifest = studio.export([card["id"]])
    assert "inputs" not in manifest["presets"][0]
    before = len(studio.history())
    preview = studio.import_manifest({"manifest": manifest})
    assert preview["executed"] is False
    imported = studio.import_manifest({"manifest": manifest}, commit=True)
    assert imported["items"][0]["id"] != card["id"] and len(studio.history()) == before


def test_import_shared_missing_model_has_one_mapping(python_service):
    config = text_config()
    config["profile"] = "missing-personal-profile"
    manifest = {
        "format": "splime-studio-presets",
        "schema_version": 1,
        "presets": [{"name": name, "config": deepcopy(config)} for name in ("First", "Second")],
    }
    preview = python_service.service.studio.import_manifest({"manifest": manifest})
    assert preview["missing"] == [{"kind": "model", "id": "missing-personal-profile", "tasks": ["chat"]}]
    assert preview["executed"] is False


def test_registry_validation_does_not_limit_field_count(python_service):
    config = text_config()
    config["fields"] = [{"id": "field_" + str(i), "label": "Field " + str(i), "type": "text"} for i in range(300)]
    config["prompt"] = "{{field_299}}"
    assert len(python_service.service.studio.checked(config)["fields"]) == 300


def test_agent_step_output_uses_the_saved_answer_not_nullable_result(python_service, monkeypatch):
    s = python_service.service
    answer = "| Metric | Value |\n| --- | --- |\n| Revenue | 33.50 |"
    monkeypatch.setattr(
        s.agents,
        "status",
        lambda entity: {"id": entity, "state": "succeeded", "end_confirmed": True, "answer": answer, "result": None},
    )
    output = s.studio._status("agent", {"child_id": new_id()})
    assert output["result"] == answer and s.studio.result_text(output["result"]) == answer


def test_test_run_snapshot_does_not_rewrite_saved_preset(python_service, monkeypatch):
    studio = python_service.service.studio
    config = text_config()
    card = studio.save({"name": "Saved", "config": config})
    monkeypatch.setattr(studio, "resolve_models", lambda c, inputs=None: [])
    modified = deepcopy(config)
    modified["prompt"] = "One-off {{product}}"
    snapshot = studio.snapshot(card["id"], {"product": "a\r\nα"}, override=modified)
    assert snapshot["run_override"] and snapshot["config"]["prompt"] == "One-off {{product}}"
    assert studio.get(card["id"])["config"] == config and studio.get(card["id"])["config_version"] == 1


def test_sequential_replay_cancel_and_end_keep_completed_effects(python_service, monkeypatch):
    s = python_service.service
    studio = s.studio
    calls = []
    children = {}
    steps = []
    for name in ("first", "second"):
        step = native_config("tts.speak")
        step.update(id=name, profile="test", bindings={"text": {"value": name}})
        steps.append(step)
    config = {
        "kind": "workflow",
        "fields": [],
        "steps": steps,
        "budgets": {"seconds": 300, "tokens": 32768, "calls": 8},
    }
    snap = {
        "preset_id": new_id(),
        "version": 1,
        "name": "Sequence",
        "config": config,
        "inputs": {},
        "models": [],
        "dependencies": [],
    }
    monkeypatch.setattr(studio, "snapshot", lambda *a, **k: deepcopy(snap))
    monkeypatch.setattr(studio, "verify_snapshot", lambda s: None)

    def start(value, **kwargs):
        child = {"id": new_id(), "state": "running", "end_confirmed": False, "result": None, "usage": {}}
        children[child["id"]] = child
        calls.append(value["operation_id"])
        kwargs["on_accepted"](child)
        return child

    cancelled = []
    monkeypatch.setattr(s.task_models, "run", start)
    monkeypatch.setattr(s.task_models, "status", lambda id: children[id])
    monkeypatch.setattr(s.task_models, "cancel", lambda id: cancelled.append(id))
    body = {"operation_id": new_id(), "preset_id": snap["preset_id"], "inputs": {}}
    run = studio.start(body)
    assert studio.start(body)["id"] == run["id"]
    studio.tick()
    first = studio.run(run["id"])["steps"][0]["child_id"]
    assert len(calls) == 1
    children[first].update(state="succeeded", end_confirmed=True, result={"text": "first artifact"})
    studio.tick()
    studio.tick()
    current = studio.run(run["id"])
    second = current["steps"][1]["child_id"]
    assert len(calls) == 2
    studio.cancel(run["id"])
    studio.tick()
    assert cancelled == [second] and not studio.run(run["id"])["end_confirmed"]
    children[second].update(state="cancelled", end_confirmed=True)
    studio.tick()
    assert studio.run(run["id"])["end_confirmed"]
    studio.retry(run["id"], {})
    studio.tick()
    retried = studio.run(run["id"])
    assert len(calls) == 3 and calls[2] != calls[1] and retried["steps"][0]["child_id"] == first
    assert retried["steps"][0]["result"] == {"text": "first artifact"}


def test_home_history_omits_large_nested_payloads_without_erasing_them(python_service):
    from spl.personal.database import encode
    from spl.personal.native_history import page

    s = python_service.service
    entity = new_id()
    operation = new_id()
    row = {
        "id": entity,
        "name": "Saved vision reply",
        "task": "vision.describe",
        "state": "succeeded",
        "created_at": 1,
        "end_confirmed": True,
        "chat_context": {"messages": [{"content": "private context " * 20000}]},
        "prepared_speech_text": "private speech " * 20000,
        "stream_text": "completed text " * 20000,
    }
    with s.store.transaction() as c:
        c.execute("INSERT INTO task_model_runs VALUES(?,?,?)", (entity, operation, encode(row)))
    summary = next(r for r in page(s, {"view": "summary"})["tasks"] if r["id"] == entity)
    assert len(encode(summary)) < 1000 and "chat_context" not in summary and "prepared_speech_text" not in summary
    assert s.task_models._read(entity)["chat_context"] == row["chat_context"]


@pytest.mark.parametrize(
    "known,dispatched,end,expected,estimated",
    [
        (True, True, True, 19, 0),
        (False, True, False, 200, 200),
        (False, True, True, 200, 200),
        (False, False, True, 0, 0),
    ],
)
def test_text_cancellation_keeps_reservation_until_end_without_treating_unknown_usage_as_zero(
    python_service, monkeypatch, known, dispatched, end, expected, estimated
):
    s = python_service.service
    entity = new_id()
    chat = {
        "id": entity,
        "model": "pinned",
        "messages": [
            {
                "role": "assistant",
                "state": "cancelled" if end else "generating",
                "end_confirmed": end,
                "content": "partial",
                "input_tokens": 12 if known else 0,
                "output_tokens": 7 if known else 0,
                "usage_confirmed": known,
                "native_dispatch_started": dispatched,
                "token_reservation": 200,
            }
        ],
    }
    monkeypatch.setattr(s.chats, "get", lambda _: deepcopy(chat))
    result = s.studio._status("text", {"child_id": entity})
    assert result["usage"]["tokens"] == expected and result["usage"]["estimated_tokens"] == estimated
    assert result["end_confirmed"] == end and result["result"] == "partial"


def test_accepted_save_receipt_clears_stale_correlation_without_replaying_or_losing_draft(python_service):
    studio = python_service.service.studio
    draft_id = new_id()
    request = {
        "operation_id": new_id(),
        "id": new_id(),
        "expected_revision": 0,
        "name": "Confirmed copy",
        "config": text_config(),
    }
    value = {
        "editor": {"name": "Draft retained", "config": text_config()},
        "values": {"product": 'α\r\nβ {"quote":"kept"}'},
        "pendingSave": deepcopy(request),
    }
    studio.draft(draft_id, {"expected_revision": 0, "value": value})
    assert studio.draft(draft_id)["value"]["pendingSave"] == request
    saved = studio.save(request)
    before = len(studio.list()["items"])
    read = studio.draft(draft_id)
    assert read["revision"] == 2 and read["value"]["pendingSave"] is None
    assert read["value"]["values"] == value["values"] and read["value"]["editor"] == value["editor"]
    assert studio.draft(draft_id)["revision"] == 2 and len(studio.list()["items"]) == before
    assert studio.save(request)["id"] == saved["id"]
