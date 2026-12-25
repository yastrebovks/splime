"""Plan controls are local. Only an explicit revision-bound command may run a graph."""
from copy import deepcopy
import re

from .local_python.service import PythonFailure
from .task_projection import helper_instruction, same_operation
from .validation import digest


# Match the complete turn, never a fragment inside an edit or a file name.
_NUMBER = r'(?:[№#] *|номер |no\.? )?[0-9]+'
_PLAN = rf'(?:план[а]?|plan)(?: {_NUMBER})?'
_AGREE = (rf'(?:{_PLAN} (?:принят|подходит|согласован|утвержд[её]н|верный|утверждаю|одобряю)'
          r'|вс[её] (?:верно|правильно|хорошо|так)|утверждаю|подтверждаю|соглас(?:ен|на|овано)(?: с планом)?|одобряю'
          r'|да|ок|окей|хорошо|верно|правильно|(?:i )?(?:approve|confirm)|approved|yes|ok(?:ay)?|looks good|alles richtig|einverstanden|ja)')
_START = (r'(?:действуй(?:те)?|начни(?:те)?|давай(?:те)?(?: приступим| начн[её]м)?|приступай(?:те)?|приступаем'
          r'|запус(?:кай|кайте|ти|тите|кать|тить|каем|к)|выполн(?:и|ите|яй|яйте|ить)|начинай(?:те)?|начинать'
          r'|поехали|продолж(?:ай(?:те)?|ить)|старт(?:уем)?|впер[её]д|(?:go ahead|proceed|start|run|execute|continue|move on)(?: it)?(?: now)?'
          r'|los geht[\x27’]?s|starten(?: sie)?|weiter)')
_OBJECT = (rf'(?: (?:этот |текущий |утвержд[её]нный |the (?:current )?|this )?(?:{_PLAN}|[0-9]+-й план'
           r'|процесс|задачу|работу|его|е[её]|(?:к )?выполнени[ею](?: плана)?|к работе|process|task|workflow))?')
_CONTROL = re.compile(rf'(?:(?:{_AGREE}){_OBJECT} )?(?:(?:пожалуйста|please|bitte|давай|можно|можешь|{_PLAN}) )?'
                      rf'(?P<verb>{_START}|{_AGREE}){_OBJECT}(?: пожалуйста| please| bitte)?')
_STATUS = re.compile(r'(?:где кнопка (?:[«"]?запустить план[»"]?|запуска)|что помешало запустить план|(?:покажи |какой )?(?:текущий )?статус(?: (?:у )?плана)?'
                     r'|что (?:сейчас )?(?:происходит|выполняется)|какой (?:сейчас )?статус|статус(?: плана| выполнения)?|что (?:делать )?дальше'
                     r'|как запустить (?:этот )?(?:план|процесс)|есть прогресс|какой шаг сейчас|ну что там|как дела с задачей|зависло'
                     r'|почему (?:нельзя запустить|не запускается|нет кнопки запуска)(?: план| процесс)?|(?:what is the )?status'
                     r'|what[\x27’]?s happening|what[\x27’]?s next|why can[\x27’]?t i run(?: the plan)?)')
_APPROVAL_MARK = r'(?:👍[🏻-🏿]?|🚀|✅)\ufe0f?'

def _control_text(text):
    # Strip only affirmative decoration. Question marks and qualifiers stay visible.
    clean=' '.join(text.casefold().split()).strip(' .!…')
    clean=re.sub(rf'^(?:{_APPROVAL_MARK} *)+|(?: *{_APPROVAL_MARK})+$','',clean)
    clean=re.sub(r'(?<=no)\.(?= *[0-9])','',clean)
    return re.sub(r'\s*(?:[,!;.]+|[—–]|\s-\s)\s*',' ',clean).strip()


def local_control(saved,text):
    task=saved['task']
    msg=saved['messages'][-1]
    if not task.get('plan') or msg.get('attachments') or len(text)>256:
        return False
    clean=_control_text(text)
    if _STATUS.fullmatch(clean.rstrip('?! ')):
        kind='status'
    elif match:=_CONTROL.fullmatch(clean):
        kind='start' if re.fullmatch(_START,match['verb']) else 'agree'
    else:
        return False
    # Record the request with its historical state, without amending the
    # approved plan, owner requirements, approval receipts or execution rights.
    msg['task_control']=dict(kind=kind,edition=task['edition'],phase=task['phase'],
                             accepted=task.get('accepted')==task['edition'],
                             blocked=bool(task.get('validation_code') or task.get('unresolved')))
    requested=re.findall(r' (?:[№#] *)?([0-9]+)\b',clean)
    if requested and any(int(n)!=task['edition'] for n in requested):
        number=next(n for n in requested if int(n)!=task['edition'])
        msg['task_control'].update(mismatch=True,requested_edition=int(number) if len(number)<16 else number,blocked=True)
    task['revision']+=1
    return True


def event(run):
    """Small public outcome for old and new attempts, never raw model output."""
    ctx=run.get('chat_context') or {}
    prior=(ctx.get('previous_plan') or {}).get('steps',[])
    edition=ctx.get('edition')
    if type(edition)!=int:return None
    kind='edit' if edition else 'plan'
    result=dict(kind=kind,edition=edition)
    author=ctx.get('authoring')
    if author:
        result['kind']='agent' if author.get('kind')=='agent' else 'draft'
        sid=author.get('step',{}).get('id')
        if isinstance(sid,str):result['step_id']=sid
        result['position']=next((i for i,s in enumerate(prior,1) if s['id']==sid),None)
    elif run.get('state')=='succeeded' and run.get('task_plan'):
        rows=run['task_plan']['steps']
        result.update(edition=edition+1,count=len(rows),
                      changed=[i for i,r in enumerate(rows,1) if i>len(prior) or prior[i-1]!=r])
    elif run.get('state')=='succeeded':
        result['kind']='reply'
    elif run.get('plan_diagnostic'):
        issues=run['plan_diagnostic'].get('issues') or []
        if issues and all(x.get('code')=='language' for x in issues):
            result['reason']='language'
    result['repairs']=sum(x['type']=='plan_repair' for x in run.get('trace',()))
    return result


def same_inputs(left,right):
    return digest({k:v for k,v in left.items() if k!='task'})==digest(
        {k:v for k,v in right.items() if k!='task'})


def retain_helper(prior,task,old,row,choice):
    """Keep the pinned text executor when only its generated assignment changed."""
    if choice.get('kind')!='text' or not same_inputs(old['bindings'],row['bindings']):
        return False
    if any(old.get(k)!=row.get(k) for k in ('depends','role','output','purpose','period','units','capability')):
        return False
    def generated(stage,plan):
        return stage['bindings'].get('task',{}).get('value')==helper_instruction(stage,plan)
    from .task_handoff import needs_storage
    if not generated(row,task['plan']) or needs_storage(helper_instruction(row,task['plan'])):return False
    if generated(old,prior['plan']):return True
    from .task_projection import helper_sources
    # Legacy Studio imports occasionally carry an instruction from an older
    # revision. Only an exact historical identity and binding may prove it.
    return helper_sources(dict(prior,history=task.get('history',[]))).get(row['id'])=='generated'


def requirements(graph):
    """All named consumers, including exported results and conditional edges."""
    for i,step in enumerate(graph['steps'],1):
        for binding in (*step.get('bindings',{}).values(),step.get('when') or {}):
            if 'step' in binding:yield binding['step'],i
    for output in graph['outputs'].values():
        if 'step' in output['binding']:yield output['binding']['step'],None


def mismatch(graph,choices):
    positions={s['id']:i for i,s in enumerate(graph['steps'],1)}
    for ref,consumer in requirements(graph):
        sid=ref['id']
        item=choices.get(sid)
        if not item or sid not in positions:continue
        port=ref.get('output','result')
        if port not in item['outputs']:
            return dict(kind='port',position=positions[sid],consumer=consumer,
                        expected=port,actual=item['outputs'].get('result','unknown'))
    return None


def references(step):
    return set(re.findall(r'\{\{\s*(\w+)\s*\}\}',step.get('prompt','{{task}}')+'\n'+step.get('system_prompt','')))


def check_text(step):
    """A connected input that never reaches the text template is not usable."""
    if step['kind']!='text':return
    bindings=step.get('bindings',{})
    required={k for k,v in bindings.items() if 'step' in v or k=='task'}
    if not required<=references(step):
        from .task_process import studio_edit_required
        studio_edit_required()


def _original(task,graph):
    """Find lost/missing text choices. Restrict recovery to the original graph."""
    rows=task['plan']['steps']
    if [s['id'] for s in rows]!=[s['id'] for s in graph['steps']]:return []
    fixed=[]
    for i,(row,step) in enumerate(zip(rows,graph['steps']),1):
        choice=task['choices'].get(row['id'])
        if choice and same_operation(choice,step):continue
        if step['kind']!='text' or step.get('output_format')=='json':continue
        if choice and not mismatch(graph,{row['id']:choice}):continue
        if (not same_inputs(row['bindings'],step.get('bindings',{}))
                or not isinstance(step['bindings'].get('task',{}).get('value'),str)
                or not isinstance(row['bindings'].get('task',{}).get('value'),str)
                or 'task' not in references(step)):
            continue
        fixed.append(i)
    return fixed


def required_ports(graph,sid):
    return sorted({ref.get('output','result') for ref,_ in requirements(graph) if ref['id']==sid})


def check_ports(service,task,row,outputs):
    # A Function always exposes result/json_text, even when the result is a string.
    if 'studio_revision' not in task or not task.get('process_id'):return
    from .task_chat import error
    item=service.processes.get(task['process_id'],task.get('studio_version'))
    if item['draft_revision']!=task['studio_revision']:
        error('Reload the updated draft in Studio.','process_conflict')
    if not set(required_ports(item['graph'],row['id'])).issubset(outputs):
        error('Choose a tool with the outputs required by the process.','task_output_required')


def guidance(service,saved):
    """Recompute on read and again under the command lock. No catalog scans."""
    task=saved['task']
    if (task['phase'] not in ('choose','ready') or not task.get('plan') or
            'studio_revision' not in task or not task.get('process_id') or task.get('unresolved')):
        return {}
    try:
        item=service.processes.get(task['process_id'],task.get('studio_version'))
    except PythonFailure as err:
        if err.status not in (403,404,409,422):raise
        return dict(issue=dict(kind='stale'))
    if item['draft_revision']!=task['studio_revision']:
        return dict(issue=dict(kind='stale'))
    graph=item['graph']
    problem=mismatch(graph,task['choices'])
    result=dict(issue=problem)
    if not problem and not task.get('launch_error'):
        from .remote_profiles import external
        for choice in task['choices'].values():
            profile=choice.get('profile')
            if choice['kind'] not in ('text','native') or not profile or external(profile):continue
            if service.local_ai.model(profile)['state']!='ready':
                result['issue']=dict(kind='model')
                break
    if task['phase']=='choose':
        from .task_chat import stage
        row=stage(task)
        if row:result['ports']=required_ports(graph,row['id'])
    targets=_original(task,graph)
    if targets and saved.get('backend')=='local' and task.get('accepted')==task['edition'] and not task.get('replacing'):
        from .remote_profiles import external
        steps=[graph['steps'][i-1] for i in targets]
        if problem and problem['position'] not in targets:return result
        if all(s.get('profile') and not external(s['profile']) for s in steps):
            models=[]
            for s in steps:
                try:
                    op=service.processes._describe(s)
                except PythonFailure as err:
                    if err.status not in (403,404,409,422):raise
                    return result
                if not op.get('available') or service.local_ai.model(s['profile'])['state']!='ready':
                    result['issue']=dict(kind='model')
                    return result
                if op['name'] not in models:models.append(op['name'])
            result.update(restore=targets,model=', '.join(models),
                          proof=digest([task['id'],task['revision'],task['edition'],graph,targets]))
    return result


def restore(service,saved,body):
    """Explicit repair only. Do not change the saved process or run anything."""
    from .task_chat import error, valid_choice, choose
    from .task_discovery import project
    from .task_handoff import require_text_only
    task=saved['task']
    guide=guidance(service,saved)
    if not guide.get('proof') or guide['proof']!=body.get('proof'):
        error('Review the latest plan before restoring the helpers.','task_revision_changed')
    graph=service.processes.get(task['process_id'],task.get('studio_version'))['graph']
    if digest([task['id'],task['revision'],task['edition'],graph,guide['restore']])!=guide['proof']:
        error('The Studio draft changed.','process_conflict')
    for i in guide['restore']:
        step=graph['steps'][i-1]
        sid=step['id']
        row=task['plan']['steps'][i-1]
        check_text(step)
        item=project(service,service.processes._describe(step))
        value=row['bindings']['task']['value']
        # Only resync a stale generated instruction with exact historical evidence.
        for prior in [task,*reversed(task['history'])]:
            old=next((s for s in prior['plan']['steps'] if s['id']==sid),None)
            if (old and same_inputs(row['bindings'],old['bindings']) and
                    helper_instruction(old,prior['plan'])==value):
                value=helper_instruction(row,task['plan'])
                break
        if len(value)>2000:error('Review the text instruction in Studio.','task_studio_edit')
        require_text_only(task,row['goal'],row.get('expected'),value)
        row['bindings']['task']={'value':value}
        row.update(output='text',recommendation=item['key'])
        if not valid_choice(service,task,row,item):
            error('Review the selected model and its inputs.','task_operation_incompatible')
        task['choices'][sid]=item
        task.get('pending_choices',{}).pop(sid,None)
        task.get('searches',{}).pop(sid,None)
        if sid in task.get('studio_overrides',[]):task['studio_overrides'].remove(sid)
    choose(service,task)
    if task.get('validation_error'):
        error(task['validation_error'],task['validation_code'])
    if mismatch(graph,task['choices']):
        error('Review the step connections in Studio.','task_studio_edit')
    return guide['restore']
