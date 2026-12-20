"""Closed proposals, deterministic consequences and real Function bindings."""
from copy import deepcopy
import json
from pathlib import Path
import pytest
from spl.personal import task_turn, task_changes, task_conditions, task_intent, task_drafts, task_semantics
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from .test_task_corrections import setup,register,python_service,decide,propose,wait_review
from .test_task_fixes4 import capture
from .test_task_fixes7 import draft

DATA=json.loads((Path(__file__).resolve().parent/'fixtures'/'task_fixes8.json').read_text())
CASES={case['id']:case for case in DATA['cases']}


def part(action,target='',operand='',**fields):
    return dict(dict(action=action,target=target,operand=operand,method='',field='',source='',component='',unit=''),**fields)


def context(name,text,field='model1'):
    task=draft()
    steps=task['plan']['steps']
    steps[0]['depends']=['prepared']
    steps.insert(0,dict(id='prepared',role='prepare',goal='Подготовить',expected='Записи',bindings={},depends=[]))
    task['conditions'].append(dict(id='format',scope='doc',subject='presentation.decimals',type='integer',value=5,
        label='Знаков в отчёте',consumers=[],revision=1,source='owner'))
    if name in ('editorial','media'):
        task['conditions']=[dict(id=k,scope='calc',label=label,type='integer',value=n,unit=u,consumers=[],revision=1,
                                 source='owner') for k,label,n,u in (
            [('clip','Длительность фрагмента',20,'s'),('count','Число фрагментов',8,'count'),('caption','Лимит субтитров',20,'chars')]
            if name=='media' else [('title','Лимит заголовка',20,'chars'),('caption','Лимит подписи',20,'chars')])]
        task['plan'].pop('requirements')
    turn=dict(passages=task_turn.passages(text),edition=1,observed='prior',accepted_parameters=task['conditions'])
    columns=[field,'model2','total_amount_paid']
    return dict(interpret=turn,previous_plan=task['plan'],parameters=task['conditions'],task_suggestions={},
        outline=dict(goal='DPD5 и Surplus',answers=[dict(text='Сумма по записи total_amount_paid')],stages=steps,
                     inputs=[dict(field='book',column_names=columns)]))


def check(ctx,*actions):
    parts={'p'+str(i+1):v for i,v in enumerate(actions)}
    task_turn.check(ctx['interpret'],parts)
    return task_changes.compile_turn(ctx,parts,dict(response_language='ru'))


@pytest.mark.parametrize('key',list(CASES))
def test_matrix(key):
    case=CASES[key]
    text=case.get('message','')
    want=case['expect']
    ctx=context(case['context'],text)
    prior=deepcopy(ctx)
    def prop(act,n):return part(act,'group_rule',n)
    if key in ('delta','absolute','decrease','relative_percent'):
        cmd={'delta':prop('add','5'),'absolute':prop('set','5'),'decrease':prop('subtract','пять'),
             'relative_percent':prop('increase_percent','10')}[key]
        if key=='delta':
            with pytest.raises(PythonFailure):check(ctx,prop('set','5'))
        assert check(ctx,cmd)['task_conditions'][0]['value']==want['minimum']
    elif key=='hypothetical':
        result=check(ctx,dict(prop('preview','5'),method='add'))
        assert result['unchanged'] and str(want['preview_minimum']) in result['explanation']
    elif key in ('paid','population','same_rule','strict'):
        rule=part('show','group_rule','2' if key=='paid' else '20' if key=='strict' else '19')
        if key=='paid':
            with pytest.raises(PythonFailure):check(ctx,rule)
            r=check(ctx,dict(rule,field='total_amount_paid',method='positive'))['task_conditions'][0]
            assert r['selector']==dict(field='total_amount_paid',operator='gt',value=0,source='book')
            assert r['predicate']['threshold']==want['threshold'] and r['value']==3
        elif key=='population':assert check(ctx,rule)['clarify']
        elif key=='same_rule':assert check(ctx,rule)['unchanged']
        else:assert check(ctx,rule)['task_conditions'][0]['value']==want['minimum']
    elif key in ('scope','negative_scope'):
        if key=='scope':
            with pytest.raises(PythonFailure):check(ctx,part('set','decimals','2'))
            r=check(ctx,part('set','decimals','2',component='Surplus'))
        else:r=check(ctx,part('keep'),part('add','decimals','один',component='DPD5'))
        assert [(p.get('result'),p['value']) for p in r['task_conditions']]==[(None,20),(None,5),('Surplus',2) if key=='scope' else ('DPD5',6)]
    elif key=='mixed':
        r=check(ctx,prop('set','50'),part('set','decimals','3'),part('question'))
        assert [p['value'] for p in r['task_conditions']]==[want['draft_minimum'],want['draft_decimals']]
        assert '20' in r['explanation'] and '50' in r['explanation']
    elif key in ('field','different_outputs'):
        one=part('create',field='model1',source='prepared',method='median')
        two=part('create',field='model2',source='prepared',method='pvariance')
        tail=(part('keep'),) if key=='field' else (two,part('link','doc',source='p1'))
        for invalid in [dict(one,field='model2'),dict(one,source='calc'),dict(one,method='mean')]:
            with pytest.raises(PythonFailure):check(ctx,invalid,*tail)
        r=check(ctx,one,*tail)
        guards=r['task_policy']['outputs']
        assert [(g['method'],g['fields']) for g in guards.values()]==[('median',['model1'])]+([('pvariance',['model2'])] if key!='field' else [])
        assert r['task_plan']['steps'][-1]['depends']==['calc']+([] if key=='field' else [next(iter(guards))])
        bad=deepcopy(r['task_plan'])
        bad['steps'][2]['depends']=['calc']
        with pytest.raises(PythonFailure):task_semantics.verify(bad,r['task_policy'])
    elif key=='uncertain':
        task=dict(phase='review',conditions=ctx['parameters'],plan=ctx['previous_plan'])
        assert set(task_intent.requests(task,text)['options'])=={'title','caption'}
    elif key in ('editorial','media'):
        with pytest.raises(PythonFailure):check(ctx,part('set','caption','8'),part('keep'),*([part('question')] if key=='media' else []))
        if key=='media':
            r=check(ctx,part('subtract','clip','5'),part('keep'),part('question'))
            assert 'не установлена' in r['explanation']
            assert [p['value'] for p in r['task_conditions']]==[15,8,20]
        else:assert [p['value'] for p in check(ctx,part('subtract','title','8'),part('keep'))['task_conditions']]==[12,20]
    elif key=='decimal_boundary':
        from decimal import Decimal
        rule=task_conditions.comparisons([text])[0]
        assert rule['operator']=='gt'
        assert [x for x in DATA['contexts']['price']['amounts'] if Decimal(x)>Decimal(rule['value'])]==want['values']
    elif key=='budget':
        from spl.personal.task_protocol import LIMITS
        assert task_turn.needs_interpretation(draft(),text) and LIMITS['meaning']>0
        with pytest.raises(PythonFailure):check(ctx,part('approve'))
    elif key=='retry_and_undo':
        task=draft()
        changes=task_intent.requests(task,case['turns'][0]['message'])
        plan,records=task_drafts.apply(task,changes['edits'])
        ctx2=context('analysis',case['turns'][1]['message'])
        ctx2.update(parameters=records,previous_plan=plan)
        assert check(ctx2,prop('add','5'))['task_conditions'][0]['value']==55 and records[0]['value']==50
    elif key=='language':
        from spl.personal.dialogue import resolve
        before=resolve(text=case['turns'][0]['message'])
        after=resolve(before,case['turns'][1]['message'])
        assert [before['output_language'],after['response_language']]==want['languages']
    else:raise AssertionError(key)
    assert ctx==prior


def test_fresh_field():
    ctx=context('analysis','Добавь медиану uptime по подготовленным строкам.','uptime')
    assert next(iter(check(ctx,part('create',field='uptime',method='median',source='prepared'))['task_policy']['outputs'].values()))['fields']==['uptime']



def test_real_text_edit(python_service,monkeypatch):
    s,c=setup(python_service,monkeypatch)
    data=DATA['contexts']['editorial']
    op=register(python_service,'Two texts','def cut(first: str, second: str, a: int, b: int) -> dict:\n    return dict(title=first[:a],caption=second[:b])\n')
    row=dict(id='parts',goal='Подготовить тексты',expected='Заголовок и подпись',recommendation=op['key'],
             bindings=dict(first=dict(value=data['title']),second=dict(value=data['caption'])))
    params=[dict(id=k,subject='length',label=label,result=k,scope='parts',type='integer',value=20,consumers=[])
            for k,label in [('caption','Лимит подписи'),('title','Лимит заголовка')]]
    initial=propose(s,c,dict(title='Подписи',steps=[row],parameters=params),'Ограничь заголовок и подпись двадцатью символами.')
    ready=decide(s,decide(s,initial,'approve'),'use',key=op['key'])
    profile=s.local_ai.profile
    monkeypatch.setattr(s.local_ai,'profile',lambda *a,**kw:dict(profile(*a,**kw),structured_output=True))
    wire=capture(s,monkeypatch,[dict(result=dict(p1=part('subtract','title','8'),p2=part('keep')))])
    sent=s.chats.send(c['id'],dict(text=CASES['editorial']['message'],operation_id=new_id()))
    s.agents._loop(sent['active'])
    changed=s.chats.get(c['id'])
    assert len(wire)==1 and changed['task']['phase']=='review'
    result=wait_review(s,decide(s,decide(s,changed,'approve'),'run'))
    run=s.processes.run(result['task']['run_id'])
    assert run['snapshot']['effective_parameters']==dict(parts=dict(a=12,b=20))
    assert run['steps'][0]['result']==dict(title=data['title'][:12],caption=data['caption'][:20])


def test_checked_output_before_consumer():
    from types import SimpleNamespace
    import time
    from spl.personal import task_ports,process_runtime
    guard=dict(inputs=['prep'],fields=['temperature'],method='median')
    def operation(method,field):
        code=f"""def measure(source: dict) -> float:
    from statistics import {method}
    other=[r['temperature'] for r in source['records']]
    values=[float(r['{field}']) for r in source['records']]
    return float({method}(values))
"""
        return dict(kind='function',port_purposes=task_ports.inspect_ports(dict(source=code,entrypoint='measure')))
    good=operation('median','temperature')
    assert task_ports.supports_output(good,guard)
    assert not task_ports.supports_output(operation('mean','temperature'),guard)
    assert not task_ports.supports_output(operation('median','wind'),guard)
    producer=dict(id='stat',kind='function',bindings=dict(source=dict(step=dict(id='prep',output='result'))))
    graph=dict(steps=[producer],task_context=dict(policy=dict(outputs=dict(stat=guard))))
    task_ports.check_operations(graph,{'stat':good})
    bad=deepcopy(graph)
    bad['steps'][0]['bindings']['source']['step']['id']='other'
    with pytest.raises(PythonFailure):task_ports.check_operations(bad,{'stat':good})
    metadata=dict(stat=dict(operation=good,dependencies=['prep']),consumer=dict(dependencies=['stat']))
    snap=dict(config=dict(steps=[producer],budgets=dict(seconds=60)),graph=graph,process_steps=metadata,dialogue=dict(response_language='ru'))
    steps=[dict(id='prep',state='succeeded',end_confirmed=True,result=dict(records=[dict(temperature=n) for n in (2,7,10)])),
           dict(id='stat',state='running',child_id='once'),dict(id='consumer',state='pending')]
    run=dict(id='job',snapshot=snap,steps=steps,usage=dict(tokens=0,calls=1),created_at=time.time(),cancel_requested=False,state='running')
    studio=SimpleNamespace(active={'job'},write=lambda *a:None,_status=lambda *a:dict(state='succeeded',end_confirmed=True,result=6.0),
             service=SimpleNamespace(media=SimpleNamespace(bind=lambda output,*a,**kw:output)))
    process_runtime.tick_run(studio,run)
    process_runtime.tick_run(studio,run)
    assert run['state']=='failed' and steps[1]['result']==6 and steps[1]['error_code']=='task_output_mismatch'
    assert steps[-1]['state']=='skipped_dependency' and run['usage']['calls']==1
    fresh=dict(state='succeeded',result=7.0)
    task_ports.measure_result(run,producer,fresh)
    assert fresh['verified_output']['field']=='temperature'


def test_review_decision():
    from .test_chat_ui2 import js
    js(r"""
const {taskPanel}=await import(ROOT_URI+'/task-chat.js');
const {shouldSend}=await import(ROOT_URI+'/chat-settings.js');
const row={id:'a',role:'compute',goal:'Расчёт',expected:'Показатель',bindings:{},depends:[]};
const plan={title:'План',steps:[row]};
const p={id:'m',label:'Минимум',type:'integer',scope:'a',value:25,consumers:[]};
const delta={items:[{id:'m',before:{...p,value:20},after:p}],added:[],removed:[],edited:[],affected:['a']};
const task={plan,phase:'review',files:[],conditions:[p],pending_review:{plan},undo:[{}],last_change:delta,total_change:delta,history:[{plan,conditions:[]}],id:'a',revision:9,edition:2};
const c={task_mode:true,task,dialogue:{response_language:'ru'}};
const result=taskPanel(c,{});
if(result.split('data-chat="solve-approve"').length!==2||!result.includes('<s>20</s> → 25')||result.indexOf('20</s>')>result.indexOf('solve-approve')||!result.includes('Согласовать план'))throw Error(result);
if(taskPanel({...c,active:'r'},{}).includes('solve-approve')||shouldSend({key:'Enter',repeat:true}))throw Error('stale');
""")

def test_all_exclusions_have_independent_provenance():
    from spl.personal.task_outline import conditions
    request=dict(goal='Покажи пробег distance.',answers=[dict(text='Считай независимо от stored_flag. Для distance возьми все поездки независимо от дня недели.')],
                 corrections=[],inputs=[dict(field='files',column_names=['stored_flag','distance'])])
    rules=conditions(request,[])
    assert rules['columns']=={'files':['distance']}
    assert 'stored_flag' in rules['exclusions'] and 'дня недели' in rules['exclusions']


def test_repair_respects_each_numeric_citation():
    from spl.personal import task_protocol
    ctx=context('editorial','Лимит заголовка 38, а лимит подписи уменьши на 7. Почему?')
    ctx['outline']['parameters']=ctx['parameters']
    ctx['interpret'].update(question_id='pending',focus=[],answer_count=0)
    run=dict(chat_context=ctx,dialogue=dict(response_language='ru'))
    wrong=dict(p1=part('add','title','38'),p2=part('add','caption','7'),p3=part('question'))
    original=deepcopy(ctx)
    _,_,before=task_turn.request(run)
    assert task_protocol.strict(json.dumps(wrong),before)==wrong
    with pytest.raises(PythonFailure) as failure:
        check(ctx,*wrong.values())
    run['plan_diagnostic']=failure.value.details
    assert run['plan_diagnostic']['issues'][0]['allowed']==['set']
    _,_,after=task_turn.request(run)
    with pytest.raises(PythonFailure):task_protocol.strict(json.dumps(wrong),after)
    wrong['p1']['action']='set'
    with pytest.raises(PythonFailure):task_protocol.strict(json.dumps(wrong),after)
    correct=dict(wrong,p2=part('subtract','caption','7'))
    actions=task_protocol.strict(json.dumps(correct),after)
    assert [p['value'] for p in check(ctx,*actions.values())['task_conditions']]==[38,13]
    assert ctx==original
