"""Validate cited changes against the server's draft, never a model-supplied base."""
from copy import deepcopy
from decimal import Decimal, localcontext
import re

from . import task_conditions as conditions, task_drafts, task_intent
from .task_numbers import AMOUNT, parse, unit
from .task_turn import reject, SCOPE


class RoundingRequired(ValueError):
    pass


def arithmetic_options(fragment):
    """Use the same admissible actions for verification and bounded repair."""
    scale=re.search(r'%|\b(?:процент\w*|percent)\b',fragment,re.I)
    points=re.search(r'процентн\w* пункт|percentage point|п[.]\s*п[.]',fragment,re.I)
    if re.search(r'\b(?:строго\s+)?(?:больше|меньше|more than|less than)\s+\d',fragment,re.I) and not re.search(r'\b(?:больше|меньше)\s+на\s+\d',fragment,re.I):
        return (),scale,points
    up=re.search(r'\b(?:увелич\w*|подним\w*|прибав\w*|добав\w*|выше|больше|raise|increase|add|higher|more|erhöh\w*|höher|augment\w*|ajout\w*|aument\w*|increment\w*|плюс|plus)\b|(?<!\w)\+\s*\d',fragment,re.I)
    down=re.search(r'\b(?:уменьш\w*|сниз\w*|сократ\w*|укорот\w*|выч\w*|ниже|меньше|shorten|decrease|subtract|reduce|lower|less|senk\w*|verring\w*|rédu\w*|disminu\w*|reduc\w*|минус|minus)\b',fragment,re.I)
    half=re.search(r'наполовину|пополам|\b(?:half|halve\w*|halbier\w*)\b',fragment,re.I)
    times=re.search(r'вдвое|удво\w*|double|twice|в\s+\d+(?:[.,]\d+)?\s+раз|\btimes\b|[×÷]|раздел\w*|умнож\w*|divide|multiply',fragment,re.I)
    division=half or re.search(r'раздел\w*|divide|меньше|÷',fragment,re.I)
    absolute=re.search(r'\b(?:до|to|auf|hasta|à)\s+[+−-]?\d|\b(?:установ\w*|постав\w*|укаж\w*|set|festlegen|поменяй|лучше|instead|rather)\b',fragment,re.I)
    if up and down:return (),scale,points
    if half or times:expected='divide' if division or down else 'multiply'
    elif re.search(r'\b(?:с|from)\s+\d+\s+(?:на|до|to)\b',fragment,re.I):expected='set'
    elif absolute and (not (up or down) or re.search(r'\b(?:до|to|auf|hasta|à)\s+[+−-]?\d',fragment,re.I)):expected='set'
    elif up or down:
        expected=('decrease_percent' if down else 'increase_percent') if scale and not points else ('subtract' if down else 'add')
    elif (re.fullmatch(r'\s*(?:(?:а |и )?(?:лимит|limit)\s+[\w.-]+|(?:минимум|максимум|minimum|maximum)(?: наблюдени\w*| observations?)?|(?:а )?в отч[её]те|in the report)\s*[:=]?\s*\d+(?:[.,]\d+)?(?:\s+(?:знак\w*|decimal places))?[ .]*',fragment,re.I)
          or re.search(r'\b(?:измени\w*|change|замени\w*)\b.*\b(?:на|to)\s+\d',fragment,re.I)):expected='set'
    else:return (),scale,points
    actions=(expected,)
    if points and expected in ('add','subtract'):actions+=('points',)
    return actions,scale,points


def measured_unit(text):
    # A per-item qualifier describes the entity, not a quantity in items.
    # Leave explicit amounts (and their units) intact.
    text=re.sub(r'\b(?:кажд\w*|одного|одной|per|each|every)\s+[^\W\d_]+\b',' ',text,flags=re.I)
    if re.search(r'\b(?:секунд\w*|seconds?|sec)\b',text,re.I):return 's'
    return unit(text)


def amount(key,fragment,proposal,record):
    tokens=AMOUNT.findall(fragment)
    if not tokens:
        tokens=[str(task_intent.WORDS[w]) for w in re.findall(r'\w+',fragment.casefold()) if w in task_intent.WORDS]
    if re.search(r'\b(?:вдвое|удво\w*|наполовину|пополам|half|halve\w*|halbier\w*|double|twice)\b',fragment,re.I):tokens=['2']
    if len(tokens)==2 and re.search(r'\b(?:с|from)\s+[+−-]?\d',fragment,re.I):
        if parse(tokens[0])!=record['value']:reject(key,'The cited base differs from the active draft. Resolve the conflict first.')
        tokens=tokens[1:]
    raw=proposal['operand'].strip()
    if len(tokens)!=1 or parse(tokens[0])!=parse(str(task_intent.WORDS.get(raw.lower(),raw))):
        reject(key,'Use the exact original operand, not the result or an unrelated number.')
    allowed,scale,points=arithmetic_options(fragment)
    action=proposal['action']
    if points and record.get('unit')!='%':reject(key,'Percentage points need a percentage scale.')
    if action=='preview':action=proposal['method']
    if action not in allowed:
        reject(key,'Choose only an operation supported by the cited passage. If there is no supported action, ask which operation is intended.',
               code='semantic_arithmetic',allowed=allowed,actual=action)
    if points and action=='points':action='subtract' if 'subtract' in allowed else 'add'
    supplied=measured_unit(fragment)
    if supplied and supplied!=record.get('unit') and not (scale and action.endswith('_percent')):
        reject(key,'Check the measurement unit.')
    if proposal['unit'] and record.get('unit') and proposal['unit'] not in (record['unit'],'%' if scale else '') and unit(proposal['unit'])!=record.get('unit') and proposal['unit'].casefold() not in fragment.casefold():
        reject(key,'The proposed unit is unrelated to this request.')
    with localcontext() as ctx:
        ctx.prec=64
        base=Decimal(str(record['value']))
        delta=Decimal(str(parse(tokens[0])))
        if delta<0 and action!='set':reject(key,'Resolve the sign and direction of this relative change.')
        if action=='divide':
            if not delta:reject(key,'Division by zero is undefined.')
            result=base/delta
        elif action=='multiply':result=base*delta
        elif action=='add':result=base+delta
        elif action=='subtract':result=base-delta
        elif action=='increase_percent':result=base*(1+delta/100)
        elif action=='decrease_percent':result=base*(1-delta/100)
        else:result=delta
        if record['type']=='integer' and result!=result.to_integral_value():
            raise RoundingRequired(result)
        return parse(format(result,'f'),integer=record['type']=='integer',decimal='.')


def explain(ctx,language,preview=None):
    turn=ctx['interpret']
    ru=language=='ru'
    if preview is not None:
        return ('Без изменения плана получилось бы ' if ru else 'Without changing the plan, the value would be ')+str(preview)+'.'
    records=turn.get('observed_parameters',turn['accepted_parameters']) if turn['observed'] else ctx['parameters']
    count=next((p['value'] for p in records if p['id']=='group_rule'),None)
    if count is not None and not re.search(r'останов|ошиб|сбой|stopp|fail', ' '.join(turn['passages'].values()),re.I):
        selector=next((p['selector'] for p in records if p['id']=='group_rule' and p.get('selector')),None)
        if selector:
            field=selector['field']
            return (f'Для показа нужно не менее {count} строк с {field} > 0.' if ru else f'Visibility requires at least {count} rows with {field} > 0.')
        if ru:
            prefix='В последнем расчёте' if turn['observed'] else 'Расчёта ещё нет. По текущему правилу'
            return f'{prefix} показатель скрыт при числе наблюдений меньше {count}.'
        return ('In the last run' if turn['observed'] else 'No results yet. The current rule')+f' hides the measure below {count} observations.'
    return 'Причина не установлена. Уточните, какой результат проверить.' if ru else 'The cause is unknown. Which result should I check?'



def precision(ctx,task,proposal,key,text):
    from .task_measurements import matches
    from .validation import digest
    cmd=task_intent.formatting(task,text,AMOUNT.findall(text))
    if cmd.get('reason'):return
    existing=task['conditions']
    base=cmd.get('create') or next(p for p in existing if p['id']==cmd['parameter'])
    info=ctx['outline']
    facts=' '.join([info['goal'],*[a['text'] for a in info['answers']],
                    *[s.get('expected','') for s in info['stages']]])
    names={n for n in re.findall(r'\b[A-Za-z][\w.-]*\b',text) if matches(n,facts)
           and n.lower() not in ('only','for','decimal','places','report','in','the','digits','to','set','use')}
    name=proposal['component']
    if proposal['field'] or proposal['source'] not in ('',base['scope']):reject(key,'Formatting changes only the destination.')
    if not name:
        if SCOPE.search(text) or names:reject(key,'Preserve the exact requested component in component.')
        if proposal['target'] not in ('decimals',base['id']):reject(key,'Use the general format property.')
        if 'create' in cmd and proposal['action']!='set':return
        return cmd,base
    if not matches(name,facts) or names-{name}:return
    if re.search(r'\b(?:кроме|исключая|except)\b',text,re.I):return
    old=next((p for p in existing if p.get('subject')==task_intent.DECIMALS and
              p['scope']==base['scope'] and p.get('result')==name),None)
    if not old and 'create' in cmd and proposal['action']!='set':return
    prop=old or dict(id='digits_'+digest([base['scope'],name])[:16],subject=task_intent.DECIMALS,
            result=name,scope=base['scope'],label=base['label']+' · '+name,consumers=[],type='integer',value=base['value'])
    if proposal['target'] not in ('decimals',prop['id'],base['id']):reject(key,'Check the requested result.')
    return task_intent.command(task,prop,text,proposal['operand'],new=not old),prop


def population(ctx,task,key,prop,proposal,text,language):
    from .task_numbers import visibility
    from .task_measurements import matches
    if not prop or prop['id']!='group_rule':reject(key,'Use the actual visibility condition.')
    rule=visibility(text,known=True)
    if not rule or rule['action']!=proposal['action'] or parse(proposal['operand'])!=rule['threshold']:
        reject(key,'Keep the original count threshold and direction.')
    if not task_intent.visibility_target(task,text,prop) or proposal['component']:return
    cmd=task_intent.command(task,prop,text,rule['minimum'])
    cmd['predicate']=rule
    field=proposal['field']
    qualifier=text+' '+ctx['interpret'].get('resolution','')
    if not re.search(r'положительн\w*|positive',qualifier,re.I):
        if field or prop.get('selector') or not re.search(r'(?:наблюдени\w*|observations?)\s+(?:строго )?(?:больше|меньше|greater|less|[<>])',text,re.I):return
        return cmd
    sources=[f for f in ctx['outline']['inputs'] if field in f.get('column_names',[])]
    if len(sources)!=1 or proposal['method']!='positive':reject(key,'Use the exact field and positive predicate for the visibility count.')
    source=sources[0]
    explicit={k for k in source['column_names'] if matches(k,qualifier)}
    if explicit and explicit!={field}:reject(key,'Preserve the referenced comparison field.')
    facts=' '.join(a['text'] for a in ctx['outline']['answers'])
    if not explicit and not matches(field,facts):return
    label=('Минимум строк с ' if language=='ru' else 'Minimum records with ')+field+' > 0'
    n=rule['minimum']
    rule_text=(f'Если строк с {field} > 0 меньше {n}, скрывать показатель. База расчёта прежняя.' if language=='ru' else
               f'For fewer than {n} records with {field} > 0, hide the result. Preserve the original calculation base.')
    cmd.update(qualifier=dict(field=field,operator='gt',value=0,source=source['field']),label=label,rule_text=rule_text)
    return cmd


def addresses(text,records):
    words=task_intent.terms(text)
    labels={p['id']:task_intent.terms(' '.join([p['label'],p['id'],p.get('result',''),p.get('subject','')])) for p in records}
    vocabulary=set().union(*labels.values())
    keys=words.intersection(vocabulary)
    # Resolve grammatical variants only if the shared stem points to a single label.
    for word in words-vocabulary:
        matches={v for v in vocabulary if len(v)>=6 and len(word)>=6 and v[:5]==word[:5]}
        if len(matches)==1:keys.update(matches)
    return {k for k,v in labels.items() if keys and keys<=v}


def compile_turn(ctx,parts,dialogue):
    from . import task_measurements as library, task_semantics
    turn=ctx['interpret']
    lang=dialogue['response_language']
    task=dict(conditions=deepcopy(ctx['parameters']),plan=deepcopy(ctx['previous_plan']),edition=turn['edition'],dialogue=dialogue)
    policy=deepcopy(ctx.get('prior_policy',{}))
    commands=[]
    explanations=[]
    kept=[]
    protected=set()
    sequence={}
    outputs=[]
    created={}
    records={p['id']:p for p in task['conditions']}
    for key,proposal in parts.items():
        text=turn['passages'][key]
        action=proposal['action']
        target=proposal['target']
        if action=='keep':
            kept.append(text)
            protected.update(addresses(text,records.values()))
            if target in records:protected.add(target)
            continue
        if action=='question':
            explanations.append(turn.get('answers',{}).get(key) or explain(ctx,lang))
            continue
        if action in ('create','link','restrict'):
            if action in ('create','restrict'):
                sid=library.create(ctx,task['plan'],policy,key,proposal,lang)
                if sid:created[key]=sid
            else:sid=library.link(task['plan'],policy,text,proposal,created,key)
            if not sid:return dict(clarify=True,key=key)
            outputs.append(dict(parameter=sid,action=action,fragment=text,part=key,basis='interpretation'))
            continue
        prop=records.get(target)
        if action in ('show','hide'):
            cmd=population(ctx,task,key,prop,proposal,text,lang)
            if not cmd:return dict(clarify=True,key=key)
        else:
            if task_intent.FORMAT.search(text):
                fmt=precision(ctx,task,proposal,key,text)
                if not fmt:return dict(clarify=True,key=key)
                cmd,prop=fmt
            else:
                if proposal['field'] or proposal['component']:reject(key,'Do not invent a field or component for an existing parameter.')
                if SCOPE.search(text):return dict(clarify=True)
                named=addresses(text,records.values()) or addresses(turn.get('resolution',''),records.values())
                if named and target not in named:reject(key,'Use the explicitly named property, not another value.')
                if not prop or prop.get('subject')==task_intent.DECIMALS:
                    reject(key,'Name the actual measured property of this result.')
                explicit=measured_unit(text)
                if explicit and explicit!='%' and prop.get('unit')!=explicit:reject(key,'Select the property with the requested unit.')
                if explicit and explicit!='%':
                    named={p['id'] for p in records.values() if (not named or p['id'] in named) and p.get('unit')==explicit}
                if len(named)>1 or not named and sum(p['value']==prop['value'] for p in records.values())>1:
                    return dict(clarify=True)
                cmd=task_intent.command(task,prop,text,proposal['operand'])
            try:value=amount(key,text,proposal,prop)
            except RoundingRequired as exc:
                import math
                n=exc.args[0]
                options=[str(math.floor(n)),str(math.ceil(n))]
                answer=turn.get('resolution','').strip(' .')
                if answer not in options:return dict(clarify=True,key=key,rounding=options)
                value=int(answer)
            if action=='preview':
                explanations.append(explain(ctx,lang,value))
                continue
            cmd['patch']['value']=value
        cmd.update(basis='interpretation',action=action,operand=proposal['operand'],part=key)
        cmd.update(span=proposal.get('span'),utterance=proposal.get('utterance',0))
        pid=cmd['parameter']
        sequence.setdefault(pid,[]).append(deepcopy(cmd))
        plan,params=task_drafts.apply(task,[cmd])
        task.update(plan=plan,conditions=params)
        records={p['id']:p for p in params}
        commands=[c for c in commands if c['parameter']!=pid]
        if len(sequence[pid])>1:
            cmd.update(sequence=sequence[pid],expected=sequence[pid][0]['expected'])
        commands.append(cmd)
    for pid in sorted(protected.intersection(sequence)):
        label=records[pid]['label']
        old=sequence[pid][0]['expected']
        new=records[pid]['value']
        if old==new:continue
        response=next((x['text'] for x in reversed(turn.get('decisions',[])) if x['key']==pid+'.conflict'),None)
        if response:
            choices=AMOUNT.findall(response)
            if choices==[str(new)]:continue
            if choices==[str(old)] or not choices and re.search(r'остав|сохран|keep|unchanged',response,re.I):
                restore=task_intent.command(task,records[pid],response,old)
                task['plan'],task['conditions']=task_drafts.apply(task,[restore])
                commands=[c for c in commands if c['parameter']!=pid]
                continue
        return dict(clarify=True,decision=pid+'.conflict',question=(
            f'«{label}» — оставить {old} или установить {new}?' if lang=='ru' else
            f'{label} — keep {old} or set {new}?'))
    if outputs:
        task['plan'].setdefault('requirements',{})['deliverables']=list(dict.fromkeys(s['expected'] for s in task['plan']['steps']))
    plan,params=task['plan'],task['conditions']
    if outputs:
        params=conditions.prepare(plan,params,task['edition']+1,lang,source='owner')
    task_semantics.verify(plan,policy)
    for cmd in commands:
        if not any(p['id']==cmd['parameter'] and p['value']==cmd['patch']['value'] for p in params):
            reject(cmd['part'],'The final draft must retain the validated value and target.')
        if explanations and cmd['parameter']=='group_rule':
            n=cmd['patch']['value']
            explanations.append(f'В черновике минимум составит {n}.' if lang=='ru' else f'The proposed minimum is {n}.')
    result=dict(edits=[*commands,*outputs],kept=kept,explanation='\n'.join(dict.fromkeys(explanations)))
    if not outputs and not conditions.changes(plan,ctx['parameters'],params)['items']:
        return dict(result,unchanged=True)
    return dict(result,task_plan=plan,task_conditions=params,task_suggestions=ctx['task_suggestions'],task_policy=policy)
