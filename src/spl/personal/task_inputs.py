"""Chat attachments are evidence. Only an explicit, checked decision changes a slot."""
import re
from copy import deepcopy
from .validation import digest
from . import process_inputs


def working(task):
    return task.get('draft_files',task['files'])


def identities(task):
    return [(f['field'],digest(f['ref']),digest(f.get('source',{}))) for f in working(task)]


def roles(message):
    return [dict(name=message['attachment_metadata'][ref]['filename'],ref=ref,
                 role=message.get('attachment_roles',{}).get(ref,'reference'),message=message.get('id'),size=message['attachment_metadata'][ref].get('bytes'))
            for ref in message.get('attachments',[])]


def candidate(service,saved,field,entry):
    from .task_chat import error
    task=saved['task']
    old=next((f for f in working(task) if f['field']==field),None)
    if old is None:error('Review the current input.','task_revision_changed')
    scope=('chat',saved['id'])
    info=service.media.metadata(entry['ref'],scope)
    contract=task.get('file_contracts',{}).get(field) or old.get('header',{})
    required=task.get('plan',{}).get('requirements',{}).get('columns',{}).get(field,[])
    checked=dict(field=field,ref=entry['ref'],name=info['filename'],bytes=info['bytes'])
    if contract.get('mode')=='table' or required:
        name,header=process_inputs.inspect_header(service,entry['ref'],contract.get('options',{}),contract.get('format'),scope=scope)
        process_inputs.compare(name,set(contract.get('columns',[]))|set(required),header['columns'])
        checked.update(header=header)
    elif old.get('name') and old['name'].rpartition('.')[-1].casefold()!=info['filename'].rpartition('.')[-1].casefold():
        error('Choose an input of the same type.','process_file_contract')
    return checked


def propose(service,saved,field,entry,*,pending=None):
    from .task_chat import remember,finish_turn
    from .task_intent import requests
    from .task_turn import needs_interpretation
    from .task_drafts import apply
    task=saved['task']
    pending=pending or task['unresolved']
    replacement=candidate(service,saved,field,entry)
    rest=pending.get('remainder','')
    remember(task)
    task['draft_files']=[replacement if f['field']==field else deepcopy(f) for f in working(task)]
    for msg in saved['messages']:
        if msg.get('id')==entry.get('message'):
            msg.setdefault('attachment_roles',{})[entry['ref']]='replacement'
    edit=dict(parameter=field,basis='input',action='replace',fragment=pending.get('fragment',entry['name']),
              span=pending.get('span'),message=entry.get('message'),target=dict(field=field),
              expected=next(f['name'] for f in task['files'] if f['field']==field),patch=dict(value=entry['name']))
    task['edit_source']=dict(message=pending.get('message'),edits=[edit],remainder=rest)
    task.pop('unresolved',None)
    plan,records=deepcopy(task['plan']),deepcopy(task.get('conditions',[]))
    if rest:
        patch=None if needs_interpretation(task,rest) else requests(task,rest)
        if not patch or patch.get('reason') or patch.get('remainder'):
            task['input_remainder']=rest
            return False
        plan,records=apply(task,patch['edits'])
        for cmd in patch['edits']:
            for msg in reversed(saved['messages']):
                start=msg.get('content','').find(cmd['fragment'])
                if start>=0:
                    cmd.update(message=msg['id'],span=[start,start+len(cmd['fragment'])])
                    break
        task['edit_source']['edits'].extend(patch['edits'])
        task['edit_source']['ignored']=patch.get('ignored',[])
    task.setdefault('requests',[]).append({k:pending.get(k) for k in ('message','edition','text')})
    finish_turn(service,saved,dict(state='succeeded',task_plan=plan,
        task_conditions=records,task_suggestions=deepcopy(task.get('suggestions',{}))))
    return True


SWAP=re.compile(r'^\s*(?:замени(?:ть)?|подставь|replace|substitute|switch|ersetze|remplace|reemplaza)\s+',re.I)
FILE=re.compile(r'^(?:(?:рабоч\w*|текущ\w*|исходн\w*|входн\w*|the|working|input|current)\s+)*(?:книг\w*|файл\w*|таблиц\w*|вход\w*|документ\w*|источник\w*|данные|file|workbook|document|spreadsheet|input|datei|fichier|archivo)\b',re.I)
REFERENCE=re.compile(r'\b(?:пример\w*|образец|справк\w*|сравн\w*|образца|reference|example|compare)\b',re.I)


# Consume a complete file instruction, never just a matching verb.
# An unrecognised suffix can carry a condition or a different destination.
_POINTER=re.compile(r'(?:эт(?:от|у|о)|нов(?:ый|ую)|приложенн(?:ый|ую)|прикрепл[её]нн(?:ый|ую)|вложенн(?:ый|ую)|this|the attached|attached|new)(?:\s+(?:файл|книгу|таблицу|документ|file|one|workbook))?',re.I)
_GUARD=re.compile(r'(?:(?:но\s+)?не\s+запускай(?:\s+план)?|(?:название\s+не\s+меняй|не\s+меняй\s+название)|(?:but\s+)?do not (?:run|rename))[.!]?',re.I)
_CONDITION=re.compile(r'^(?:(?:но|but)\s+)?(?:только|если|когда|после|при|пока|без|до|вместо|лишь|сначала|only|if|unless|after|when|before|without|instead|nur|wenn|erst|si|après)\b',re.I)


def _simple_change(clause,slots,items):
    rest=SWAP.sub('',clause,count=1).strip().rstrip('.!').strip()
    # Match filenames as literals including spaces, before interpreting prose.
    def drop_slot(value):
        for key in sorted({f[k] for f in slots for k in ('field','label','name') if f.get(k)},key=len,reverse=True):
            m=re.match(re.escape(key)+r'(?=\s|$)',value,re.I)
            if m:return value[m.end():].strip()
        return value
    rest=drop_slot(FILE.sub('',rest,count=1).strip())
    if not rest:return True
    target=re.sub(r'^(?:на|этим|with|by|to|mit|par|por)\s+','',rest,flags=re.I).strip(' «»“”"')
    if _POINTER.fullmatch(target):return True
    return any(target.casefold()==item['name'].casefold() for item in items)


def route(service,saved,text):
    task=saved['task']
    message=saved['messages'][-1]
    items=roles(message)
    prior=task.get('unresolved',{})
    if not task.get('plan'):return False
    if items:message['attachment_roles']={e['ref']:'reference' for e in items}
    if task['phase'] not in ('review','choose','saved','ready','succeeded','clarify'):return False
    answering=prior.get('reason')=='input_slot'
    if answering:items=prior['items']+items
    items=list({item['ref']:item for item in items}.values())
    if not items or not task.get('files'):return False
    slots=working(task)
    def mentions(f,fragment):
        return any(re.search(r'(?<!\w)'+re.escape(n)+r'(?!\w)',fragment,re.I)
                   for n in (f.get('field'),f.get('label'),f.get('name')) if n)
    pieces=re.split(r'(?<=[.!?;])\s+|\n+|,\s+|\s+(?:и|and|puis|und|y)\s+',text.strip(),flags=re.I)
    # A shared verb can govern two objects. Keep the original fragment and
    # pass the other instruction on for review. An example is never an input.
    coordinated = None
    if len(pieces)==2 and not answering and not REFERENCE.search(text) and '?' not in text:
        if re.fullmatch(r'(?:обнови(?:ть)?|замени(?:ть)?|update|replace)\s+(?:название|заголовок|(?:the )?(?:title|name))',pieces[0],re.I):
            if re.fullmatch(r'(?:данные|файл|книгу|таблицу|(?:the )?(?:data|file|workbook|input))[.!]?',pieces[1],re.I):
                coordinated=pieces[1]
    def request(clause):
        if coordinated and clause==coordinated:return True
        match=SWAP.match(clause)
        if not match or '?' in clause:return False
        prose=clause
        for item in items:
            prose=re.sub(r'(?<!\w)'+re.escape(item['name'])+r'(?!\w)',' ',prose,flags=re.I)
        if REFERENCE.search(prose):return False
        tail=clause[match.end():]
        return bool(FILE.match(tail) or any(mentions(f,tail) for f in slots))
    selected=[s for s in pieces if request(s) or answering and any(mentions(f,s) for f in slots+items)]
    if not selected and not answering:return False
    clause=selected[0] if selected else ''
    matches=[f for f in slots if mentions(f,clause)]
    incoming=[f for f in items if mentions(f,clause)]
    if len(slots)==1 and (not answering or incoming):matches=slots
    if not incoming and len(items)==1:incoming=items
    tail=[s for s in pieces if s!=clause and s.strip()]
    if request(clause):
        # Unmarked second commands are not part of a file name.
        extra=re.search(r'\s+(?:установ\w*|постав\w*|минимум|максимум|увелич\w*|сниз\w*|set|increase|decrease|minimum|maximum)\b',clause,re.I)
        if extra:
            tail.append(clause[extra.start():].strip())
            clause=clause[:extra.start()]
    if answering and prior.get('remainder'):tail.insert(0,prior['remainder'])
    tail=[s for s in tail if not _GUARD.fullmatch(s.strip())]
    if ((request(clause) and clause!=coordinated and not _simple_change(clause,slots,items))
            or any(_CONDITION.match(s.strip()) for s in tail)):
        task.update(unresolved=dict(reason='input_constraint',text=text,message=message.get('id'),
                    edition=task['edition'],names=[i['name'] for i in items]),revision=task['revision']+1)
        return True
    span=text.find(clause)
    pending=dict(reason='input_slot',items=items,text=text,message=message.get('id'),edition=task['edition'],
                 fragment=clause,span=[span,span+len(clause)],remainder=' '.join(tail),
                 slots=[dict(id=f['field'],name=f.get('label') or f['name']) for f in slots])
    if answering:
        pending.update(origin=prior.get('origin',prior.get('message')),fragment=prior.get('fragment',prior['text']),span=prior.get('span'))
    if clause and not request(clause):
        # A slot name resolves only the reference, never an edit in the same clause.
        extra=clause
        for f in slots+items:
            for n in (f.get('field'),f.get('label'),f.get('name')):
                if n:extra=re.sub(re.escape(n),' ',extra,flags=re.I)
        if extra.strip(' .,:;—-'):
            pending['remainder']=' '.join([extra.strip(),*tail])
    if len(selected)>1:
        task.update(unresolved=dict(reason='split',text=text,remainder=text,message=message.get('id'),edition=task['edition']),revision=task['revision']+1)
        return True
    if len(matches)==len(incoming)==len(selected)==1:
        return propose(service,saved,matches[0]['field'],incoming[0],pending=pending)
    task.update(unresolved=pending,revision=task['revision']+1)
    return True


def difference(before,after):
    prior={f['field']:f for f in before}
    return [dict(field=f['field'],before=prior[f['field']]['name'],after=f['name'],
                 size=f.get('bytes'),sheet=f.get('header',{}).get('options',{}).get('sheet'),
                 version=digest(f['ref'])[:8],previous=digest(prior[f['field']]['ref'])[:8])
            for f in after if f['field'] in prior and prior[f['field']]['ref']!=f['ref']]


def approve(service,saved):
    from .task_chat import error
    task=saved['task']
    if 'draft_files' not in task:return
    changes=difference(task['files'],working(task))
    if changes!=task['total_change'].get('inputs'):error('Review the latest inputs.','task_revision_changed')
    for change in changes:
        field=change['field']
        entry=next(e for e in working(task) if e['field']==field)
        if candidate(service,saved,field,entry)!=entry:error('Review the latest inputs.','task_revision_changed')
    task['files']=task.pop('draft_files')
    if changes:task['files_changed']=True

