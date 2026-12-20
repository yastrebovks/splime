"""Run against an isolated Personal with an empty test library and Python set up."""
from pathlib import Path
import inspect
import json
import time

from spl.personal.local_python.mcp import PersonalClient
from spl.personal.validation import new_id
from synthetic import control, sample, verify_model
import library

TOOLS=[('Проверка заявок CSV и ключа, AR одобрено из всех TR выдано из одобренных',library.audit_applications),
       ('Сравнить пороги 30 50 70 по score_a и score_b, каналам, охвату, DR, Surplus и CSV',library.compare_thresholds),
       ('Обучить простую модель просрочки DPD по двум баллам с проверкой Brier по времени и клиентам',library.fit_model),
       ('График DR двух скорингов по порогам из сравнения',library.plot_rates),
       ('Отчёт по сравнению порогов и обученной модели',library.report)]


def install(call):
    keys={}
    for label,fn in TOOLS:
        result=call('/python/solutions',dict(operation_id=new_id(),source=inspect.getsource(fn),
                    filename=fn.__name__+'.py',name=label,entrypoint=None,dependencies=[],provenance='owner',side_effects=False))
        f=call('/python/solutions/'+result['id']+'/approve',dict(operation_id=new_id(),source_digest=result['source_digest']))
        keys[fn.__name__]=f['id']
    return keys


def check_result(call,run,month,days,*,rows=None,minimum=None):
    run_record=r=call('/process-runs/'+run)
    assert r['state']=='succeeded' and r['end_confirmed']
    values=[s['result'] for s in r['steps']]
    if rows is None:_,rows=sample(month)
    expected=control(rows,days)
    audit=next(v for v in values if 'clients' in v)
    comparison=next(v for v in values if 'records' in v)
    model=next(v for v in values if 'test_brier' in v)
    assert comparison['days']==model['days']==days
    if minimum is not None:assert comparison['minimum']==minimum
    records=comparison['records']
    channels={r['channel'] for r in rows}
    groups={(scope,ch,score,t) for scope,ch in [('overall',None)]+[('channel',k) for k in channels]
            for score in ['score_a','score_b'] for t in (30,50,70)}
    actual={(r['scope'],r['channel'],r['score'],r['threshold']):r for r in records}
    assert len(records)==len(groups) and set(actual)==groups
    for k,v in expected.items():
        if k=='app_a50':assert actual['channel','app','score_a',50]['accepted']==v
        else:assert {**audit,**comparison}[k]==v,(k,v)
    assert audit['ar']==expected['approved']/len(rows) and audit['tr']==expected['issued']/expected['approved']
    assert all(r['small'] for r in records if r['channel']=='small')
    for r in records:
        pool=[a for a in rows if r['scope']=='overall' or r['channel']==a['channel']]
        selected=[a for a in pool if a[r['score']]!='' and a[r['score']]<=r['threshold']]
        seen=[a for a in selected if a['issued'] and a['is_matured'+str(days)] and a['dpd'+str(days)]!='']
        observed=[a['dpd'+str(days)] for a in seen]
        assert (r['accepted'],r['bad'],r['observed'])==(len(selected),sum(observed),len(observed))
        assert r['applications']==len(pool) and r['coverage']==len(selected)/len(pool)
        assert r['excluded']==len(selected)-len(seen) and r['days']==days
        assert r['surplus']==sum(a['paid'+str(days)]-a['principal'] for a in seen)
        assert r['small']==(len(seen)<comparison['minimum'])
        assert r['dr']==(None if r['small'] else sum(observed)/len(observed))
    if month==2 and days==5:
        assert (comparison['total'],comparison['observed'],comparison['bad'],comparison['surplus'])==(1440,739,161,-7149)
        assert model['sizes'][-1]==143 and abs(model['test_brier']-.11152909)<1e-7
        assert abs(model['baseline_brier']-.16169429)<1e-7
    eligible=[r for r in records if r['scope']=='overall' and r['observed']>=comparison['minimum']
              and 100*r['bad']<=15*r['observed']]
    best=max(eligible,key=lambda r:r['accepted'],default=None)
    assert comparison['best']==best
    verify_model(rows,model)
    assert any('DR'+str(days) in v.get('$splime_view',{}).get('title','') for v in values)
    assert any('DR'+str(days) in str(v.get('data','')) for v in values)
    presentation=call('/process-runs/'+run+'/presentation')
    entries={e['id']:e for e in presentation['entries']}
    gaps=any(r['small'] for r in records if r['scope']=='overall')
    assert entries['chart']['type']==('table' if gaps else 'chart')
    assert entries['report']['type']=='markdown' and entries['summary']['type']=='table'
    assert entries['summary']['preview']['rows']==comparison['rows']
    if gaps:
        rates=entries['chart']['preview']['rows']
        assert [r[2] for r in rates]==[None if r['small'] else round(r['dr']*100,3) for r in records if r['scope']=='overall']
    text=entries['report']['preview']['text']
    if best:
        assert f"{best['score']} ≤ {best['threshold']} баллов" in text
    else:
        assert 'Рекомендации нет' in text and 'Максимальный охват' not in text
    assert any(e['artifacts'] for e in presentation['entries'])
    return dict(run=run,month=month,days=days,controls=expected,brier=model['test_brier'],
        baseline=model['baseline_brier'],parameters=model['parameters'],samples=model['sizes'],
        jobs=[{k:s.get(k) for k in ('id','child_id','reused_from','state')} for s in run_record['steps']])


def upload(client,raw,name):
    from hashlib import sha256
    h=sha256(raw).hexdigest()
    j=client.call('/media/uploads',dict(operation_id=new_id(),filename=name,bytes=len(raw),purpose='source'))
    path='/media/uploads/'+j['id']
    client.put_bytes(path+'/chunks?offset=0',raw,h)
    return client.call(path+'/finish',{'sha256':h})['media_ref']


def scoring_graph(ids):
    field=lambda k:{'field':k}
    dep=lambda k:{'step':{'id':k,'output':'result'}}
    columns=['application_id','client_id','applied','channel','score_a','score_b','issued','sample','principal']
    columns+=[k+str(d) for d in (1,5,30) for k in ('is_matured','dpd','paid')]
    fields=[
        dict(id='file',type='file',label='Заявки в CSV',required=True,value_schema={'type':'string'},
             file_contract=dict(mode='table',format='delimited',columns=columns,
                                options=dict(header_row=0,encoding='utf-8-sig',separator=','))),
        dict(id='days',type='number',label='Горизонт просрочки, дни',default=5,
             value_schema=dict(type='integer',enum=[1,5,30])),
        dict(id='minimum',type='number',label='Минимум наблюдений в группе',default=20,
             value_schema=dict(type='integer',minimum=1,
                 description='Для меньших групп покажем число наблюдений без оценки просрочки.'))]
    steps=[]
    outputs={}
    def add(sid,fn,**bindings):
        steps.append(dict(kind='function',entity=ids[fn.__name__],bindings=bindings,id=sid,reuse='pure'))
        outputs[sid]={'binding':dep(sid),'schema':{'type':'object'}}
    add('audit',library.audit_applications,file_ref=field('file'),key={'value':'application_id'})
    add('summary',library.compare_thresholds,checked=dep('audit'),days=field('days'),min_group=field('minimum'))
    add('model',library.fit_model,checked=dep('audit'),days=field('days'))
    add('chart',library.plot_rates,comparison=dep('summary'))
    add('report',library.report,comparison=dep('summary'),model=dep('model'))
    outputs['summary']['schema']['x-splime-view']=dict(version=1,type='table',title='Пороги по каналам')
    for key,title in [('audit','Проверка заявок'),('model','Модель и прогнозы')]:
        outputs[key]['schema']['x-splime-view']=dict(version=1,type='json',title=title)
    return dict(schema_version=1,fields=fields,steps=steps,outputs=outputs,budgets=dict(seconds=240,calls=10,tokens=32768))


def controlled(client,ids):
    call=client.call
    graph=scoring_graph(ids)
    item=call('/processes',dict(name='Controlled QA example',graph=graph,operation_id=new_id()))
    path='/processes/'+item['id']
    version=call(path+'/save',dict(operation_id=new_id(),expected_revision=item['draft_revision']))['saved_version']
    records=[]
    files={m:upload(client,sample(m)[0],f'period-{m}.csv') for m in (1,2)}
    for month,days,size in [(1,30,10),(1,5,20),(2,5,20)]:
        payload=dict(operation_id=new_id(),version=version,inputs=dict(file=files[month],days=days,minimum=size))
        if records:payload['reuse_run']=records[-1]['run']
        entity=call(path+'/runs',payload)['id']
        assert call(path+'/runs',payload)['id']==entity
        for _ in range(480):
            state=call('/process-runs/'+entity)
            if state['end_confirmed']:break
            time.sleep(.25)
        assert state['state']=='succeeded',[(s['id'],s['state'],s.get('error')) for s in state['steps']]
        records.append(check_result(call,entity,month,days,minimum=size))
        print('PASS',month,days,entity,flush=True)
    assert [s['id'] for s in records[1]['jobs'] if s['state']=='reused']==['audit']
    assert check_result(call,records[0]['run'],1,30)==records[0]
    return records


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description='Use only a disposable synthetic Personal instance with Python enabled')
    parser.add_argument('--isolated-home',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    c=PersonalClient(args.isolated_home)
    assert c.origin!='http://127.0.0.1:18903'
    args.output.write_text(json.dumps(controlled(c,install(c.call)),indent=2))
