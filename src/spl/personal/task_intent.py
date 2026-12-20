"""Address an edit against the live draft before assigning its value."""
import re

from . import task_conditions as conditions
from .task_numbers import AMOUNT, parse, unit, visibility, GROUP, SHOW, HIDE, PREDICATE
from .validation import digest, new_id

DECIMALS='presentation.decimals'
FORMAT=re.compile(r'\b(?:знак\w*|разряд\w*|точност\w*|decimal(?:s| places)?|Nachkommastellen)\b',re.I)
REPORT=re.compile(r'\b(?:отч[её]т\w*|reports?|Bericht\w*)\b',re.I)
WORDS=dict(zip('ноль один два три четыре пять шесть семь восемь девять десять'.split(),range(11)))
WORDS.update(zip('zero one two three four five six seven eight nine ten'.split(),range(11)))
CONCEPTS={
    'min':r'миним(?:ум\w*|альн\w*)|min(?:imum)?',
    'max':r'максим(?:ум\w*|альн\w*)|max(?:imum)?',
    'price':r'цен[аыеуой]*|prices?', 'duration':r'длин[аыуеой]*|длительность|duration|length',
    'count':r'количеств[оаеу]|числ[оаеу]|counts?',
    'share':r'дол[яюиеь]|shares?|rates?',
}
def terms(text):
    words=set(re.findall(r'\w+',text.casefold().replace('ё','е')))
    for key,pattern in CONCEPTS.items():
        matched={w for w in words if re.fullmatch(pattern,w)}
        if matched:
            words-=matched
            words.add(key)
    return words-{'для','при','the','and','with','на','по','до','из','от','или','и','в','с','a','of'}


def address(p):
    return dict(stage=p.get('scope'),result=p.get('result',p.get('scope')),
                property=p.get('subject') or p['id'],parameter=p['id'],population=p.get('population'))


def command(task,p,clause,raw,*,new=False,basis='property'):
    return dict(parameter=p['id'],expected=p['value'],unit=p.get('unit'),patch=dict(value=raw),
                origin='message',fragment=clause,target=address(p),edition=task.get('edition'),
                basis=basis,**({'create':p} if new else {}))


def formatting(task,clause,amounts):
    if re.search(r'перед (?:расч|вычисл)|до (?:расч|вычисл)|before (?:comput|calcul)',clause,re.I):
        return dict(reason='operator')
    rows=[s for s in task.get('plan',{}).get('steps',[]) if s.get('role')=='report']
    if not REPORT.search(clause) or re.search(r'\b(?:csv|таблиц\w*|график\w*|chart|table)\b',clause,re.I):
        return dict(reason='target')
    if len(rows)>1:
        rows=[s for s in rows if s['id'] in re.findall(r'\w+',clause) or
              s.get('expected') and s['expected'].casefold() in clause.casefold()]
    if len(rows)!=1:return dict(reason='target')
    sid=rows[0]['id']
    if not amounts:amounts=[str(WORDS[w]) for w in re.findall(r'\w+',clause.casefold()) if w in WORDS]
    if len(amounts)!=1:return dict(reason='number')
    value=parse(amounts[0],integer=True)
    if not 0<=value<=15:return dict(reason='number')
    known=[p for p in task.get('conditions',[]) if p.get('subject')==DECIMALS and p['scope']==sid and not p.get('result')]
    if len(known)>1:return dict(reason='target')
    language=task.get('dialogue',{}).get('response_language')
    label={'ru':'Знаков после запятой в отчёте','de':'Nachkommastellen im Bericht'}.get(language,'Decimal places in report')
    record=known[0] if known else dict(id='digits_'+digest(sid)[:16],subject=DECIMALS,
              type='integer',scope=sid,value=value,label=label,consumers=[])
    return command(task,record,clause,amounts[0],new=not known)


def numeric(task,clause,amounts):
    attrs=[p for p in task.get('conditions',[]) if p['type'] in ('integer','number')]
    words=terms(clause)
    labels={p['id']:terms(' '.join([p['label'],p['id'],p.get('subject',''),p.get('result','')])) for p in attrs}
    named=words & set().union(*labels.values())
    named={w for w in named if not w.isdigit()}
    options=[p for p in attrs if named and named<=labels[p['id']]]
    follow=re.fullmatch(r'\s*(?:(?:лучше|вместо этого|instead|rather)\s+)?[\d., +−-]+\s*',clause,re.I)
    change=re.search(r'замен|измени|постав|изменить|вместо|change|instead|set to',clause,re.I)
    if not named and not follow and (not change or conditions.comparisons([clause])):return
    if re.search(r'строго |>|<|[≥≤]|больше|меньше|более|менее|greater than|less than',clause,re.I) and any(
            p.get('effect')=='suppress' for p in options):return dict(reason='operator')
    if len(amounts)>2:return dict(reason='number')
    values=[parse(x) for x in amounts]
    basis='property'
    if not named:
        if len(values)==2 and change:
            options=[p for p in attrs if p['value']==values[0]]
            basis='previous'
        elif follow and task.get('pending_review'):
            recent=task.get('last_change',{}).get('items',[])
            if len(recent)==1:options=[p for p in attrs if p['id']==recent[0]['id']]
            basis='continuation'
        if not options:return dict(reason='target')
    units=unit(clause)
    if named and named <= {'min','max','duration','count'} and options:
        # A generic property cannot silently swallow another object in the same clause.
        descriptor=re.sub(r'\b(?:измен\w*|постав\w*|остав\w*|уменьш\w*|увелич\w*|установ\w*|сделай|change|set|keep|reduce|to|from|instead)\b',' ',clause,flags=re.I)
        unknown=terms(descriptor)-named
        if any(len(w)>2 and w.isalpha() and not unit(w) for w in unknown):return dict(reason='target')
    if units and options:
        options=[p for p in options if p.get('unit')==units]
        if not options:return dict(reason='unit')
    if not options:return dict(reason='target')
    if len(values)==2:
        spans=list(AMOUNT.finditer(clause))
        if not re.fullmatch(r'\s*(?:на|до|to|→|->)\s*',clause[spans[0].end():spans[1].start()],re.I):
            return dict(reason='number')
        options=[p for p in options if p['value']==values[0]]
        if not options:return dict(reason='previous')
    if len(options)!=1:return dict(reason='target',options=[p['id'] for p in options],value=amounts[-1])
    p=options[0]
    if re.search(r'остав\w*|\bkeep\b',clause,re.I) and p['value']!=values[-1]:return dict(reason='previous')
    result=command(task,p,clause,amounts[-1],basis=basis)
    comparisons=conditions.comparisons([clause])
    if comparisons and p.get('effect') in ('include','exclude','reject'):
        op=comparisons[-1]['operator']
        if p.get('operator')!=op:
            if not p.get('operator_input'):return dict(reason='operator')
            result['patch']['operator']=op
    return result


def visibility_target(task,clause,record):
    """An elided subject is valid only for a bare continuation of a single rule."""
    if not re.search(GROUP,clause,re.I):
        tail=re.sub(SHOW+'|'+HIDE,' ',clause,flags=re.I)
        tail=PREDICATE.sub(' ',tail)
        tail=AMOUNT.sub('',tail)
        return not (terms(tail)-{'при','если','и','меньше','только','строго','when','if','only','or','less'})
    prior=task.get('plan',{}).get('requirements',{}).get('group_rule','')
    named=re.search(r'(?:'+HIDE+'|'+SHOW+r')\s+(?:только\s+)?(.+?)\s+(?:в групп\w*|при|если|когда|in groups?|when|if)\b',clause,re.I)
    if not named:return True
    measure=terms(named[1])-{'только','only'}
    return not measure or bool(measure & terms(prior+' '+record['label']+' '+record.get('result','')))


def requests(task,text):
    if task['phase'] not in ('review','ready','choose','saved','succeeded'):return
    if '?' in text and len(re.split(r'(?<=[.!?;])\s+|\n',text.strip()))==1 and (AMOUNT.search(text) or FORMAT.search(text)):return dict(reason='unchanged')
    existing=[p for p in task.get('conditions',[]) if p.get('effect')=='suppress' and p.get('unit')=='count']
    blocks=re.split(r'(?<=[.!?;])\s+|\n|,\s*(?!(?:если|когда|if|when)\b)(?=[а-яa-z])|\s+и\s+(?!(?:меньше|больше)\b)(?=\D)',text.strip(),flags=re.I)
    edits=[]
    remainder=[]
    ignored=[]
    for clause in blocks:
        if re.search(r'ничего не меня|остальн\w* (?:сохрани|остав)|nothing else|keep (?:the )?rest|не (?:меняй|изменяй|трогай|изменять)|do not change|don.t change',clause,re.I):
            ignored.append(clause)
            continue
        amounts=AMOUNT.findall(clause)
        try:
            rule=visibility(clause,known=True) if existing and amounts else None
            if rule:
                if len(existing)>1 or existing[0]['id']!='group_rule':return dict(reason='target')
                if not visibility_target(task,clause,existing[0]):return dict(reason='target')
                item=command(task,existing[0],clause,str(rule['minimum']),basis='predicate')
                item['predicate']=rule
            elif FORMAT.search(clause) and (amounts or REPORT.search(clause)):
                item=formatting(task,clause,amounts)
            elif amounts and task.get('conditions'):
                item=numeric(task,clause,amounts)
            else:item=None
        except ValueError as exc:return dict(reason='operator' if str(exc)=='operator' else 'number')
        if item and item.get('reason'):
            if len(blocks)>1:item.pop('options',None)
            return item
        if item:edits.append(item)
        elif clause:remainder.append(clause)
    if not edits:
        if ignored and not remainder:return dict(reason='unchanged')
        return
    if len({e['parameter'] for e in edits})!=len(edits):return dict(reason='target')
    return dict(edits=edits,remainder=' '.join(remainder),ignored=ignored)


def verify_proposal(context,plan):
    """Do not repair a wrong address by overwriting the model's value."""
    prior={p['id']:p for p in context.get('parameters',[])}
    for p in plan.get('parameters',[]):
        old=prior.get(p['id'])
        if old and (address(p)!=address(old) or not conditions.same(p['value'],old['value']) or
                    p.get('operator')!=old.get('operator') or p['consumers']!=old['consumers']):
            conditions.conflict(p['id'])


def record(task,change,prior,plan):
    pending=task.pop('edit_source',{})
    commands={e['parameter']:e for e in pending.get('edits',[])}
    def entry(action,target,before,after,cmd):
        source=pending.get('message') or (task.get('requests') or [{}])[-1].get('message')
        return dict(id=new_id(),message=cmd.get('message') or source,span=cmd.get('span'),sequence=cmd.get('sequence'),fragment=cmd.get('fragment',pending.get('remainder','')),
                    revision=task.get('revision'),edition=task['edition'],action=cmd.get('action',action),target=target,
                    attempt=pending.get('attempt'),model=pending.get('model'),operand=cmd.get('operand'),part=cmd.get('part'),
                    before=before,proposed=after,basis=cmd.get('basis',cmd.get('origin','proposal')),
                    status='applied' if before!=after else 'unchanged',affected=change['affected'])
    log=[]
    for clause in pending.get('ignored',[]):
        log.append(entry('keep',dict(task=task.get('id')),None,None,dict(fragment=clause,basis='negation')))
    for item in change['items']:
        if item['after'] is None:
            log.append(entry('remove',address(item['before']),item['before'],None,{}))
            continue
        p=item['after']
        log.append(entry('update' if item['before'] else 'add',address(p),item['before'],p,commands.pop(p['id'],{})))
    structural={k:commands.pop(k) for k in list(commands) if commands[k].get('action') in ('create','link')}
    for e in commands.values():
        log.append(entry('keep',e.get('target'),e.get('expected'),e.get('patch',{}).get('value',e.get('expected')),e))
    before={s['id']:s for s in (prior or {}).get('plan',{}).get('steps',[])}
    after={s['id']:s for s in plan['steps']}
    for action,key in [('add','added'),('remove','removed'),('update','edited')]:
        for sid in change[key]:
            old,new=before.get(sid),after.get(sid)
            def description(s):
                return {k:s[k] for k in ('goal','expected','depends') if k in s} if s else None
            if description(old)==description(new):continue
            log.append(entry(action,dict(stage=sid,result=sid,property='output'),description(old),description(new),structural.get(sid,{})))
    task['edit_log']=log

