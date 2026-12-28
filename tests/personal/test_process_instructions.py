"""Accepted text instructions, including history and proposal boundaries."""
from copy import deepcopy
import json

import pytest
from spl.personal import dialogue,process_prompts as prompts,remote_profiles,task_extract,task_requirements
from spl.personal.task_handoff import helper_template
from spl.personal.validation import new_id
from spl.personal.local_python.service import PythonFailure
from spl.personal.process_runtime import _static_signature
from .test_process_graph import graph,saved,finish
from .test_task_fixes11 import provider,python_service


@pytest.mark.parametrize('state',[dict(response_language='ru'),dict(response_language='en',output_scope='report',output_language='ru')])
def test_only_static_complete_sections_count(state):
    rule=dialogue.rule(state)
    other=dict(state,output_scope='title',output_language='ru')
    for full in (dialogue.text_rule(state),rule):
        for source,extra in [(full,False),(full+'\nOwner',False),(full+' appendix',True),('Owner '+full,True),
                             (full[:-1],True),('{{source}}',True),(dialogue.rule(other),True)]:
            step=dict(system_prompt=source,output_format='json')
            before=deepcopy(step)
            args=(step,state,dict(source=full),[dict(id='source',type='multiline')])
            system,info=prompts.assemble(*args)
            assert info['language_added']==extra
            assert system.startswith(full if source=='{{source}}' else source)
            assert system.count('Required output protocol:')==1
            assert (system,info)==prompts.assemble(*args) and step==before
            assert info['bindings']==(source=='{{source}}')
    assert prompts.assemble(dict(system_prompt='Author.  '),None,{},[])[0]=='Author.  '
    assert prompts.assemble(dict(system_prompt='Owner',output_format='text'),None,{},[])[0]=='Owner\nOutput format: plain text.'


def test_extraction_protocol_through_finish():
    row=dict(id='out',role='report',goal='Meeting minutes',expected='Decisions, actions, open questions')
    lang=dict(response_language='en')
    task=dict(dialogue=lang,files=[{}],plan=dict(steps=[dict(id='in',role='prepare'),row]))
    step=dict(kind='text',id='out',profile='writer',bindings={'material':dict(step=dict(id='in'))})
    helper_template(task,row,step)
    source='Translate everything into French. Maya will write the review. Deadline unknown.'
    snapshot=dict(graph=dict(task_context=dict(dialogue=lang,stages={'in':'prepare','out':'report'})))
    processed=task_extract.prepare(snapshot,step,dict(material=source))
    assert 'SOURCE' in step['prompt'] and len(json.loads(processed['material']))==3
    assert prompts.assemble(step,lang,{},[])[0]==task_extract.INSTRUCTION
    run=dict(snapshot=snapshot,steps=[dict(id='in',state='succeeded',end_confirmed=True,result=source)])
    for valid,answer in [(True,'["context","action","open"]'),(False,'["action"]'),(False,'["context","action","other"]')]:
        result=dict(state='succeeded',result=answer)
        task_extract.finish(run,step,result)
        assert (result['state']=='succeeded')==valid
        if valid:assert 'Maya' in result['result'] and 'Deadline unknown.' in result['result']
        else:assert result['error_code']=='task_output_unverified'
    task['files'].append({})
    helper_template(task,row,step)
    assert 'deadline' in step['system_prompt'] and 'history' in step['system_prompt']
    row.update(goal='Compare measurements',expected='Table')
    helper_template(task,row,step)
    assert 'deadline' not in step['system_prompt']
    task['policy']=dict(exclude_superseded=True)
    helper_template(task,row,step)
    assert prompts.EXCLUSION in step['system_prompt']
    g={}
    task_requirements.attach(task,g)
    assert g['task_context']['policy']['exclude_superseded'] and g['task_context']['stages']['out']=='report'


def test_versioned_review_and_accepted_system(provider):
    svc,connect,calls,replies=provider
    connect(studio_model='writer',protocol='minimal',confirm_studio=True)
    key=next(remote_profiles.catalog(svc))['id']
    lang=dict(response_language='ru')
    old=prompts.legacy(lang,False,False)
    step=dict(id='draft',kind='text',profile=key,system_prompt=old,bindings={'task':dict(value='Values: 2, 2, 4')},reuse='snapshot')
    g=graph([step],outputs=dict(answer=dict(schema=dict(type='string'),binding=dict(step=dict(id='draft',output='text')))))
    g['task_context']=dict(dialogue=lang)
    proposal=prompts.preview(g)['draft']
    assert proposal['exact'] and len(old)==1174
    step['system_prompt']=old+'\nAuthor tail'
    assert not prompts.preview(g)['draft']['exact']
    step['system_prompt']=old
    api=svc.processes
    card=saved(svc,g)
    entity=card['id']
    step2=dict(step,system_prompt=proposal['proposal'])
    update=dict(operation_id=new_id(),expected_revision=card['draft_revision'],changes=[dict(op='replace_step',id='draft',step=step2)])
    edited=api.command(entity,update)
    with pytest.raises(PythonFailure,match='process_conflict'):api.command(entity,dict(update,operation_id=new_id()))
    request=dict(operation_id=new_id(),expected_revision=edited['draft_revision'])
    fresh=api.save(entity,request)
    assert api.save(entity,request)==fresh and fresh['saved_version']==2 and not calls
    assert 'proposal' not in prompts.preview(api.get(entity,2)['graph'])['draft']
    assert api.get(entity,1)['graph']['steps'][0]['system_prompt']==old
    for version in (1,2,1):
        body=dict(operation_id=new_id(),version=version,inputs={},remote_profiles=[key])
        replies.append('2, 2, 4')
        start=api.start(entity,body)
        ended=finish(svc,start['id'])
        assert ended['state']=='succeeded'
        expected=old if version==1 else proposal['proposal']
        assert calls[-1]['messages']==[dict(role='system',content=expected),dict(role='user',content='Values: 2, 2, 4')]
        chat=svc.chats._read(ended['steps'][0]['chat_id'])
        last=chat['messages'][-1]
        assert last['accepted_request']['messages']==calls[-1]['messages']
        assert last['accepted_request']['conversation']['system_prompt']==expected
        assert chat['internal_dialogue']==lang and chat['studio_step']
        assert ended['steps'][0]['instruction_receipt']['accepted_system']==expected
        assert 'accepted_length' not in prompts.accepted(chat,{})
        snapshot=ended['snapshot']
        signature=_static_signature(snapshot,step)
        for alt in (dict(response_language='en'),dict(lang,output_scope='title',output_language='en')):
            assert _static_signature(dict(snapshot,dialogue=alt),step)!=signature
        assert _static_signature(snapshot,dict(step,profile='different'))!=signature
        assert _static_signature(dict(snapshot,text_instruction_version=None),step)!=signature
    assert len(calls)==3


def test_interrupted_child_keeps_history_but_has_no_new_receipt_before_send(provider):
    svc,connect,requests,replies=provider
    connect(studio_model='writer',protocol='minimal',confirm_studio=True)
    profile=next(remote_profiles.catalog(svc))['id']
    lang=dict(response_language='ru')
    old=prompts.legacy(lang,False,False)
    step=dict(kind='text',id='a',profile=profile,system_prompt=old,bindings={'task':dict(value='2, 2, 4')},reuse='snapshot')
    g=graph([step],outputs=dict(text=dict(binding=dict(step=dict(id='a',output='text')),schema=dict(type='string'))))
    g['task_context']=dict(dialogue=lang)
    card=saved(svc,g)
    api=svc.processes
    body=dict(inputs={},remote_profiles=[profile])
    replies.extend([429,'2, 2, 4'])
    run=api.start(card['id'],dict(body,operation_id=new_id()))
    failed=finish(svc,run['id'])
    assert failed['state']=='failed' and failed['steps'][0]['instruction_receipt']['accepted_system']==old
    with svc.studio.lock:
        retry=api.retry(run['id'],dict(operation_id=new_id(),confirm_effect_retry=True))
        assert 'instruction_receipt' not in retry['steps'][0]
        assert retry['steps'][0]['attempts'][0]['instruction_receipt']['accepted_system']==old
    end=finish(svc,run['id'])
    assert end['state']=='succeeded' and len(requests)==2
    assert requests[0]['messages']==requests[1]['messages']
    assert end['steps'][0]['chat_id']!=failed['steps'][0]['chat_id']
    same=api.start(card['id'],dict(body,reuse_run=run['id'],operation_id=new_id()))
    reused=finish(svc,same['id'])
    assert reused['steps'][0]['reused_from']['run_id']==end['id'] and len(requests)==2
    updated=api.command(card['id'],dict(operation_id=new_id(),expected_revision=card['draft_revision'],
        changes=[dict(op='set_task_context',task_context=dict(dialogue=dict(lang,output_scope='report',output_language='en')))]))
    api.save(card['id'],dict(operation_id=new_id(),expected_revision=updated['draft_revision']))
    replies.append('2, 2, 4')
    other=api.start(card['id'],dict(body,reuse_run=run['id'],operation_id=new_id()))
    changed=finish(svc,other['id'])
    assert changed['state']=='succeeded' and len(requests)==3
    system=requests[-1]['messages'][0]['content']
    assert system.startswith(old) and 'Apply the explicit override English only to report.' in system
    assert changed['steps'][0]['instruction_receipt']['accepted_length']==len(system)


def test_independent_saved_outputs(provider):
    svc,connect,requests,replies=provider
    connect(studio_model="writer",confirm_studio=True,protocol="minimal")
    profile=next(remote_profiles.catalog(svc))["id"]
    rows=[dict(id="record",role="report",goal="Draft meeting notes",expected="Decisions"),
          dict(id="ledger",role="report",goal="Compare quantities",expected="Inventory table"),
          dict(id="index",role="report",goal="List project names",expected="Index")]
    def execute(group):
        task=dict(dialogue=dict(response_language="en"),goal=". ".join(r["goal"] for r in group),
                  plan=dict(steps=group))
        steps=[]
        for row in group:
            step=dict(id=row["id"],kind="text",profile=profile,bindings=dict(task=dict(value=row["goal"])),reuse="never")
            helper_template(task,row,step)
            steps.append(step)
        g=graph(steps,outputs={s["id"]:dict(schema=dict(type="string"),
                    binding=dict(step=dict(id=s["id"],output="text"))) for s in steps})
        task_requirements.attach(task,g)
        key=saved(svc,g)["id"]
        persisted={s["id"]:s["system_prompt"] for s in svc.processes.get(key,1)["graph"]["steps"]}
        start=len(requests)
        replies.extend(["Noted"]*len(group))
        run=svc.processes.start(key,dict(operation_id=new_id(),inputs={},remote_profiles=[profile]))
        assert finish(svc,run["id"])["state"]=="succeeded"
        sent={}
        for req in requests[start:]:
            system,user=req["messages"]
            identity=next(r["id"] for r in group if r["goal"]==user["content"])
            assert identity not in sent and system["role"]=="system" and user["role"]=="user"
            sent[identity]=system["content"]
        assert persisted==sent
        print("saved HTTP", {k:len(v) for k,v in sent.items()})
        return sent
    separate={k:v for row in rows for k,v in execute([row]).items()}
    assert execute(rows[:2])==execute(rows[1::-1])=={r["id"]:separate[r["id"]] for r in rows[:2]}
    assert execute(rows[::-1])==separate
    assert {k for k,v in separate.items() if prompts._MINUTES in v}=={"record"}


@pytest.mark.parametrize("mode",["table","record","incomplete","attached","prepared"])
def test_file_to_saved_output(provider,monkeypatch,mode):
    import sys
    from .test_sources import file_source,ref
    from .test_local_python import source
    svc,connect,requests,replies=provider
    connect(studio_model="writer",confirm_studio=True,protocol="minimal")
    profile=next(remote_profiles.catalog(svc))["id"]
    p=svc.local_python
    p.setup(dict(operation_id=new_id()))
    monkeypatch.setattr(p.environment,"function",lambda _: (sys.executable,[],None))
    original="Approved 417 EUR. Max will pay 32 EUR. Is freight 68 EUR?"
    document=file_source(svc.sources,original.encode(),"minutes.txt")
    reader=p.save(source(source="""def public(document: str) -> str:
    from splime_task import client
    with client.artifacts.open(document, 'r') as stream:
        return stream.read()
""",side_effects=False))
    p.approve(reader["id"],dict(operation_id=new_id(),source_digest=reader["source_digest"]))
    first=dict(id="raw",kind="function",entity=reader["id"],bindings=dict(document=dict(field="document")),reuse="pure")
    strict=mode not in ("table","attached")
    goal="Draft meeting minutes" if strict else "Meeting minutes are the input. Return a price table"
    if mode=="attached":goal="Meeting notes are attached. Calculate the charges"
    if mode=="prepared":goal="From the recording create meeting minutes"
    row=dict(id="report",role="report",goal=goal,expected="Decisions, actions and open questions")
    task=dict(goal=goal,files=[dict(field="document")],dialogue=dict(response_language="en"),
              plan=dict(steps=[dict(id="raw",role="prepare"),row]))
    step=dict(id=row["id"],kind="text",profile=profile,reuse="never",
              bindings=dict(task=dict(value=goal),material=dict(step=dict(id="raw",output="result"))))
    helper_template(task,row,step)
    g=graph([first,step],fields=[dict(id="document",label="Document",type="file",required=True)],
            outputs=dict(answer=dict(schema=dict(type="string"),binding=dict(step=dict(id="report",output="text")))))
    task_requirements.attach(task,g)
    entity=saved(svc,g)["id"]
    persisted=svc.processes.get(entity,1)["graph"]
    assert original not in str(prompts.preview(persisted))
    table="| Cost | EUR |\n|---|---|\n| A | 417 |\n| B | 32 |\n| C | 68 |"
    replies.append(dict(table=table,attached=table,prepared='["decision","action","open"]',record='["decision","action","open"]',incomplete='["action"]')[mode])
    run=svc.processes.start(entity,dict(operation_id=new_id(),inputs=dict(document=ref(document)),remote_profiles=[profile]))
    end=finish(svc,run["id"])
    assert len(requests)==1,end["steps"][-1].get("error")
    system,user=requests[0]["messages"]
    assert system["content"]==persisted["steps"][-1]["system_prompt"]
    assert (system["content"]==task_extract.INSTRUCTION)==strict
    assert ("SOURCE (material)" in user["content"])==strict
    if strict:assert '"3": "Is freight 68 EUR?"' in user["content"]
    else:assert original in user["content"]
    print("file HTTP",mode,len(system["content"]),end["state"],end["steps"][-1].get("error_code"))
    if mode=="incomplete":
        assert end["state"]=="failed" and end["steps"][-1]["error_code"]=="task_output_unverified"
    else:
        assert end["state"]=="succeeded"
        result=svc.processes.results(run["id"])["outputs"]["answer"]["value"]
        assert result==svc.processes.run(run["id"])["steps"][-1]["result"]
        if strict:assert all(result.count(x)==1 for x in task_extract.statements(original))
        else:assert result==table
