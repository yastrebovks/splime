"""Human-reviewed constraints. They describe a task, never executable code."""
import re
from copy import deepcopy
from jsonschema import Draft202012Validator

from .dialogue import accepts,LANGUAGES
from .local_python.service import PythonFailure
from .plan_checks import Issues

TEXT={'type':'string','minLength':1,'maxLength':512}
LIST={'type':'array','items':TEXT,'maxItems':96,'uniqueItems':True}
CONDITIONS={'type':'object','additionalProperties':False,
    'description':'Confirmed conditions only. columns maps file IDs to required source column names. Use exact names. Omit irrelevant keys.',
    'properties':{**{k:TEXT for k in ('population','horizon','units','exclusions','split','missing','group_rule')},
                  'aggregation':{**TEXT,'description':'Give the agreed formula using exact source names in order, aggregation method, as-of date and handling of undefined values.'},
                  'columns':{'type':'object','maxProperties':16,'additionalProperties':LIST,
                             'description':'Required fields per file ID. Omit fields the owner explicitly said to ignore.'},
                  'deliverables':LIST}}
ROLE={'type':'string','enum':['prepare','compute','compare','train','evaluate','chart','report','other']}
MODEL=r'отдельн\w+\s+модел|(?:обуч|постро)\w*[^.?!]{0,28}модел|\b(?:train|fit|build|separate)\b[^.?!]{0,26}\bmodel\b'
TRAIN=r'обуч|постро\w* модел|тренир|\b(?:train|fit|training)\b'
REPORT=r'отч[её]т|(?:^|\b)report\b'
RATIO=r'сумм\w*[^.?!]{0,96}(?:дел[её]н|делить|раздел|/)[^.?!]{0,40}сумм|ratio of sums|sum\([^)]*\)\s*/\s*sum'
from .task_numbers import LIMIT,size


def stated(text,field):
    return bool(re.search(r'(?<!\w)'+re.escape(field)+r'(?!\w)',text,re.I))


def ignores(text,field):
    """A field is excluded by a direct owner qualifier, not by sharing its sentence."""
    return mentioned(text,r'(?:независимо от|без уч[её]та|игнорируй|ignore|regardless of)\s+'+re.escape(field)+r'(?!\w)')


def mentioned(text,pattern):
    return bool(re.search(pattern,text,re.I))


def partitions(text):
    """An English request to train a model is not a named data partition."""
    text=re.sub(r'\btrain\s+(?:(?:an?|the|another|new|separate|additional|combined|our|this|different)\s+)*(?:model|classifier|regression|tree|network|predictor)s?\b','',text,flags=re.I)
    return set(re.findall(r'\b(?:train|test|oot)\b',text.lower()))


def split_decision(clause):
    if partitions(clause):return True
    return (mentioned(clause,r'\d+\s*%') and mentioned(clause,r'обуч|тренир|\btraining\b')
            and mentioned(clause,r'провер|оцен|валидац|отложенн|evaluation|validation|hold[- ]?out'))


def prepare(task,data,context):
    names={i['field']:i['column_names'] for i in data['inputs']}
    if task.get('subset_boundary') is not None:
        context['selected_outcomes']=[s.get('role') for s in task['plan']['steps']]
        context['later_edits']=[v['text'] for v in task['requests'][task['subset_boundary']:]]
    context['requirement_sources']=dict(columns=names,owner=[data['goal'],*[a['text'] for a in data['answers']],
                                                       *[v['text'] for v in task.get('requests',[])[1:]]])


def missing_training(owner,columns,model,req):
    """Use the same prerequisites before generation and before accepting a plan."""
    if not model or not any(columns.values()):return []
    keys=['population','missing','split']
    if mentioned(owner,r'дн[яей]|день|суток|days?|hours?|период|horizon'):keys.append('horizon')
    if mentioned(owner,r'отношен|ratio|единиц|units?|процент|percent'):keys.extend(['units','aggregation'])
    return [k for k in keys if not req.get(k)]


def verify(plan,context,language):
    info=context.get('requirement_sources',{})
    owner='\n'.join(info.get('owner',[]))
    columns=info.get('columns',{})
    prior=(context.get('previous_plan') or {}).get('requirements',{})
    req=plan.get('requirements',{})
    rows=plan['steps']
    issues=Issues(plan)
    def issue(key,expect):
        issues.add('requirement_'+key,'$.requirements.'+key,expect,example={key:'confirmed rule'})
    def role(name,pattern):
        return [r['id'] for r in rows if r.get('role')==name or not r.get('role') and mentioned(r['goal'],pattern)]
    from . import task_facts
    facts=task_facts.reduce(info.get('owner',[]))
    selected=context.get('selected_outcomes')
    if selected is not None:
        latest=task_facts.reduce(context['later_edits'])
        facts.model='train' in selected if latest.model is None else latest.model
    if prior.get('group_rule') and (context.get('edited_plan') or task_facts.reduce(info.get('owner',[])[-1:]).group is None):
        facts.group=size(prior['group_rule'])
    model=facts.model is True
    task_facts.validate(facts,req,rows,issue)
    reports=role('report',REPORT)
    training=role('train',TRAIN)
    if any(set(s.get('condition_refs',[]))-set(req) for s in rows):
        issue('references','Reference only current conditions.')
    if model and not any(sid not in reports for sid in training):
        issues.add('missing_training','$.steps','Keep a separate model training stage with role train.',example={'role':'train'})
    report_requested=mentioned(owner,REPORT) if selected is None else 'report' in selected
    if report_requested and not reports and (model or req):
        issues.add('missing_report','$.steps','Keep the requested report stage.',example={'role':'report'})
    if req and prior:
        # Edits may refine an existing commitment. Do not lose a whole output role silently.
        roles={r.get('role') for r in rows}
        for name in ('train','report','chart','compare','evaluate'):
            if name=='train' and facts.model is False:continue
            if name not in roles and any(r.get('role')==name for r in context['previous_plan']['steps']):
                if not mentioned(owner.split('\n')[-1],r'убери|исключи|\bне\s+нуж|remove|omit|drop'):
                    issues.add('missing_stage','$.steps','Preserve the earlier '+name+' stage.',example={'role':name})
    if not (req or prior or model or mentioned(owner,RATIO) or (columns and mentioned(owner,LIMIT) and mentioned(owner,r'групп|числ|наблюден|исход|group|samples|observations'))):
        issues.check()
        return
    for k in prior.keys()-req.keys():issue(k,'Keep confirmed conditions from the previous plan.')
    for k,v in req.items():
        if k=='columns':continue
        if not all(accepts(text,language) for text in (v if isinstance(v,list) else [v])):
            issue(k,'Write the condition in the dialogue language.')
        if any(x in str(v) for x in ('media:', 'file://','/Users/','/home/','/tmp/')):issue(k,'No paths or private references.')
    if not req.get('deliverables'):issue('deliverables','Name the requested results.')
    pending=missing_training(owner,columns,model,req)
    if 'split' in pending:issue('split','Describe the confirmed training and evaluation partitions or ask.')
    for mode in sorted(partitions(owner)) if model else ():
        if not stated(req.get('split',''),mode):
            issue('split','Keep the exact role of each named partition, including '+mode+'.')
    if model and mentioned(req.get('split',''),r'(?:обуч\w*|train(?:ing)?)\s+(?:на |on )?(?:test|oot)\b'):
        issue('split','Do not train on held-out partitions.')
    if facts.formula:
        agg=req.get('aggregation','')
        if (not mentioned(agg,r'/|отношен|дел[еиё]|ratio|divid|÷') or not mentioned(agg,r'сумм|sum')
                or mentioned(agg,r'разност|difference|вычита|minus')):
            issue('aggregation','Use the confirmed ratio of sums, not a difference or average of ratios.')
        if mentioned(owner,r'нулев|zero') and not mentioned(agg+' '+req.get('missing',''),r'нул|zero|\b0\b'):
            issue('missing','State how a zero denominator is handled.')
    thresholds=[] if facts.group is None else [str(facts.group)]
    if thresholds and (size(req.get('group_rule',''))!=facts.group or
                       mentioned(req.get('group_rule',''),r'<=|≤|не более|at most')):
        issue('group_rule','Keep the latest exact lower bound and the rule for suppressed results.')
    for k in pending:
        if k!='split':issue(k,'Supply the confirmed '+k+' or clarify it first.')
    requested=req.get('columns',{})
    if thresholds and prior.get('group_rule'):
        old=size(prior['group_rule'])
        if old is not None and old!=facts.group:
            for index,row in enumerate(rows):
                if any(type(b.get('value')) is int and b['value']==old for b in row['bindings'].values()) and not context.get('parameters'):
                    issues.add('group_bound',f'$.steps[{index}].bindings','Review the previous literal before changing the condition.')
    for key,names in requested.items():
        if key not in columns or not names or not set(names)<=set(columns[key]):
            issue('columns','Use only verified source names from the corresponding file.')
    if any(columns.values()) and not requested:issue('columns','Map the required fields to their attached file IDs.')
    used=' '.join(str(r['bindings'])+' '+r['goal']+' '+r.get('period','') for r in rows)+' '+req.get('population','')+' '+req.get('aggregation','')
    for key,fields in columns.items():
        if facts.formula:
            operands=[field for field in fields if mentioned(facts.formula,r'(?:сумм[ауые]|sum(?: of)?)\s*[(`]?'+re.escape(field)+r'\b')]
            if len(operands)==2:
                first,second=sorted(operands,key=lambda f:facts.formula.casefold().find(f.casefold()))
                formula=req.get('aggregation','').casefold()
                if not 0<=formula.find(first.casefold())<formula.find(second.casefold()):
                    issue('aggregation','Keep the confirmed numerator and denominator in order.')
            if mentioned(facts.formula,r'дат[уе] выгрузки|export date') and not mentioned(req.get('aggregation','')+' '+req.get('horizon',''),r'выгруз|export|as.of'):
                issue('aggregation','Keep the confirmed as-of date.')
        for field in fields:
            if len(field)<2 or not stated(owner,field):continue
            ignored=ignores(owner,field)
            if ignored:
                if field in requested.get(key,[]) or stated(re.sub(r'(?:независимо от|без уч[её]та|не использовать|без использования|игнорируя|не учитывать|исключая|regardless of|ignoring|without using)\s+'+re.escape(field),'',used,flags=re.I),field):
                    issue('exclusions','Do not require or filter by a field the owner explicitly excluded.')
                continue
            if field not in requested.get(key,[]):issue('columns','Include the owner-specified source columns with exact spelling.')
            stem=re.fullmatch(r'(.+?)(\d+)',field)
            if stem:
                for other in fields:
                    if other!=field and re.fullmatch(re.escape(stem[1])+r'\d+',other) and not stated(owner,other) and stated(used,other):
                        issue('horizon','Do not substitute an unrequested time horizon or numbered field.')
    issues.check()


def attach(task,graph):
    requirements=task['plan'].get('requirements')
    if task.get('dialogue') and ('studio_revision' not in task or graph.get('task_context') or requirements):
        graph['task_context']={'dialogue':deepcopy(task['dialogue'])}
    if not requirements and 'task_context' in graph:
        from .task_extract import protocol
        if any(protocol(s) for s in graph.get('steps',())):
            graph['task_context']['stages']={r['id']:r.get('role','other') for r in task['plan']['steps']}
    if not requirements and not any(task.get('policy',{}).get(k) for k in ('outputs','exclude_superseded')):return
    contract=graph.setdefault('task_context',dict(dialogue=deepcopy(task.get('dialogue') or dict(response_language='en'))))
    if not requirements:
        contract['policy']=deepcopy(task['policy'])
        if contract['policy'].get('exclude_superseded'):
            contract['stages']={r['id']:r.get('role','other') for r in task['plan']['steps']}
        return
    if task.get('policy'):contract['policy']=deepcopy(task['policy'])
    contract.update(requirements=deepcopy(requirements),
                    stages={r['id']:r.get('role','other') for r in task['plan']['steps']})
    for key,names in requirements.get('columns',{}).items():
        field=next((f for f in graph['fields'] if f['id']==key and f['type']=='file'),None)
        if not field:invalid()
        source=next(f for f in task['files'] if f['field']==key)
        header=source.get('header')
        if not header or not set(names)<=set(header['columns']):invalid()
        prior=field.get('file_contract',{}).get('columns',[])
        field['file_contract']={**header,'columns':list(dict.fromkeys([*prior,*names]))}


def invalid():
    raise PythonFailure('task_requirements_changed',422,'Review the agreed fields, stages and conditions.')


def check_graph(graph):
    if 'task_context' not in graph:return
    context=graph['task_context']
    if not isinstance(context,dict) or set(context)-{'dialogue','requirements','stages','parameters','edition','contract','pins','policy'}:invalid()
    lang=context.get('dialogue')
    if (not isinstance(lang,dict) or set(lang)-{'response_language','output_scope','output_language','explicit'}
            or lang.get('response_language') not in tuple(LANGUAGES)
            or lang.get('output_language') not in (None,*LANGUAGES)
            or lang.get('output_scope') not in (None,'report','chart','title','summary')):invalid()
    from .task_conditions import check
    check(graph)
    if 'requirements' not in context:return
    req=context['requirements']
    if not Draft202012Validator(CONDITIONS).is_valid(req):invalid()
    stages=context.get('stages')
    if not isinstance(stages,dict) or not all(v in ROLE['enum'] for v in stages.values()):invalid()
    if not set(stages)<={s['id'] for s in graph['steps'] if (s.get('when') or {}).get('value') is not False}:invalid()
    if 'policy' in context:
        from .task_semantics import operands
        policy=context['policy']
        if not isinstance(policy,dict):invalid()
        if 'ratio' in policy:
            ratio=policy['ratio']
            if not isinstance(ratio,dict) or [ratio.get(k) for k in ('numerator','denominator')]!=operands(req):invalid()
        available={}
        for row in graph['steps']:
            role=stages.get(row['id'])
            sources={available.get(b['step']['id']) for b in row['bindings'].values() if 'step' in b}
            if policy.get('fields') and role in ('train','evaluate'):
                if 'prepare' not in sources or (role=='evaluate' and 'train' not in sources):invalid()
            available[row['id']]=role
    for key,names in req.get('columns',{}).items():
        field=next((f for f in graph['fields'] if f['id']==key),{})
        if not set(names)<=set(field.get('file_contract',{}).get('columns',[])):invalid()
