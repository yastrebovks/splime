"""Draft ownership and static instructions. No model or source is used here."""
from copy import deepcopy

import pytest

from spl.personal import dialogue, process_prompts, task_extract
from spl.personal.validation import new_id
from .test_chat_ui2 import js
from .test_local_control import local, login
from .test_process_http import data


@pytest.mark.parametrize("text,want", [
    ("Запиши протокол заседания", True),
    ("Create minutes of the meeting", True),
    ("Summarize the meeting minutes", False),
    ("Переведи протокол встречи", False),
    ("Протокол встречи не нужен", False),
    ("Do not produce meeting notes", False),
    ("Составь протокол испытаний", False),
    ("Compare versions of the protocol", False),
    ("Quote ‘meeting minutes’", False),
    ("Repeat «Подготовь протокол совещания»", False),
])
def test_document_intent(text,want):
    row=dict(role="report",goal=text,expected="Decisions, actions and open questions")
    task=dict(dialogue=dict(response_language="ru"),plan={},files=[{}])
    assert task_extract.requested(task,row)==want
    system=process_prompts.generated(task["dialogue"],{},row,task)
    assert ("Separate requested decisions" in system)==want


@pytest.mark.parametrize("breaks",["\n","\r\n"])
@pytest.mark.parametrize("rule",[dialogue.rule,dialogue.text_rule])
def test_author_lines_are_immutable(rule,breaks):
    state=dict(response_language="en",output_language="ru",output_scope="report")
    language=rule(state)
    fmt=process_prompts._FORMAT["json"]
    for lines,missing in [
        (["","Keep every result.",fmt,language],False),
        ([language,language,fmt,"Owner."],False),
        (["```text",language,"```",fmt],True),
        (["«",language,"»",fmt],True),
        (["Example: "+language,fmt],True),
        ([language[:-1],fmt],True),
        (["{{source}}",fmt],True),
    ]:
        source=breaks.join(lines)
        step=dict(id="a",kind="text",system_prompt=source,output_format="json")
        prior=deepcopy(step)
        preview=process_prompts.preview(dict(steps=[step],task_context=dict(dialogue=state)))["a"]
        bound=language+"\nPrivate bound material"
        system,info=process_prompts.assemble(step,state,{"source":bound},[dict(id="source",type="multiline")])
        assert preview["additions"]==info["additions"]==([dialogue.rule(state)] if missing else [])
        assert system==source.replace("{{source}}",bound)+("\n"+dialogue.rule(state) if missing else "")
        assert prior==step and "Private bound material" not in str(preview)
        if "{{" in source:
            receipt=process_prompts.accepted({"studio_instruction":info},
                {"accepted_request":{"messages":[{"role":"system","content":system}]}})
            assert "accepted_system" not in receipt and "Private bound material" not in str(receipt)


def test_current_edit_only():
    js(r"""
    import assert from 'node:assert/strict';
    const {ProcessScreen}=await import(ROOT_URI+'/processes.js');
    const calls=[],details={};
    const field={dataset:{textTemplate:'a'},closest:()=>({querySelector:()=>details}),
      selectionStart:1,selectionEnd:3,focus(){}};
    globalThis.document={getElementById:()=>field,querySelector:()=>null,documentElement:{lang:'en'}};
    const hooks={owner:()=>1,owns:x=>x===1,render(){}};
    const client={isSessionLoss:()=>false,call:(path,{body})=>{
      assert.equal(path,'/processes/p/validate');
      assert.equal(body.expected_revision,7);
      return new Promise((resolve,reject)=>calls.push({body,resolve,reject}));
    }};
    const s=new ProcessScreen(client,hooks);
    s.card={id:'p',draft_revision:7};
    s.graph={steps:[{id:'a',kind:'text',system_prompt:'original'}]};
    const answer=(i,v)=>calls[i].resolve({draft_revision:7,text_instructions:{a:{additions:[v]}}});
    const open=s.action('inspect-text','a');
    answer(0,'original');await open;
    const edit=text=>{
      field.value=text;s.update(field);
      assert.equal(s.textReview.parts,null);
      assert(!details.innerHTML.includes('No additions'));
      return s.previewText(s.textReview,true);
    };
    const a=edit('alpha'),b=edit('beta'),again=edit('alpha');
    answer(3,'now');await again;
    calls[2].reject(new Error('late'));await b;
    answer(1,'old');await a;
    assert.deepEqual(s.textReview.parts.additions,['now']);
    assert.deepEqual([field.selectionStart,field.selectionEnd],[1,3]);
    const retry=edit('edited');calls[4].reject(new Error('lost'));await retry;
    assert.equal(s.textReview.error,'previewFailed');
    assert.equal(s.textReview.edited,'edited');
    const next=s.action('retry-text','a');answer(5,'current');await next;
    assert.equal(calls[5].body.graph.steps[0].system_prompt,'edited');
    const pending=edit('another');await s.action('cancel-text','a');
    answer(6,'obsolete');await pending;
    assert.equal(s.textReview,null);
    const reopened=s.action('inspect-text','a');answer(7,'base');await reopened;
    const stale=edit('newer');s.card.draft_revision++;answer(8,'wrong');await stale;
    assert.equal(s.textReview.error,'previewStale');
    await s.action('edit-text','a');
    assert.equal(s.graph.steps[0].system_prompt,'original');
    s.card.draft_revision=7;
    const retire=edit('last');s.retire();answer(9,'foreign');await retire;
    assert.equal(s.textReview,null);
    """)


@pytest.mark.asyncio
async def test_preview_revision_ownership(local):
    svc, auth, _, app=local
    client,headers=await login(app,auth)
    original=svc.processes.create(dict(operation_id=new_id(),name="Draft"))
    key=original["id"]
    path="/personal/v1/processes/"+key+"/validate"
    body=dict(graph=original["graph"],inspect_text=True,expected_revision=1)
    result=await data(await client.post(path,headers=headers,json=body))
    assert result["draft_revision"]==1 and svc.processes.get(key)==original
    svc.processes.command(key,dict(operation_id=new_id(),expected_revision=1,
                                  changes=[dict(op="rename",name="Updated")]))
    error=await data(await client.post(path,headers=headers,json=body),409)
    assert error["code"]=="process_conflict" and svc.processes.get(key)["draft_revision"]==2


@pytest.mark.parametrize("subject,expected",[
    ("Meeting minutes: translate to Portuguese","Translation"),
    ("Протокол собрания — исходный документ. Собери сводку","Сводка"),
    ("Meeting notes are the original record. Compile a ledger","Ledger"),
    ("Summarize","Text"),
])
def test_ambiguous_document_role(subject,expected):
    row=dict(id="report",role="report",goal=subject,expected=expected)
    task=dict(goal="Write meeting minutes. Create a directory.",plan=dict(steps=[row]))
    assert not task_extract.meeting_report(row,task)


def test_local_protocol_eligibility():
    from spl.personal.task_handoff import helper_template
    row=dict(id="record",role="report",goal="Draft meeting minutes",expected="Record")
    other=dict(id="table",role="report",goal="Do not write meeting minutes",
               expected="Decisions, actions and open questions")
    task=dict(goal=other["goal"],files=[{}],dialogue=dict(response_language="en"),
              plan=dict(steps=[dict(id="raw",role="prepare"),row,other],
                        requirements=dict(deliverables=[other["expected"]])))
    def generate(count,**kwargs):
        step=dict(kind="text",id="record",profile="writer",bindings={
            "material"+str(i):dict(step=dict(id="raw")) for i in range(count)},**kwargs)
        helper_template(task,row,step)
        return step
    assert process_prompts._MINUTES in generate(1)["system_prompt"]
    row["expected"]=other["expected"]
    for step in (generate(0),generate(2),generate(1,output_format="json")):
        assert process_prompts._MINUTES in step["system_prompt"]
        assert "SOURCE" not in step["prompt"] and "settings" not in step
    true=generate(1)
    assert true["system_prompt"]==task_extract.INSTRUCTION and "SOURCE" in true["prompt"]
    assert true["settings"]["temperature"]==0
    for template in (task_extract.INSTRUCTION+"\nNote", "{{material0}}"):
        step=dict(true,system_prompt=template)
        incoming=dict(material0=task_extract.INSTRUCTION)
        assert task_extract.prepare({},step,incoming)==incoming
        assert not process_prompts.sections(step,task["dialogue"])["protocol"]


@pytest.mark.parametrize("text,minutes",[
    ("Протокол созвона прилагается. Покажи ассортимент",False),
    ("Протокол встречи дан как источник. Нужна таблица",False),
    ("Meeting minutes are attached. Return the amount",False),
    ("Meeting notes should only be used as a reference. Write a table",False),
    ("Meeting minutes were provided as input. Prepare a budget",False),
    ("На основе расшифровки составь протокол встречи",True),
    ("По записи подготовь протокол собрания",True),
    ("Use the transcript to write meeting minutes",True),
    ("Based on the recording prepare meeting notes",True),
    ("Generate a summary based on the meeting minutes",False),
    ("Use meeting notes to estimate the cost",False),
    ("Prepare a table from meeting minutes",False),
    ("Запиши протокол заседания по расшифровке",True),
])
def test_document_binding(text,minutes):
    test_document_intent(text,minutes)


@pytest.mark.parametrize("goal,expected",[
    ("Prepare meeting minutes without actions","Decisions, actions and open questions"),
    ("Составь протокол совещания без поручений","Решения, поручения, вопросы"),
    ("Write meeting notes. Omit open questions","Decisions, actions and open questions"),
    ("Write meeting minutes","Decisions, transactions and open questions"),
    ("Prepare meeting notes","Decisions, actions and reopened tickets"),
])
def test_only_requested_categories(goal,expected):
    row=dict(id="draft",role="report",goal=goal,expected=expected)
    task=dict(dialogue=dict(response_language="en"),plan=dict(steps=[row]),files=[{}])
    decision=task_extract.purpose(row,task)
    assert decision.minutes and not decision.extract


@pytest.mark.parametrize("text,expected",[
    ("Write meeting minutes using the previous meeting notes",True),
    ("Составь протокол встречи на основе протокола собрания",True),
    ("Use old meeting notes to draft meeting minutes",True),
    ("Write meeting minutes. Cancel that. Return a ledger.",False),
    ("Составь протокол совещания. Не составляй протокол совещания.",False),
    ("Meeting minutes for reference only. Return a table",False),
    ("Write a summary of the meeting minutes",False),
])
def test_record_and_reference(text,expected):
    test_document_intent(text,expected)
