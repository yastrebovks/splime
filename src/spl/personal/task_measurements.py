"""Small, inspectable capabilities of standard statistics functions."""
import re
import statistics

from .validation import new_id
from .task_requirements import stated

# Stable library identifier, evidence for explicit names, localized display.
OPERATIONS={
    'mean':(r'средн\w*|mean|average','Среднее','Mean'),
    'median':(r'медиан\w*|median|mediana|médiane|медіан\w*|中央値|中位数','Медиана','Median'),
    'variance':(r'дисперси\w*|variance','Выборочная дисперсия','Sample variance'),
    'pvariance':(r'генеральн\w* дисперси\w*|population variance|pvariance','Дисперсия с делением на N','Population variance'),
    'stdev':(r'стандартн\w* отклонени\w*|standard deviation|stdev','Стандартное отклонение','Standard deviation'),
}


def named_method(text):
    for name,(pattern,_,_) in OPERATIONS.items():
        if re.search(r'\b(?:'+pattern+r')\b',text,re.I):
            if name=='variance' and re.search(r'делени\w* на (?:число|количество|N)|генеральн|population',text,re.I):return 'pvariance'
            return name


def matches(identifier,text):
    return bool(re.search(r'(?<!\w)'+re.escape(identifier)+r'(?!\w)',text,re.I))


def create(ctx,plan,policy,key,item,language):
    from .task_turn import reject
    clause=ctx['interpret']['passages'][key]
    inputs=ctx['outline']['inputs']
    filters=item.get('filters',[])
    filter_names={p['field'] for p in filters}
    cols=[(f['field'],k) for f in inputs for k in f.get('column_names',[]) if matches(k,clause) and k not in filter_names]
    if len(cols)!=1:return
    file,field=cols[0]
    method=item['method'].lower().replace('population_variance','pvariance')
    if method not in OPERATIONS:return
    expected=named_method(clause)
    if not expected:return
    if method!=expected or field!=item['field'] or item['component'] and not any(t['value']==item['component'] for t in filters) or item['operand']:
        reject(key,'Use the exact named operation and the original field for this passage only.')
    stages=plan['steps']
    eligible=[r for r in stages if r.get('role')=='prepare' and
              (len(inputs)==1 or any(b.get('field')==file for b in r.get('bindings',{}).values()))]
    if len(eligible)!=1:return
    source=eligible[0]
    if item['source']!=source['id'] or (item['action']!='restrict' and item['target'] not in ('',source['id'])):
        reject(key,'Use the prepared records as the direct input, not an aggregate or report.')
    if len(stages)>=16 or re.search(r'исходным фай|сырым|raw (?:data|input)',clause,re.I):return
    outputs=policy.setdefault('outputs',{})
    from .task_selection import selection,label
    fields=next(f['column_names'] for f in inputs if f['field']==file)
    scope=selection(key,clause,fields,policy.get('groups',[]),filters)
    if item['action']!='restrict' and any((v.get('method') or named_method(v['expected']))==method and v['fields']==[field]
           and v['inputs']==[source['id']] and v.get('selection',{}).get('all',[])==scope['all'] for v in outputs.values()):return
    sid='s'+new_id().replace('-','')
    title=OPERATIONS[method][1 if language=='ru' else 2]+' · '+field
    if scope['all']:title+=' · '+label(scope)
    result=title+(' по подготовленным записям' if language=='ru' else ' on prepared records')
    row=dict(id=sid,role='compute',goal=title,expected=result,recommendation='',bindings={},depends=[source['id']])
    start=stages.index(source)+1
    while start<len(stages) and stages[start].get('role')=='compute':start+=1
    if item['action']=='restrict':
        sid=item['target']
        guard=outputs.get(sid,{})
        if (guard.get('method')!=method or guard['fields']!=[field] or guard['inputs']!=[source['id']]
                or scope['mode']=='inherit'):reject(key,'Select the exact existing output and an explicit new scope.')
        next(v for v in stages if v['id']==sid).update(goal=title,expected=result)
    else:stages.insert(start,row)
    outputs[sid]=dict(outputs.get(sid,{}),goal=title,expected=result,inputs=[source['id']],fields=[field],
                      method=method,file=file,selection=scope,port='result')
    req=plan.setdefault('requirements',{})
    names=req.setdefault('columns',{}).setdefault(file,[])
    for name in [field,*sorted(filter_names)]:
        if name not in names:names.append(name)
    return sid


def link(plan,policy,clause,item,created,key):
    from .task_turn import reject
    if not re.search(r'отч[её]т|report',clause,re.I):reject(key,'Name the intended destination.')
    reports=[r for r in plan['steps'] if r.get('role')=='report']
    if len(reports)!=1:return
    report=reports[0]
    method=named_method(clause)
    options=[sid for sid in created.values() if policy['outputs'][sid]['method']==method]
    if len(options)!=1:return
    if item['target']!=report['id'] or created.get(item['source'])!=options[0]:
        reject(key,'Link only the requested new result to its destination.')
    sid=options[0]
    if plan['steps'].index(report)<=next(i for i,r in enumerate(plan['steps']) if r['id']==sid):
        reject(key,'The producer must precede the report.')
    report['depends'].append(sid)
    report['expected']+=' · '+policy['outputs'][sid]['goal']
    policy['outputs'][sid]['destination']=report['id']
    return report['id']


def calculate(method,values):
    if method not in OPERATIONS:raise ValueError('method')
    return float(getattr(statistics,method)(values))
