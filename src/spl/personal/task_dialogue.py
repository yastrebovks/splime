"""Bounded, cited edits. Data from a model never grants authority."""
from copy import deepcopy
import re

from .database import encode
from .dialogue import accepts,rule
from .validation import new_id
from .task_outline import obj,string,array
from .task_turn import ACTIONS,reject
from .task_instructions import POLICY,TURN,ASK,INDEPENDENT
from .task_protocol import repair_request,safe_text


def choice(values):
    return dict(type='string',enum=list(dict.fromkeys(values)))


def schema(info,turn=None):
    keys=[p['id'] for p in info['parameters']]
    stages=[s['id'] for s in info['stages']]
    fields=[k for f in info['inputs'] for k in f.get('column_names',[])]
    field=choice(['',*fields]) if len(fields)<=96 else string(128)
    operand=string(48)
    if turn:
        from .task_numbers import AMOUNT
        from .task_intent import WORDS
        text=' '.join([turn['original'],*(d['text'] for d in turn['decisions'])])
        tokens=AMOUNT.findall(text)
        tokens.extend(str(WORDS[w]) for w in re.findall(r'\w+',text.casefold()) if w in WORDS)
        if re.search(r'\b(?:вдвое|удво\w*|наполовину|пополам|half|halve\w*|halbier\w*|double|twice)\b',text,re.I):
            tokens.append('2')
        if 0<len(tokens)<=48:operand=choice(['',*tokens])
    predicate=obj(field=field,operator=choice(['eq','ne','lt','le','gt','ge']),value=string(128))
    action=obj(citation=string(2048),action=choice([*ACTIONS,'restrict']),
               target=choice(['',*keys,*stages,'decimals']),operand=operand,unit=string(24),
               source=choice(['',*stages,*('p'+str(i) for i in range(1,17))]),
               field=field,method=string(64),component=string(96),
               filters=array(predicate,8))
    action['properties']['fact']=obj(property=choice(['value','count','parameter','status']),
        run=string(24),version=string(16),successful=dict(type='boolean'))
    return obj(intents=array(action,16),decision=string(72),question=string(320))


WIRE="""Return intents in user order. Cite the exact shortest complete clause including restrictions for each action. Cover the full message and each subsequent answer, including extra requests. Do not combine two numeric commands into one citation. Preserve negations, scope and group identifiers. For successive edits of one property use the same target in chronological order. Use empty strings and [] for unused fields. Copy the numeric operand, not the new value. For an implicit factor give its numeric equivalent. Use divide for a reduction by a factor, subtract for a decrement, set for an absolute value, add only for numeric addition. For preview put the operation in method.
For arithmetic on an existing property use target, action, operand and citation. Leave field, method, component and source empty. For preview keep its operation in method. Never use a property ID as a column or component.
Use question for a request about a result, with the matching stage or condition as target. For questions only, include fact with property value, count (sample size), parameter (condition actually used), or status. Set run to an explicit one-based number as a string, first, previous, latest, or empty. Copy only explicit version numbers. Set successful true only when explicitly requested. Use field, method and filters for the exact metric and population. Do not invent values. Use keep for explicit preservation and reference-only material. For decimal formatting use target decimals and component for a specific result. Use create for a new computed output, restrict to change the scope of an existing output. For these, use the producing stage ID as source, an input field and canonical method identifier. A subgroup is a filters entry naming the grouping field, operator and exact value. Keep operand empty for new outputs. For link use source p1, p2 etc. referring to the new intent.
Only if a material decision is missing, return a short localized question for the user and a stable decision key (target.property). Otherwise leave question and decision empty. A question asked BY the user is an intent and does not belong in the question field."""


def request(run):
    ctx=run['chat_context']
    turn=ctx['interpret']
    info=ctx['outline']
    independent=bool(run.get('independent'))
    envelope=dict(current=turn['original'],parameters=info['parameters'],accepted=turn['accepted_parameters'],
        inputs=[dict(field=f['field'],columns=f.get('column_names',[])[:128]) for f in info['inputs']],
        stages=[{k:s.get(k) for k in ('id','role','goal','depends')} for s in info['stages']],
        grouping_fields=ctx.get('prior_policy',{}).get('groups',[]),attachments=turn.get('references',[]),decisions=turn['decisions'],focus=turn['focus'],
        runs=[dict(number=r['number'],version=r.get('version')) for r in turn.get('run_refs',[])],selection=ctx.get('selected_outcomes'))
    if not independent and run.get('turn_partial'):envelope['provisional']=run['turn_partial']
    role=INDEPENDENT if independent else TURN+('\n'+ASK if turn['decisions'] else '')
    messages=[dict(role='system',content='\n'.join((POLICY,role,WIRE,rule(run['dialogue'])))),
              dict(role='user',content=encode(envelope))]
    if independent:
        messages[0]['content']+='\nExtract each obligation from its own shortest supporting clause. A restriction on an output belongs only to its producing action. Never copy a filter onto a set, add, subtract, divide, multiply or keep intent. For a new output use an empty target. Separate the evidence for a parameter change from the evidence for a new output.'
    else:repair_request(run,messages)
    return 'interpret',messages,schema(info,turn)


def ask(agents,run,key,question,parts,options=()):
    facts=run['chat_context']['interpret']['decisions']
    if any(x['key']==key for x in facts):
        reject('','Use the previous answer to this decision. Only ask about a distinct unresolved property.')
    if not question.strip() or not accepts(question,run['dialogue']) or not safe_text(question):
        reject('','Ask a concise question in the dialogue language.')
    agents._update(run['id'],decision_key=key,turn_partial=parts,independent=None)
    return dict(id=new_id(),name='ask_user',arguments=dict(question=question,**({'options':list(options)} if options else {})))


def obligations(parts):
    return sorted((v['action'],v['target'] if v['action'] not in ('keep','create') else '',
                   v['operand'],v['source'],v['field'],v['method'],v['component'],encode(v.get('filters',[])))
                  for v in parts.values() if v['action'] not in ('keep','question'))


def bind_evidence(texts,parts,ctx):
    """Map speech to instructions before interpreting their effects. A quote is not permission."""
    from .task_numbers import AMOUNT
    from .task_changes import addresses
    from .task_turn import BOUNDARY
    from .task_measurements import named_method
    if len(parts)>16:reject('','Split the turn. Keep all remaining requests visible.')
    covered=[[False]*len(t) for t in texts]
    cursor=(-1,-1)
    for key,v in parts.items():
        citation=v['citation'].strip()
        places=[(i,m.start()) for i,t in enumerate(texts) for m in re.finditer(re.escape(citation),t)] if citation else []
        if not places:reject(key,'Copy the exact words from the original message or an answer.')
        i,start=next(((i,j) for i,j in places if not all(covered[i][j:j+len(citation)])),places[0])
        if v['operand'] and len(AMOUNT.findall(citation))>1 and not re.search(r'\b(?:с|from)\s+\d',citation,re.I):
            # Split a shared citation only at an independently delimited command.
            clauses=re.split(r'(?<=[.!?;])\s+|,\s*(?=(?:затем|потом|нет|then|а |лучше))|\s+(?:и|and)\s+',citation,flags=re.I)
            candidates=[s for s in clauses if AMOUNT.findall(s)==[v['operand']]]
            if len(candidates)!=1:reject(key,'Use a separate, unambiguous clause for each operand.')
            start+=citation.index(candidates[0])
            citation=candidates[0]
        end=start+len(citation)
        if (i,start)<cursor and v['action'] not in ('link','keep','question'):
            reject(key,'Preserve the chronological order of the original edits.')
        cursor=(i,start)
        v.update(citation=citation,utterance=i,span=[start,end])
        covered[i][start:end]=[True]*len(citation)
        if v['action'] not in ('question','preview','keep','clarify'):
            prefix=texts[i][:start]
            if (re.search(r'\b(?:не|not|никогда|never|если|if|nicht|kein)\s*$',prefix,re.I)
                    or texts[i][end:].lstrip().startswith('?')):
                reject(key,'A question, condition or prohibition does not authorize an edit.')
        if v['action']=='keep' and re.search(r'\b(?:замени\w*|добав\w*|установ\w*|постав\w*|replace|set|add)\b',citation,re.I) and not re.search(r'\b(?:не|not|never)\b',citation,re.I):
            reject(key,'Account for the change instead of marking it as preservation.')
        if v['action'] in ('set','add','subtract','multiply','divide','increase_percent','decrease_percent','points'):
            if len([part for part in BOUNDARY.split(citation) if re.search(r'\w',part)])>1:
                reject(key,'Use one citation per change. Keep unprocessed clauses separate.')
            if any(named_method(s) and re.search(r'добав|вычисл|рассчит|calculate|compute',s,re.I) for s in BOUNDARY.split(citation)):
                reject(key,'Account for the separate output request.')
    for i,text in enumerate(texts):
        missing=''.join(' ' if used else c for c,used in zip(text,covered[i]))
        missing=re.sub(r"\b(?:and|but|then|затем|потом|но|пожалуйста|please|bitte|veuillez|por favor|und|et|и|а|y)\b",' ',missing,flags=re.I)
        if not re.search(r'[\w%+−<>]',missing):continue
        if i:
            # A direct label answer may resolve a previous clause without being another action.
            targets=addresses(missing,ctx.get('parameters',[]))
            if (len(targets)==1 and targets.intersection(v['target'] for v in parts.values())
                    and not re.search(r'\d|[?!]|добав|установ|измен|кроме|только|не\b|add|only|except',missing,re.I)
                    and len(missing.strip().strip('.').split())<=5):continue
            decision=ctx['interpret']['decisions'][i-1]['key']
            if re.fullmatch(r'\s*\d+[. ]*',missing) and (decision=='rounding' or decision.endswith('.conflict')):continue
        reject('','Cite each material instruction from message '+str(i+1)+', including any new request, negative or restriction in an answer.')


def resolve(agents,run,reply):
    ctx=run['chat_context']
    turn=ctx['interpret']
    actions=reply['intents']
    parts={'p'+str(i+1):dict(v) for i,v in enumerate(actions)}
    if reply['question'].strip():
        return ask(agents,run,reply['decision'] or 'target',reply['question'],parts)
    if not parts:reject('','Account for each user instruction.')
    texts=[turn['original'],*[d['text'] for d in turn['decisions']]]
    bind_evidence(texts,parts,ctx)
    edits={}
    for key,v in parts.items():
        citation=v['citation']
        if v['filters'] and v['action'] not in ('create','restrict','question'):
            if run.get('independent'):
                ru=run['dialogue']['response_language']=='ru'
                return ask(agents,run,'selection.scope',
                    'К какой части задачи относится отбор записей? Уточните, для какого результата он нужен.' if ru else
                    'Which part of the task should use the selected records? Specify the result to restrict.',run['independent'])
            reject(key,'Separate the parameter edit from the output restriction. Use a separate citation for each. Only the restricted output takes a filter.')
        records=ctx.get('parameters',[])
        prop=next((p for p in records if p['id']==v['target']),None)
        if not prop and v['component'] and v['action'] in ('add','subtract','set','divide','multiply','increase_percent','decrease_percent'):
            # Some providers address a property by its owning stage and a
            # component ID. Both references and the owner's words must agree.
            from .task_changes import addresses
            candidate=next((p for p in records if p['id']==v['component'] and p['scope']==v['target']),None)
            if candidate and addresses(citation,records)=={candidate['id']}:
                prop=candidate
                v['target']=prop['id']
        if v['action'] in ('set','add','subtract','multiply','divide','increase_percent','decrease_percent','points'):
            # Only distinct occurrences authorize repeated operations. Check
            # spans after splitting multi-clause quotations, including substrings.
            start,end=v['span']
            spans=edits.setdefault((v['utterance'],v['target']),[])
            if any(start<right and left<end for left,right in spans):
                reject(key,'This instruction was already used for this parameter. Cite a distinct occurrence or remove the duplicate.')
            spans.append((start,end))
        if prop and v['action'] not in ('create','restrict','show','hide','link','question','keep'):
            if v['source'] and v['source']!=prop['scope']:
                reject(key,'Do not change the owning stage of a parameter.')
            if v['field'] in (v['target'],'value'):v['field']=''
            if v['component']==v['target']:v['component']=''
            if v['method']==v['action']:v['method']=''
            v['source']=''
        if v['action']=='question':
            if v['operand']:reject(key,'Return a reference, never an invented observation.')
            from .task_observations import query
            v['query']=query(v,citation)
            v.update(field='',method='',component='')
        if v['action']=='keep':
            if v['operand'] and v['operand'] not in citation:reject(key,'Keep the original property unchanged.')
            v.update(field='',method='',component='',operand='')
    # A preservation intent grants no mutation. It cannot consume a question
    # about an observed result, even when both share one citation.
    for question in re.finditer(r'[^?!\n]+[?]',texts[0]):
        phrase=question[0].strip()
        if not any(v['action']=='keep' and phrase in v['citation'] for v in parts.values()):continue
        if any(v['action'] in ('question','preview') and v['citation'].rstrip('?') in phrase for v in parts.values()):continue
        if len(parts)>=16:reject('','Account for the question separately.')
        parts['p'+str(len(parts)+1)]=dict(citation=phrase,span=list(question.span()),action='question',
            target='',operand='',unit='',source='',field='',method='',component='',filters=[])
    turn['passages']={k:v['citation'] for k,v in parts.items()}
    if run.get('independent'):
        primary=run['independent']
        agents._update(run['id'],independent=None)
        if obligations(primary)!=obligations(parts):
            ru=run['dialogue']['response_language']=='ru'
            return ask(agents,run,'selection.scope',
                       'Какие записи включить в новый результат? Уточните поле и условие отбора.' if ru else
                       'Which records should the new result include? Specify the field and the selection rule.',primary)
        parts=primary
        turn['passages']={k:v['citation'] for k,v in parts.items()}
    elif any(v['filters'] or v['action']=='restrict' for v in parts.values()):
        agents._update(run['id'],independent=deepcopy(parts),plan_diagnostic=None)
        agents._event(run['id'],'obligation_check',count=len(parts))
        return
    return parts

