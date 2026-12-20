"""User-visible labels, scoped search and intent handling across the shell."""
from copy import deepcopy

import pytest

from spl.personal import task_inputs
from .test_chat_ui2 import js
from .test_local_python import python_service
from .test_studio_presets import text_config


def test_catalog_search_matches_the_localized_title_and_owner_case(python_service):
    service = python_service.service
    studio = service.studio
    cards = studio.list(query="РаСпОзНаТь ТеКсТ", scope="builtin")["items"]
    assert [x["builtin"] for x in cards] == ["ocr.document"]
    shortcut = next(x for x in service.experience.home()["items"] if x["id"] == cards[0]["id"])
    assert shortcut["builtin"]
    for number in (1, 2):
        studio.save({"name": f"Отчёт {number}", "config": text_config(), "expected_revision": 0})
    first = studio.list(query="ОТЧЕТ", limit=1, scope="my")
    second = studio.list(query="отчёт", limit=1, offset=1, scope="my")
    assert first["has_more"] and not second["has_more"]
    assert {r["name"] for p in [first,second] for r in p["items"]} == {"Отчёт 1", "Отчёт 2"}


def test_translated_navigation_never_translates_saved_names():
    js(r"""
    const {navigation13}=await import(ROOT_URI+'/console13.js');
    const {HomeActions}=await import(ROOT_URI+'/home-actions.js');
    const {ui}=await import(ROOT_URI+'/ui-copy.js');
    const {t}=await import(ROOT_URI+'/studio-messages.js');
    const assert=(await import('node:assert/strict')).default;
    globalThis.document={documentElement:{lang:'ru'}};
    const nav=navigation13('tasks','#tasks?status=all&filter=running').subnav;
    assert.match(nav, /href="#tasks\?filter=running"[^>]*aria-current="page"/);
    assert.equal(nav.match(/aria-current/g).length,1);
    const a=Object.create(HomeActions.prototype);
    a.item=action=>action;
    assert.equal(a.title({kind:'process',title:'Transcribe'}),'Transcribe');
    assert.equal(a.title({kind:'preset',title:'Read text',builtin:true}),'Распознать текст');
    assert.equal(a.title({kind:'preset',title:'Read text',name:'Home',builtin:true}),'Home');
    assert.equal(ui('constructor'),'constructor');
    assert.equal(t('process.addSource'),'Добавить источник');
    assert.equal(ui('Home','en-US'),'Home');
    assert.equal(ui('Home','ru-RU'),'Главная');
    """)


def _draft():
    return {"task":{"phase":"review","plan":{"title":"Test"},"files":[{"field":"input","name":"data.csv"}],
                    "revision":1,"edition":1},
            "messages":[{"id":"m1","attachments":["a"],"attachment_metadata":{"a":{"filename":"new.csv"}}}]}


@pytest.mark.parametrize("text", ["Update the title and data?", "Обнови название и данные для примера",
                                  "Обнови название и файл для сравнения", "Rename the title only"])
def test_reference_attachment_cannot_replace_an_input(text):
    chat = _draft()
    before = deepcopy(chat["task"])
    assert not task_inputs.route(None,chat,text)
    assert chat["task"] == before
    assert chat["messages"][-1]["attachment_roles"] == {"a": "reference"}


@pytest.mark.parametrize("text", ["Update the title and data", "Обнови название и файл"])
def test_coordinated_edits_with_multiple_slots_need_clarification(text):
    chat = _draft()
    chat["task"]["files"].append({"field":"second","name":"another.csv"})
    assert task_inputs.route(None,chat,text)
    pending = chat["task"]["unresolved"]
    assert pending["reason"] == "input_slot" and len(pending["slots"]) == 2
    assert pending["remainder"] in {"Update the title", "Обнови название"}
    assert "draft_files" not in chat["task"]


def test_replay_groups_identical_operation_names_and_keeps_table_rules():
    js(r"""
    const {replaySummary}=await import(ROOT_URI+'/task-chat.js');
    const {fileRule}=await import(ROOT_URI+'/process-inputs.js');
    const assert=(await import('node:assert/strict')).default;
    assert.equal(replaySummary(['M','N','M','M']),'M × 3, N');
    assert.equal(fileRule({file_contract:{mode:'any'}}),'');
    assert.match(fileRule({file_contract:{mode:'table',columns:['Amount'],options:{header_row:0}}}),/Amount/);
    """)
