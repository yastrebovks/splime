"""Typed, branch-local input selection and bounded membership evidence."""
from decimal import Decimal, InvalidOperation
import operator
import re

from .validation import digest
from .task_conditions import conflict
from .local_python.service import PythonFailure

OPS=dict(eq=operator.eq,ne=operator.ne,lt=operator.lt,le=operator.le,gt=operator.gt,ge=operator.ge)
SIGNS=dict(eq='=',ne='≠',lt='<',le='≤',gt='>',ge='≥')
RESTRICT=re.compile(r'\b(?:только|исключая|кроме|лишь|групп[а-я]*\s+[\w.-]+|only|except|excluding|where|group\s+\w+)\b',re.I)


def valid(selection):
    if not isinstance(selection,dict) or set(selection)!={'mode','all','order','missing'}:return False
    terms=selection['all']
    if (not isinstance(terms,list) or len(terms)>8 or selection['order']!='source' or selection['missing']!='exclude'
            or selection['mode'] not in ('all','inherit','restricted') or (selection['mode']=='restricted')!=bool(terms)):return False
    def literal(v):return isinstance(v,str) and 0<len(v)<=128
    equal={}
    for t in terms:
        if not isinstance(t,dict) or set(t)!={'field','operator','value','type'}:return False
        k,op,v=t['field'],t['operator'],t['value']
        if not literal(k) or not literal(op) or t['type'] not in ('text','number'):return False
        if op=='in':
            if t['type']!='text' or not isinstance(v,list) or not 2<=len(v)<=8 or not all(map(literal,v)) or len(set(v))!=len(v):return False
        elif op not in OPS or not literal(v):return False
        if op in ('eq','in'):
            if k in equal and equal[k]!=v:return False
            equal[k]=v
    return not any(t['operator']=='ne' and t['value']==equal.get(t['field']) for t in terms)


def selection(key,text,fields,groups,filters):
    from .task_measurements import matches
    from .task_turn import reject
    clauses=[]
    explicit=set(re.findall(r'(?<!\w)[A-ZА-Я](?!\w)',text))-{'А','И','В'}
    restricted=RESTRICT.search(text) or re.search(r'\b(?:для|for)\s+[A-ZА-Я0-9]\b',text)
    if not filters and (restricted or explicit and groups):
        reject(key,'The output is restricted. Include the original selection field, operator and value. Never use the full source.')
    for t in filters:
        field=t['field']
        value=t['value']
        if not value or field not in fields or not matches(value,text):
            reject(key,'Use a supplied field and the exact value in the original restriction.')
        if not matches(field,text) and (len(groups)!=1 or field!=groups[0]):
            reject(key,'Resolve the selection field against the original grouping before applying a predicate.')
        if t['operator'] in ('eq','ne') and (explicit or groups):
            expected='ne' if re.search(r'кроме|исключая|except|excluding',text,re.I) else 'eq'
            if t['operator']!=expected:reject(key,'Keep the stated inclusion or exclusion.')
        if t['operator'] in ('eq','ne'):kind='text'
        else:
            from .task_numbers import parse
            parse(value)
            kind='number'
        clauses.append(dict(t,type=kind))
    if explicit and groups and not explicit.issubset({c['value'] for c in clauses}|set(fields)):
        # A revised scope can refer to both the old group and the new one.
        if not re.search(r'вместо|instead|замен',text,re.I):reject(key,'Retain each explicit group or clarify the selection.')
    union=re.search(r'\b(?:или|либо|or|ou|oder|o)\b',text,re.I)
    separate=re.search(r'\b(?:отдельн\w*|раздельн\w*|кажд\w*|separately|separate|each)\b',text,re.I)
    if union:
        if (separate or len(clauses)<2 or len({t['field'] for t in clauses})!=1
                or any(t['operator']!='eq' for t in clauses)):
            reject(key,'Clarify the union or request separate results. Do not silently intersect the constraints.')
        values=sorted({t['value'] for t in clauses})
        if len(values)<2:reject(key,'Supply all alternatives.')
        clauses=[dict(clauses[0],operator='in',value=values)]
    elif len([t for t in clauses if t['operator']=='eq'])>len({t['field'] for t in clauses if t['operator']=='eq'}):
        reject(key,'Ask whether to combine the groups or produce separate results.')
    mode='restricted' if clauses else 'all' if re.search(r'\b(?:всех|всем|all)\b',text,re.I) else 'inherit'
    return dict(mode=mode,all=clauses,missing='exclude',order='source')


def label(selection):
    return ' · '.join(c['field']+(' ∈ {'+', '.join(c['value'])+'}' if c['operator']=='in'
                      else ' '+SIGNS[c['operator']]+' '+c['value']) for c in selection['all'])


def include(row,selection):
    for term in selection['all']:
        a,b=row[term['field']],term['value']
        if a is None or a=='':return False
        if term['type']=='number':
            a,b=(Decimal(str(n).replace(',','.')) for n in (a,b))
            if not a.is_finite() or not b.is_finite():raise ValueError('nonfinite')
        elif type(a) in (str,int,float,bool):a=str(a)
        else:raise ValueError('type')
        if term['operator']=='in':
            if a not in b:return False
        elif not OPS[term['operator']](a,b):return False
    return True


def rows_for(data,spec,scope):
    if not valid(scope):raise ValueError('selection')
    rows=data[spec['collection']] if spec.get('collection') is not None else data
    if not isinstance(rows,list):raise ValueError('rows')
    return [row for row in rows if include(row,scope)]


def scoped(run,sid):
    snapshot=run['snapshot']
    graph=snapshot.get('expanded_graph',snapshot.get('graph',{}))
    return graph.get('task_context',{}).get('policy',{}).get('outputs',{}).get(sid,{}).get('selection')


def select_arguments(run,step,args):
    sid=step['id']
    scope=scoped(run,sid)
    if not scope:return args
    try:
        spec=run['snapshot']['process_steps'][sid]['operation']['port_purposes']['$measure']
        key=spec['argument']
        source=args[key]
        rows=rows_for(source,spec,scope)
        if not rows:raise ValueError('empty')
        if spec.get('collection') is not None:args[key]={**source,spec['collection']:rows}
        else:args[key]=rows
    except (TypeError,KeyError,ValueError,InvalidOperation) as exc:
        ru=run['snapshot'].get('dialogue',{}).get('response_language')=='ru'
        message='Не удалось отобрать записи. Проверьте поле, тип данных и условие отбора.' if ru else 'Check the field, type and selection. No usable records were found.'
        raise PythonFailure('task_selection_invalid',422,message) from exc
    return args


def evidence(rows,scope):
    return dict(selection=digest(scope),members=digest(rows),count=len(rows))


def prove(run,step,saved,rows,spec):
    scope=scoped(run,step['id'])
    if not scope:return {}
    expected=evidence(rows,scope)
    if saved['state']=='reused':
        if saved.get('selection_proof')!=expected:raise ValueError('stale selection')
    else:
        for k in ('function_arguments','actual_input'):
            data=saved[k][spec['argument']]
            received=data[spec['collection']] if spec.get('collection') is not None else data
            if digest(received)!=expected['members']:raise ValueError('membership')
    saved['selection_proof']=expected
    return expected

